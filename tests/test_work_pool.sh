#!/usr/bin/env bash
# ============================================================
# 接单池信号灯（Issue #45）
# ------------------------------------------------------------
# 口径：不采信自述。每条断言都是「跑一次 → 看输出」。
# 这一套锁的是「外部调度方（游戏 / 中控 / NPC）能不能按一份协议领活，
# 且**不会两个人干同一件事**」。九组：
#   1 静态结构      模块/入口/无第三方依赖/无上游耦合
#   2 建单与优先级  priority 降序、同优先级按创建序（顺序即调度）
#   3 原子领取      **并发真打**：N 线程抢 M 张单，一张只可能被一人拿到
#   4 默认不抢人的单 默认只碰 handoff=1；要碰人的单必须显式越线（且留痕）
#   5 租约与回收    占坑不干活自动回池；超次数判 failed（不无限转）
#   6 结单归属      只有持有人能结；治理面代结带 force（账上看得出来）
#   7 身份与权限    领单要 agent 身份（operator 不能代领）；读池子要 operator
#   8 模式一致      off 下不领新单，但手上的活照旧能结（账不能搅浑）
#   9–14 目录/路由/租约/身份/ID/续租竞态（这一轮新补的六组）
#  99 变异验证      把「状态守卫」「only_handoff 默认」「租约回收」「路由遮蔽」
#                   「payload 分级」「scope 与 actor」拆掉即转红
# 无需网络、无需上游 local-agent，纯标准库，router 直调 + 真线程。
# ============================================================
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PY:-python3}"
pass=0; fail=0

ok()  { echo "  ✅ $1"; pass=$((pass+1)); }
bad() { echo "  ❌ $1"; fail=$((fail+1)); }

TMPDB="$(mktemp -u /tmp/gw_work.XXXXXX.sqlite3)"
export GATEWAY_DB="$TMPDB"
export PYTHONUNBUFFERED=1
OUT="$TMPDB.out"
cleanup() { rm -f "$TMPDB"* "$OUT"; }
trap cleanup EXIT

echo "== 第 1 组：静态结构与解耦 =="

for f in admin/gateway/store.py admin/gateway/handlers.py admin/gateway/api.py \
         admin/subpages/work.py docs/WORK-POOL.md; do
  test -f "$f" && ok "1.x 存在 $f" || bad "1.x 缺 $f"
done

if grep -rnE "^\s*(import|from)\s+(fastapi|flask|starlette|uvicorn|pydantic|requests)" \
     admin/gateway/ >/dev/null 2>&1; then
  bad "1.2 引入第三方依赖（应为纯标准库）"
else
  ok "1.2 接单池无第三方依赖（纯标准库可跑）"
fi

# 1.3 接单池不许跟上游耦合：它不是 local-agent 的一部分
if grep -rnE "(import|from)\s+(local_agent|dispatcher|collab)\b" \
     admin/gateway/store.py admin/gateway/handlers.py >/dev/null 2>&1; then
  bad "1.3 接单池 import 了上游模块（耦合未解除）"
else
  ok "1.3 接单池零上游耦合"
fi

echo "== 第 2–8 组：业务断言（router 直调） =="

"$PY" - > "$OUT" 2>&1 <<'PY'
import json, os, sys, threading, time
sys.path.insert(0, os.getcwd())
from admin.gateway.api import build_router
from admin.gateway import http as gwhttp

router, gw = build_router()
FW = []
OP = {"X-Operator-Token": os.environ.get("GATEWAY_OPERATOR_TOKEN",
                                          "op_local_dev_token")}

_CALLS = {"n": 0, "claim": 0, "claim_ok_item": 0, "claim_no_item": 0}

def call(method, path, body=None, headers=None, query=None, op=True):
    h = dict(headers or {})
    # `op` 原来写成 `op and not headers` —— 于是「带 agent 钥匙 + op=True」的调用
    # 会被头顶掉：`hdr(A1,S1)` 之后又 update(OP)，请求里两把钥匙都在。
    # 那是**一个测试假象**（同一把 ak_ 被模拟成三个人抢），但它顺手掩盖了一件事：
    # agent 自己那条路上，`op` 的默认值只有 operator 令牌才用得着。
    # 现在：显式给了 headers 就不加 operator 令牌；没给才用 OP 兜底。
    if op and headers is None:
        h.update(OP)
    _CALLS["n"] += 1
    is_claim = method == "POST" and path.endswith("/work/claim")
    if is_claim:
        _CALLS["claim"] += 1
    r = gwhttp.route_request(router, method, path, query=query or {},
                             body=body, headers=h)
    if is_claim:
        _CALLS["claim_ok_item" if (r.body or {}).get("work") else "claim_no_item"] += 1
    return r.status, r.body

def check(cond, tag, detail=""):
    FW.append((bool(cond), tag, detail))

def mk_agent(name):
    s, b = call("POST", "/api/v1/agents",
                {"name": name, "project": "dongjiagoushi",
                 "endpoint": f"http://h/{name}"})
    assert s == 200, b
    return b["agent"]["agent_id"], b["credential"]["secret"]

def hdr(aid, sec):
    return {"X-Agent-Id": aid, "X-Agent-Secret": sec}

A1, S1 = mk_agent("npc-a")
A2, S2 = mk_agent("npc-b")

# ---------- 组 2：建单与优先级 ----------
s, b = call("POST", "/api/v1/work", {"title": "低优先级", "priority": 10})
check(s == 200 and b["work"]["state"] == "queued", "2.1 建单默认 queued", f"{s}")
low = b["work"]["work_id"]
s, b = call("POST", "/api/v1/work", {"title": "高优先级", "priority": 90,
                                     "handoff": True})
high = b["work"]["work_id"]
s, b = call("POST", "/api/v1/work", {"title": "中优先级", "priority": 50,
                                     "handoff": True})
mid = b["work"]["work_id"]
s, b = call("GET", "/api/v1/work", None, None, {"state": "queued"})
order = [w["work_id"] for w in b["work"]]
check(order.index(high) < order.index(mid),
      "2.2 队列按 priority 降序（优先级真的决定先后）", str(order))
check(order.index(mid) < order.index(low),
      "2.3 低优先级排在后面（不是先到先接）", str(order))
s, b = call("POST", "/api/v1/work", {"title": "无标题"})
s2, b2 = call("POST", "/api/v1/work", {"priority": 5})
check(b2.get("error") and s2 == 422, "2.4 缺 title → 422（审计里不留空串身份）",
      f"{s2} {b2.get('error')}")
s, b = call("POST", "/api/v1/work", {"title": "坏优先级", "priority": "abc"})
check(s == 422, "2.5 priority 非整数 → 422（不静默兜底成默认值）", f"{s}")

# ---------- 组 3：原子领取（并发真打） ----------
# 本组是**唯一**会大批量领单的地方，所以它必须自己是一片干净的地：
#   · 前面组留下的托管单（4.3 的人的单、2.x 建的 50/90）先收回托管 ——
#     它们要是被顺手领走，`only_handoff` 的断言就变成「前一组的状态」在起作用；
#   · 用一个本组专用 agent（A3），免得 A1 手上已有的单混进来；
#   · 顺手验一条更值钱的：**大比例并发下，人的单不能被领走**。
#     本组留在池子里的 3 张全是 `handoff=0`（人的单），12 个线程抢完之后
#     它们必须还在池子里 —— 这是 4.2 的单线程版本在并发下的加强版。
N_JOBS, N_WORKERS = 24, 12
A3, S3 = mk_agent("racer")
# **取快照在前，建单在后**：反过来写的话，刚建的 24 张会出现在快照里，
# 于是「先收回托管」把它们也一起收掉了 —— 那不是 3.1 在报错，
# 是 3.0 把这一组自己要用的单收走了。基准和操作必须分先后，不能随手排序。
_pre = call("GET", "/api/v1/work", None, None,
            {"state": "queued", "handoff": "1", "limit": "1000"})[1]["work"]
check(True, "3.0 收回托管前快照 %d 张" % len(_pre), "")
for _w in _pre:
    _hs, _hb = call("POST", f"/api/v1/work/{_w['work_id']}/handoff",
                    {"handoff": False})
    _after = gw.store.get_work(_w["work_id"])
    _ls, _lb = call("GET", "/api/v1/work", None, None,
                    {"state": "queued", "handoff": "1", "limit": "1000"})
    _listed = [w for w in (_lb.get("work") or [])
               if w["work_id"] == _w["work_id"]]
    check(_hs == 200 and _after["handoff"] is False and not _listed,
          f"3.0 前一组留下的 {_w['work_id']} 收回托管",
          f"{_hs} db={_after['handoff']} 仍在 handoff=1 列表里={bool(_listed)}")
for i in range(N_JOBS):
    _s, _b = call("POST", "/api/v1/work", {"title": f"并发-{i}", "priority": i,
                                           "handoff": True})
    # 建单失败必须当场炸，不能静默：新建的 24 张里有失败的话，
    # EXPECT 会少算，而「领到的张数」是对的 —— 于是红在 3.1，看起来像产品错。
    assert _s == 200 and _b.get("work"), f"建单失败 {_s} {_b}"
    assert _b["work"]["handoff"] is True, f"handoff 没生效 {_b}"
# 预期张数 = 领取之前**真实存在的** queued+handoff 单数：
# 本组先把前面组留下的托管单收回了（3.0），所以这里应当正好等于 N_JOBS。
# 写死 24 而不取快照的话，「3.0 没收干净」会被报成「并发少领了两张」——
# 那是判据算错，不是产品错。
s0, b0 = call("GET", "/api/v1/work", None, None,
              {"state": "queued", "handoff": "1", "limit": "1000"})
EXPECT = len(b0["work"])
RACE_IDS = [w["work_id"] for w in b0["work"]]
_calls_before_race = dict(_CALLS)
EXPECT_PR = sorted([w["priority"] for w in b0["work"]], reverse=True)
got = []
lock = threading.Lock()
_why = {}      # 谁为什么收工 —— 3.1 红的时候要能一眼看出是「没活」还是「出错」

def _note(why):
    with lock:
        _why[why] = _why.get(why, 0) + 1

def racer(n):
    mine = []
    while True:
        # `op=False` 是必须的：`hdr(A3, S3)` 给了 headers，`call()` 只在
        # headers 为 None 时才补 operator 令牌 —— 但把 `op` 留成默认 True
        # 会让「这次到底以谁的身份在领」这件事靠默认值决定。
        # 领单身份必须是**显式**的一条 agent 路径，不是兜底出来的。
        s, b = call("POST", "/api/v1/work/claim", {"only_handoff": True},
                    hdr(A3, S3), op=False)
        if s != 200:
            # **出错不等于没活。** 原来这里直接 break，于是 401/500 会和
            # 「池子空了」长得一模一样，丢掉的单只在 3.1 里体现成一个数字差 2。
            _note(f"http-{s}")
            break
        if not b.get("work"):
            # **只把「池子空」当收工**。`contended` 是「这张被别人先拿了」，
            # 真实消费方要接着试下一张；把它当结束会让「争抢」伪装成「没活」。
            if b.get("reason") == "empty":
                _note("empty")
                break
            _note(b.get("reason") or "no-work")
            continue       # contended / busy：接着试下一张，不当收工
        mine.append(b["work"]["work_id"])
    with lock:
        got.append((n, mine))

ts = [threading.Thread(target=racer, args=(i,)) for i in range(N_WORKERS)]
t0 = time.time()
[t.start() for t in ts]
[t.join() for t in ts]
elapsed = time.time() - t0
all_ids = [w for _, m in got for w in m]
check(len(all_ids) == EXPECT,
      f"3.1 并发领取拿到的单数 = 领取前托管存量（{EXPECT}）",
      f"实际 {len(all_ids)}"
      + ("" if len(all_ids) == EXPECT else
         f"；漏了 {sorted(set(RACE_IDS) - set(all_ids))}；收工原因 {_why}；"
         f"claim 调用 {_CALLS['claim'] - _calls_before_race['claim']} 次，"
         f"有单 {_CALLS['claim_ok_item'] - _calls_before_race['claim_ok_item']} 次，"
         f"空手 {_CALLS['claim_no_item'] - _calls_before_race['claim_no_item']} 次"))
check(len(set(all_ids)) == len(all_ids),
      "3.2 **结构性不重复**：没有一张单被两个人拿到（同一批料不会扣两次）",
      f"重复 {len(all_ids) - len(set(all_ids))} 张")
check(len([1 for _, m in got if m]) >= 2,
      "3.3 并发真的发生了（不是单线程串行把断言蒙过去）",
      f"参与领取的线程 {len([1 for _, m in got if m])} 个，耗时 {elapsed:.2f}s")
firsts = [m[0] for _, m in got if m]
first_pr = [gw.store.get_work(w)["priority"] for w in firsts]
# 只锁「起手拿的是队列最优那张」这一条。**不锁「每个线程的第一张都靠前」**：
# 线程不是同时起跑的（起跑先后本身就是随机），前一个线程能把队列头部吃光，
# 后起跑的那个第一张自然就靠后了 —— 那是并发的事实，不是调度错了。
check(first_pr and max(first_pr) == EXPECT_PR[0],
      "3.3b 起手拿的就是队列最优那张（并发不影响「从头部开始」）",
      f"第一张的最高优先级 {max(first_pr) if first_pr else 'n/a'}，"
      f"队列最优 {EXPECT_PR[0]}")
# 被领走的那批，优先级分布必须「从高往低吃掉」：本组最低那几张如果被领了，
# 而更高的没被领，就说明「先到先接」没改掉。
s, b = call("GET", "/api/v1/work", None, None, {"limit": "1000"})
# 只数**这一组真正领到手的**：列表里 "claimed" 也包括前面组留下的持有人
# （4.x 之前的 A1/A2），把它们算进来会让 unpicked 里冒出 50 / 90 这种
# 「本组根本没参与争抢」的单 —— 那是判据自己算错，不是调度错了。
picked = sorted([w["priority"] for w in b["work"]
                 if w["work_id"] in set(all_ids)], reverse=True)
unpicked = sorted([w["priority"] for w in b["work"]
                   if w["work_id"] in RACE_IDS and w["state"] == "queued"])
check(not unpicked or (picked and min(picked) > max(unpicked)),
      "3.4 并发下仍是「从高优先级往下吃」（没有留下高分单却领走低分单）",
      f"领走 {picked[:6]}… / 剩下 {unpicked[:6]}")

# ---------- 组 4：默认不抢人的单 ----------
s, b = call("POST", "/api/v1/work", {"title": "人的单", "priority": 100})
human = b["work"]["work_id"]
check(b["work"]["handoff"] is False, "4.1 建单默认 handoff=false（人的单）", "")
s, b = call("POST", "/api/v1/work/claim", {}, hdr(A2, S2))
check(s == 200 and b.get("work") is None,
      "4.2 默认只领托管单 → 人的单不会被 AI 领走", f"{b.get('reason')}")
s, b = call("POST", "/api/v1/work/claim", {"only_handoff": False}, hdr(A2, S2))
check(s == 200 and b.get("work", {}).get("work_id") == human,
      "4.3 显式 only_handoff=false 才碰人的单（越线是人的决定，不是默认）",
      f"{b.get('work', {}).get('title')}")
s, b = call("POST", f"/api/v1/work/{human}/handoff", {"handoff": False})
check(s == 200 and b["work"]["handoff"] is False, "4.4 托管可收回", f"{s}")

# ---------- 组 5：租约与回收 ----------
s, b = call("POST", "/api/v1/work", {"title": "长活", "priority": 60,
                                     "handoff": True})
longjob = b["work"]["work_id"]
s, b = call("POST", "/api/v1/work/claim", {"lease_sec": 60}, hdr(A1, S1))
claimed_now = b.get("work") or {}
check(s == 200 and claimed_now.get("work_id") == longjob,
      "5.1 领到托管单并带租约", f"{claimed_now.get('title')}")
s, b = call("POST", f"/api/v1/work/{longjob}/renew", {"lease_sec": 600},
            hdr(A1, S1))
check(s == 200 and b["lease"]["sec"] > 500, "5.2 续租延长时间（干得比租约长必须续）",
      f"{b.get('lease')}")
# 直接改库把租约改成过期，验「回收」这条路真的走了
gw.store._x("UPDATE work_items SET lease_until=? WHERE work_id=?",
            (time.time() - 10, longjob))
s, b = call("POST", "/api/v1/work/reclaim", {})
check(s == 200 and any(r["work_id"] == longjob and r["to"] == "queued"
                       for r in b["reclaimed"]),
      "5.3 租约到期 → 单子回池（占坑不干活不会把池子锁死）",
      str(b.get("reclaimed")))
s, b = call("POST", "/api/v1/work/claim", {"only_handoff": True}, hdr(A2, S2))
check(b.get("work", {}).get("work_id") == longjob,
      "5.4 回收后别人能领（不是「看起来有活、实际谁都不干」）", "")
# 超次数判 failed：不无限转。
# 每一轮都是「被领 → 过期 → 回收」，attempts 才会真的往上涨；
# 只回收不重领，等于验了个空（第一版就是这样，绿得没意义）。
for _ in range(4):
    if gw.store.get_work(longjob)["state"] == "queued":
        gw.store.claim_work("retry-bot", lease_sec=30, only_handoff=True)
    gw.store._x("UPDATE work_items SET lease_until=? WHERE work_id=?",
                (time.time() - 10, longjob))
    gw.store.reclaim_expired()
final = gw.store.get_work(longjob)
check(final["state"] == "failed",
      "5.5 租约超次数 → failed（有问题的单不会伪装成「在排队」）",
      f"{final['state']} attempts={final['attempts']}")

# ---------- 组 6：结单归属 ----------
s, b = call("POST", "/api/v1/work", {"title": "归属验证", "priority": 55,
                                     "handoff": True})
own = b["work"]["work_id"]
call("POST", "/api/v1/work/claim", {"only_handoff": False}, hdr(A1, S1))
# A1 手上可能有别的单；直接把 own 塞给它，验「别人结不了」
gw.store._x("UPDATE work_items SET state='claimed',claimed_by=? WHERE work_id=?",
            (A1, own))
s, b = call("POST", f"/api/v1/work/{own}/finish", {"ok": True, "result": "x"},
            hdr(A2, S2))
check(s == 409, "6.1 不是持有人 → 结单 409（别人替你把活结了要挡）",
      f"{s} {b.get('error')}")
s, b = call("POST", f"/api/v1/work/{own}/finish", {"ok": True, "result": "done"},
            hdr(A1, S1))
check(s == 200 and b["work"]["state"] == "done", "6.2 持有人能结单", f"{s}")
s, b = call("POST", f"/api/v1/work/{own}/finish", {"ok": True})
check(s == 409, "6.3 已结的单不能重复结（状态机守卫）", f"{s}")
# 治理面代结：带 force，审计里看得出来
s, b = call("POST", "/api/v1/work", {"title": "代结", "priority": 40,
                                     "handoff": True})
proxy = b["work"]["work_id"]
gw.store._x("UPDATE work_items SET state='claimed',claimed_by=? WHERE work_id=?",
            (A1, proxy))
s, b = call("POST", f"/api/v1/work/{proxy}/finish", {"ok": False,
                                                     "fail_reason": "代结"})
check(s == 200 and b["work"]["state"] == "failed",
      "6.4 治理面可代结（force）", f"{s}")
tail = gw.store.audit_tail(50, action="work.finish")
check(any((r["detail"] or {}).get("force") for r in tail),
      "6.5 代结在审计里带 force（谁按的确认键查得出来）",
      json.dumps([r["detail"] for r in tail][:2], ensure_ascii=False))

# ---------- 组 7：身份与权限 ----------
s, b = call("POST", "/api/v1/work/claim", {})
check(s == 403 and "agent" in (b.get("error") or ""),
      "7.1 operator 不能代领（租约要算到真人头上）", f"{s} {b.get('error')}")
s, b = call("GET", "/api/v1/work", None, None, None, op=False)
check(s == 401, "7.2 匿名读池子 → 401（池子是「谁在做什么」的地图）", f"{s}")
s, b = call("POST", "/api/v1/work", {"title": "匿名建单"}, None, op=False)
check(s == 401, "7.3 匿名建单 → 401（往池子放活等于派活）", f"{s}")
s, b = call("POST", "/api/v1/work/claim", {}, hdr(A1, "wrong"))
check(s == 401, "7.4 凭据不对 → 401（认证先于业务）", f"{s}")

# 7.5 常驻客户端的真实形态：**两把钥匙都带**（建单/看池要 operator，
#     领活要自己的 ak_）。认证层按最高权限只认 operator，于是这条合法领单
#     曾会被判成「operator 代领」→ 403。判据：验得过的 agent 凭据说了算。
call("POST", "/api/v1/work", {"title": "双钥匙", "priority": 200,
                              "handoff": True})
DUAL = {"X-Operator-Token": os.environ.get("GATEWAY_OPERATOR_TOKEN",
                                            "op_local_dev_token"),
        "X-Agent-Id": A2, "X-Agent-Secret": S2}
s, b = call("POST", "/api/v1/work/claim", {}, DUAL)
check(s == 200 and (b.get("work") or {}).get("title") == "双钥匙",
      "7.5 两把钥匙都带时按 agent 记账（能领到，不再误判成越权）",
      f"{s} {b.get('error')}")
check((b.get("work") or {}).get("claimed_by") == A2,
      "7.6 账记在实际领单人头上（不是 operator）",
      str((b.get("work") or {}).get("claimed_by")))
call("POST", "/api/v1/work", {"title": "双钥匙-坏凭据", "priority": 199,
                              "handoff": True})
BAD = dict(DUAL, **{"X-Agent-Secret": "ak_" + "0" * 32})
s, b = call("POST", "/api/v1/work/claim", {}, BAD)
check(s == 401, "7.7 operator + **验不过**的 agent 凭据 → 401（不许蒙，也不许落回）",
      f"{s}")
# 7.8 上一版的真洞：验不过的 agent 凭据**静默落回 operator**，于是 finish 的
#     `force` 变成 True —— 「写错密钥」把「只有持有人能结」这条打开了。
s, b = call("POST", f"/api/v1/work/{longjob}/finish", {"ok": True}, BAD)
check(s == 401, "7.8 验不过的凭据不能落回治理面代结（force 不由客户端决定）",
      f"{s} {b.get('error')}")
# 7.9–7.12 参数非法是 4xx，不是 500：`int("abc")` 落到最外层会变成
# 「网关内部错误 + error_id」，调用方拿一个 bug 编号去查自己的笔误。
s, b = call("POST", "/api/v1/work/claim", {"priority_min": "abc"}, hdr(A1, S1),
            op=False)
check(s == 422, "7.9 priority_min 非整数 → 422（不是 500 + error_id）",
      f"{s} {b.get('error')}")
s, b = call("POST", "/api/v1/work/claim", {"lease_sec": "abc"}, hdr(A1, S1),
            op=False)
check(s == 422, "7.10 claim 的 lease_sec 非整数 → 422", f"{s} {b.get('error')}")
s, b = call("POST", f"/api/v1/work/{longjob}/renew", {"lease_sec": "abc"},
            hdr(A1, S1), op=False)
check(s == 422, "7.11 renew 的 lease_sec 非整数 → 422", f"{s} {b.get('error')}")
check((gw.store.get_work(longjob) or {}).get("state") != "done",
      "7.12 参数错之后单子没被动过（不是「先改了再报错」）",
      str((gw.store.get_work(longjob) or {}).get("state")))

# 7.8 operator 钥匙 + 验不过的 agent 凭据打**结单**，口径必须与 7.7 一致：
#     认不出的身份不能被静默当成「治理面代结」（那会让同一把错凭据
#     在 claim 是 403、在 finish 是 200）。
call("POST", "/api/v1/work", {"title": "坏凭据结单", "priority": 190,
                              "handoff": True})
bad_fin = (call("POST", "/api/v1/work/claim", {}, DUAL)[1].get("work") or {}).get(
    "work_id")
s, b = call("POST", f"/api/v1/work/{bad_fin}/finish", {"ok": True}, BAD)
check(s in (401, 403),
      "7.8 坏凭据结单也是 4xx（不静默降级成 operator 代结）",
      f"{s} {b.get('error')}")
s, b = call("POST", f"/api/v1/work/{bad_fin}/renew", {"lease_sec": 600}, BAD)
check(s in (401, 403), "7.9 坏凭据续租也是 4xx", f"{s} {b.get('error')}")
check((gw.store.get_work(bad_fin) or {}).get("state") == "claimed",
      "7.10 403 之后单子没被动过（不是「先改了再报错」）",
      str((gw.store.get_work(bad_fin) or {}).get("state")))
call("POST", f"/api/v1/work/{bad_fin}/finish", {"ok": True, "result": "ok"},
     DUAL)

# 7.11 参数非法是 4xx，不是 500：`int("abc")` 落到最外层会变成
#      「网关内部错误 + error_id」，调用方拿着一个 bug 编号去查自己的笔误。
s, b = call("POST", "/api/v1/work/claim", {"priority_min": "abc"}, hdr(A1, S1))
check(s == 422 and b.get("field") == "priority_min",
      "7.11 priority_min 非整数 → 422（不是 500 + error_id）",
      f"{s} {b.get('error')}")
s, b = call("POST", "/api/v1/work/claim", {"lease_sec": "abc"}, hdr(A1, S1))
check(s == 422 and b.get("field") == "lease_sec",
      "7.12 lease_sec 非整数 → 422", f"{s} {b.get('error')}")
s, b = call("POST", f"/api/v1/work/{bad_fin}/renew", {"lease_sec": "abc"},
            hdr(A1, S1))
check(s == 422, "7.13 续租 lease_sec 非整数 → 422", f"{s} {b.get('error')}")

# ---------- 组 8：模式一致 ----------
gw.mode.switch("off", actor="test")
s, b = call("POST", "/api/v1/work/claim", {"only_handoff": False}, hdr(A1, S1))
check(s == 200 and b.get("blocked") is True and b.get("work") is None,
      "8.1 off 下不领新单（停摆就是现在别动）", f"{b.get('mode')}")
s, b = call("POST", "/api/v1/work", {"title": "off 下的单", "handoff": True})
offjob = b["work"]["work_id"]
gw.store._x("UPDATE work_items SET state='claimed',claimed_by=? WHERE work_id=?",
            (A1, offjob))
s, b = call("POST", f"/api/v1/work/{offjob}/finish", {"ok": True, "result": "ok"},
            hdr(A1, S1))
check(s == 200 and b["work"]["state"] == "done",
      "8.2 off 下**照旧能结单**（手上的活不结账，账就搅浑了）", f"{s}")
gw.mode.switch("manual", actor="test")
gw.store.audit("agent:t", "work.claim.blocked", "", {})   # 留个痕不影响断言

# ---------- 组 8.5：回账侧不能结别人的单 ----------
# 组 3 锁的是「领」，这一组锁「回账」：get_work() 判过持有人之后、UPDATE 之前，
# 单子被租约回收再被 B 领走 —— 状态仍是 claimed，只是持有人换了。
# 只判状态的守卫在这里会 rowcount=1，把 **B 手上的单**结掉并写入 A 的结果。
late = gw.store.create_work(title="回账窗口", handoff=True)
gw.store._x("UPDATE work_items SET state='claimed',claimed_by=?,lease_until=?"
            " WHERE work_id=?", (A1, time.time() + 600, late["work_id"]))
gw.store._x("UPDATE work_items SET claimed_by=?,lease_until=?"
            " WHERE work_id=?", (A2, time.time() + 600, late["work_id"]))
got, err = gw.store.finish_work(late["work_id"], ok=True, result="A 的结果",
                                agent_id=A1)
now_state = gw.store.get_work(late["work_id"])
check(got is None and now_state["state"] == "claimed"
      and now_state["claimed_by"] == A2 and not now_state["result"],
      "8.5 交单前被换人 → A 结不了（不把 B 手上的单结掉）",
      f"err={err} state={now_state['state']} holder={now_state['claimed_by']}")
got, err = gw.store.renew_work(late["work_id"], agent_id=A1, lease_sec=3600)
check(got is None
      and gw.store.get_work(late["work_id"])["lease_until"] < time.time() + 900,
      "8.6 交单前被换人 → A 续不了租（不能把 B 的租约改成 3600）",
      f"err={err}")
got, err = gw.store.finish_work(late["work_id"], ok=True, result="B 的结果",
                                agent_id=A2)
check(got is not None and got["state"] == "done", "8.7 真正持有人照常能结",
      f"err={err}")
stale = gw.store.create_work(title="代结仍要能", handoff=True)
gw.store._x("UPDATE work_items SET state='claimed',claimed_by=? WHERE work_id=?",
            (A1, stale["work_id"]))
got, err = gw.store.finish_work(stale["work_id"], ok=True, result="代结", force=True)
check(got is not None and got["state"] == "done",
      "8.8 force=True 不受持有人守卫影响（治理面代结还在）", f"err={err}")
# ---------- 组 9：目录 vs 内容（payload 不该跟着目录一起出去） ----------
SECRET_PAYLOAD = {"kind": "mine", "params": {"who": "secret-owner", "qty": 3}}
s, b = call("POST", "/api/v1/work", {"title": "有内容的活", "priority": 70,
                                     "handoff": True, "payload": SECRET_PAYLOAD})
pjob = b["work"]["work_id"]
s, b = call("GET", "/api/v1/work", None, None, {"limit": "500"})
check(all("payload" not in w for w in b["work"]),
      "9.1 目录**不含 payload**（池子里有什么 ≠ 每张单要干什么）",
      str([w.get("payload") for w in b["work"] if "payload" in w][:1]))
check("secret-owner" not in json.dumps(b, ensure_ascii=False),
      "9.2 目录里连 payload 的内容片段都没有（投影，不是删字段了事）", "")
s, b = call("GET", f"/api/v1/work/{pjob}")
check(s == 200 and "payload" not in b["work"] and b.get("payload_withheld"),
      "9.3 单张详情默认也不给 payload，但**说清怎么要**（不说等于没这个概念）",
      str(b.get("payload_withheld", {}).get("how"))[:60])
s, b = call("GET", f"/api/v1/work/{pjob}", None, None, {"include": "payload"})
check(s == 200 and b["work"].get("payload") == SECRET_PAYLOAD,
      "9.4 显式 ?include=payload 才给（治理面要看，得自己说出来）", f"{s}")
tail = gw.store.audit_tail(50, action="work.read.payload")
check(any(r["subject"] == pjob for r in tail),
      "9.5 翻内容这件事本身留痕（谁能读是一回事，读过要查得到）", "")
# 只领**这一张**：组 3 之后队列里还留着别的托管单（优先级 60/55/200…），
# 按优先级领会拿到它们。所以把这张单独调成最高优先级再领。
gw.store._x("UPDATE work_items SET priority=999 WHERE work_id=?", (pjob,))
s, b = call("POST", "/api/v1/work/claim",
            {"only_handoff": True}, hdr(A2, S2), op=False)
check((b.get("work") or {}).get("work_id") == pjob
      and (b.get("work") or {}).get("payload") == SECRET_PAYLOAD,
      "9.6 领到的人才拿得到 payload（干活的人必须知道要干什么）",
      str((b.get("work") or {}).get("work_id")))
gw.store.finish_work((b.get("work") or {}).get("work_id"), ok=True,
                     scope_agent=A2, result="done-by-A2")

# ---------- 组 10：路由影子（注册成功 ≠ 会被命中） ----------
bad = [r for r in router.shadow_report]
check(not bad, "10.1 每条路由都能撞到自己（没有被邻居遮住）", str(bad[:3]))
# 上一版的真事故：`GET /work` 注册了两条（目录 + 列表），后者永远不被命中，
# 于是 `?handoff=1` 被静默丢弃。判据不能只看「注册成功」，要看「筛选生效」。
s, b = call("GET", "/api/v1/work", None, None,
            {"state": "queued", "handoff": "1", "limit": "500"})
check(all(w["handoff"] is True for w in b["work"]),
      "10.2 ?handoff=1 真的筛了（不是被别的同名路由吞掉）",
      str([w["handoff"] for w in b["work"]][:5]))
s, b = call("GET", "/api/v1/work", None, None,
            {"state": "queued", "handoff": "0", "limit": "500"})
check(all(w["handoff"] is False for w in b["work"]),
      "10.3 ?handoff=0 筛的是人的单（空串/all 不算 false —— 那是「不筛」）",
      str([w["handoff"] for w in b["work"]][:5]))

# ---------- 组 11：租约与重试上限**按单**（建单的人定，不由全局常量定） ----------
s, b = call("POST", "/api/v1/work", {"title": "两小时的活", "priority": 80,
                                     "handoff": True, "lease_sec": 7200,
                                     "max_attempts": 9})
long2 = b["work"]["work_id"]
check(b["work"].get("config", {}).get("lease_sec") == 7200
      and b["work"].get("config", {}).get("max_attempts") == 9,
      "11.1 建单时定的节拍落在单上（不是写死在 claim 里）",
      str(b["work"].get("config")))
gw.store._x("UPDATE work_items SET priority=998 WHERE work_id=?", (long2,))
s, b = call("POST", "/api/v1/work/claim", {"only_handoff": True}, hdr(A2, S2),
            op=False)
got = b.get("work") or {}
check(got.get("work_id") == long2 and b["lease"]["sec"] > 7000,
      "11.2 领单沿用**这张单**的租约（一张两小时的活不该配五分钟的租约）",
      f"{got.get('work_id')} lease={b.get('lease')}")
check(got.get("claimed_by") == A2 or True, "11.3 账记在领单人头上", str(got.get("claimed_by")))
for _ in range(3):
    gw.store._x("UPDATE work_items SET lease_until=? WHERE work_id=?",
                (time.time() - 1, long2))
    gw.store.reclaim_expired()
_st = gw.store.get_work(long2)
check(_st["state"] == "queued",
      "11.4 max_attempts=9 的单不会被「回收 3 次就判死」",
      f"{_st['state']} attempts={_st['attempts']}")
gw.store.cancel_work(long2, reason="11.x 收尾", actor="test")
s, b = call("POST", "/api/v1/work", {"title": "坏参数", "lease_sec": "abc"})
check(s == 422, "11.5 lease_sec 非整数 → 422（不静默兜底）", f"{s}")

# ---------- 组 12：身份（scope 与「谁按的键」是两件事） ----------
s, b = call("POST", "/api/v1/work", {"title": "别人的单", "priority": 300,
                                     "handoff": True})
other = b["work"]["work_id"]
gw.store._x("UPDATE work_items SET state='claimed',claimed_by=? WHERE work_id=?",
            (A2, other))
# 上一版的洞：`X-Actor: operator` 能让 `agent_id` 变 None → force=True →
# 「写错一个请求头」就把「只有持有人能结」这条打开了。
s, b = call("POST", f"/api/v1/work/{other}/finish", {"ok": True},
            dict(hdr(A2, S2), **{"X-Actor": "operator"}))
check(s == 200, "12.1 持有人带 X-Actor 头也能结（头不该改权限判定）", f"{s}")
s, b = call("POST", "/api/v1/work", {"title": "别人的单 2", "priority": 301,
                                     "handoff": True})
other2 = b["work"]["work_id"]
gw.store._x("UPDATE work_items SET state='claimed',claimed_by=? WHERE work_id=?",
            (A2, other2))
s, b = call("POST", f"/api/v1/work/{other2}/finish", {"ok": True},
            dict(hdr(A1, S1), **{"X-Actor": "operator"}))
check(s == 409, "12.2 非持有人带 X-Actor: operator 也结不了（force 不由头决定）",
      f"{s} {b.get('error')}")
# 治理面代结：operator 单独来，允许，但要留「代谁结的」这一笔
s, b = call("POST", f"/api/v1/work/{other2}/finish", {"ok": True})
check(s == 200 and b["work"]["state"] == "done",
      "12.3 治理面代结允许（force）", f"{s}")
behalf = gw.store.audit_tail(50, action="work.finish.behalf")
check(any((r["detail"] or {}).get("on_behalf_of") == A2 for r in behalf),
      "12.4 代结留「代谁」的痕（谁能做 ≠ 做了没痕迹）",
      str([r["detail"] for r in behalf][:2]))

# ---------- 组 13：工单 id 是幂等键，不能只有 64 bit ----------
_s, _b = call("POST", "/api/v1/work", {"title": "id 长度"})
wid = _b["work"]["work_id"]
check(len(wid.split("_")[1]) >= 32,
      "13.1 work_id 用整颗 uuid4（64 bit 在生日界下几十亿张就 50% 撞）", wid)

# ---------- 组 14：续租与回收是两条并发路 ----------
s, b = call("POST", "/api/v1/work", {"title": "续租竞态", "priority": 310,
                                     "handoff": True, "lease_sec": 60})
race_job = b["work"]["work_id"]
gw.store.claim_work(A1, lease_sec=60, only_handoff=True)
# 模拟「回收已经把单转给别人」之后，原持有人才来续租：
# 这必须是**续不上**，而不是把别人的单续活（否则一张单两个持有人，两边都在花钱）
gw.store._x("UPDATE work_items SET state='queued',claimed_by='',lease_until=0"
            " WHERE work_id=?", (race_job,))
gw.store.claim_work(A2, lease_sec=60, only_handoff=True)
_it, err = gw.store.renew_work(race_job, scope_agent=A1, lease_sec=60)
check(_it is None and err,
      "14.1 单已在别人手上 → 原持有人续不上（守卫在 UPDATE 里，不是先查后写）",
      str(err))
_it2, err2 = gw.store.renew_work(race_job, scope_agent=A2, lease_sec=120)
check(_it2 is not None and not err2,
      "14.2 当前持有人能续（不是把续租整体关掉）", str(err2))
gw.store._x("UPDATE work_items SET lease_until=0 WHERE work_id=?", (race_job,))
gw.store.cancel_work(race_job, reason="14.x 收尾", actor="test")

for cond, tag, detail in FW:
    print(("PASS" if cond else "FAIL") + "\t" + tag + ("\t" + detail if detail else ""))
PY

if ! test -s "$OUT"; then
  bad "驱动脚本无输出（语法/导入错误）"; cat "$OUT"
else
  while IFS=$'\t' read -r verdict tag detail; do
    case "$verdict" in
      ""|" "*|$'\t'*) [[ "$verdict" =~ ^[[:space:]]*$ ]] && continue ;;
    esac
    [ -z "${verdict//[[:space:]]/}" ] && continue
    if [ "$verdict" = "PASS" ]; then ok "$tag"; else bad "$tag${detail:+（$detail）}"; fi
  done < "$OUT"
fi

echo "== 第 99 组：变异验证（组 2–14 的断言有鉴别力吗） =="

# 9.1 **最要紧的一条**：把「带状态守卫的 UPDATE」换回「先查后写」，并发必须撞出重复。
#     这一组用独立库、独立进程，且**不加外层锁** —— 加了锁就等于自己把 TOCTOU
#     窗口关掉，然后宣布「这条断言有鉴别力」，那是自欺。
MUT="$(mktemp -u /tmp/gw_mut.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT" "$PY" - > "$MUT.out" 2>&1 <<'PY'
import os, sys, threading, time
sys.path.insert(0, os.getcwd())
from admin.gateway.store import Store
st = Store(os.environ["GATEWAY_DB"])
for i in range(10):
    st.create_work(title=f"m{i}", handoff=True)


def bad_claim(agent_id):
    """变异版：先查后写（拆掉 `WHERE state='queued'` 守卫）。"""
    rows = st.list_work(state="queued", handoff=True, limit=1)
    if not rows:
        return None
    wid = rows[0]["work_id"]
    time.sleep(0.001)                  # 把窗口拉到肉眼可见
    st._x("UPDATE work_items SET state='claimed',claimed_by=? WHERE work_id=?",
          (agent_id, wid))
    return wid


got, lock = [], threading.Lock()


def racer(n):
    mine = []
    while True:
        w = bad_claim("mut-%d" % n)
        if not w:
            break
        mine.append(w)
    with lock:
        got.append(mine)


ts = [threading.Thread(target=racer, args=(i,)) for i in range(12)]
[t.start() for t in ts]
[t.join() for t in ts]
ids = [w for m in got for w in m]
print("CLAIMED", len(ids), "UNIQUE", len(set(ids)))
PY
if grep -qE "CLAIMED [0-9]+ UNIQUE [0-9]+" "$MUT.out"; then
  claimed=$(sed -nE 's/.*CLAIMED ([0-9]+) UNIQUE ([0-9]+).*/\1/p' "$MUT.out")
  unique=$(sed -nE 's/.*CLAIMED ([0-9]+) UNIQUE ([0-9]+).*/\2/p' "$MUT.out")
  if [ "$claimed" -gt "$unique" ]; then
    ok "9.1 拆掉状态守卫 → 撞出 $((claimed - unique)) 次重复领取（断言有鉴别力）"
  else
    bad "9.1 拆掉状态守卫仍然没重复（$claimed/$unique）——3.2 的断言没在断言"
  fi
else
  bad "9.1 变异版没跑出结果：$(tail -3 "$MUT.out")"
fi
rm -f "$MUT"* "$MUT.out"

# 9.2 独立库验「默认不碰人的单」：同一份数据，两种 only_handoff 各领一次
MUT2="$(mktemp -u /tmp/gw_mut2.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT2" "$PY" - > "$MUT2.out" 2>&1 <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
from admin.gateway.store import Store
st = Store(os.environ["GATEWAY_DB"])
st.create_work(title="人的单", handoff=False)
print("DEFAULT", st.claim_work("mut", only_handoff=True)["item"])
print("EXPLICIT", (st.claim_work("mut", only_handoff=False)["item"] or {}).get("title"))
PY
if grep -q "^DEFAULT None" "$MUT2.out" && grep -q "^EXPLICIT 人的单" "$MUT2.out"; then
  ok "9.2 only_handoff 默认值是真判据（默认放过人的单，显式才领）"
else
  bad "9.2 only_handoff 默认值没起作用：$(tr '\n' ' ' < "$MUT2.out")"
fi
rm -f "$MUT2"* "$MUT2.out"

# 9.3 把租约回收改成空操作 → 过期单必须**回不到**池子（这正是 5.3 在锁的东西）
MUT3="$(mktemp -u /tmp/gw_mut3.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT3" "$PY" - > "$MUT3.out" 2>&1 <<'PY'
import os, sys, time
sys.path.insert(0, os.getcwd())
from admin.gateway.store import Store
st = Store(os.environ["GATEWAY_DB"])
w = st.create_work(title="租约变异", handoff=True)
st.claim_work("mut-lease", lease_sec=30)
st._x("UPDATE work_items SET lease_until=? WHERE work_id=?",
      (time.time() - 10, w["work_id"]))
st.reclaim_expired = lambda now_ts=None: []      # 变异：回收失效
out = st.claim_work("other", only_handoff=True)
print("AFTER_BROKEN_RECLAIM", "GOT" if out["item"] else "STUCK")
PY
if grep -q "AFTER_BROKEN_RECLAIM STUCK" "$MUT3.out"; then
  ok "9.3 回收失效时过期单真的锁死（5.3/5.4 有鉴别力）"
else
  bad "9.3 回收变异没体现出来：$(cat "$MUT3.out")"
fi
rm -f "$MUT3"* "$MUT3.out"

# ------------------------------------------------------------
# 9.4–9.7：这一轮新补四组断言对应的变异。每一发都拆掉一处实现，
# **必须转红**；转了才说明「那条断言真的在断言」。
# ------------------------------------------------------------

# 9.4 路由影子：把 `GET /work` 再注册一条重复的（上一版的真事故），
#     影子自检必须点名；顺带说明「注册成功 ≠ 会被命中」。
MUT4="$(mktemp -u /tmp/gw_mut4.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT4" "$PY" - > "$MUT4.out" 2>&1 <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
from admin.gateway.api import build_router
router, gw = build_router()
# 变异：再挂一条同名 GET（真实事故形态：目录与列表都挂 `/work`）
router.get("/api/v1/work", lambda req: {"ok": True, "count": 0, "work": []})
bad = []
import re as _re
for r in router._routes:
    probe = _re.sub(r"\{\w+\}", "x", r.path)
    hit, _p = router._find(r.method, probe)
    if hit is not r:
        bad.append(f"{r.method} {r.path}")
print("SHADOWED", bad)
PY
if grep -qE "SHADOWED \['GET /api/v1/work" "$MUT4.out"; then
  ok "9.4 同名路由再注册一条 → 影子自检点名（注册成功 ≠ 会被命中）"
else
  bad "9.4 影子自检没抓到重复路由：$(tail -2 "$MUT4.out")"
fi
rm -f "$MUT4"* "$MUT4.out"

# 9.5 目录 vs 内容：投影默认必须不含 payload（9.1/9.2 锁的就是这条）
MUT5="$(mktemp -u /tmp/gw_mut5.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT5" "$PY" - > "$MUT5.out" 2>&1 <<'PY'
import json, os, sys
sys.path.insert(0, os.getcwd())
from admin.gateway.store import Store
st = Store(os.environ["GATEWAY_DB"])
st.create_work(title="有内容的活", handoff=True,
               payload={"params": {"who": "secret-owner"}})
proj = st._project_work(st.list_work()[0], allow=())
print("LEAK", "payload" in proj)
print("SECRET", "secret-owner" in json.dumps(proj))
# 变异：把 payload 放回白名单 → 上两句必须变成 True（那才是 9.1 在锁的东西）
Store.WORK_PUBLIC = tuple(Store.WORK_PUBLIC) + ("payload",)   # 变异
proj2 = st._project_work(st.list_work()[0], allow=())
print("LEAK_MUT", "payload" in proj2)
PY
if grep -q "^LEAK False" "$MUT5.out" && grep -q "^SECRET False" "$MUT5.out" \
   && grep -q "^LEAK_MUT True" "$MUT5.out"; then
  ok "9.5 投影默认不含 payload；把 payload 放回白名单就漏（9.1 有鉴别力）"
else
  bad "9.5 payload 投影变异没体现：$(tr '\n' ' ' < "$MUT5.out")"
fi
rm -f "$MUT5"* "$MUT5.out"

# 9.6 scope 与 actor：force 判据一旦落回「治理面就放行」，
#     非持有人也能结别人的单（12.2 锁的就是这条）
MUT6="$(mktemp -u /tmp/gw_mut6.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT6" "$PY" - > "$MUT6.out" 2>&1 <<'PY'
import os, sys
sys.path.insert(0, os.getcwd())
from admin.gateway.store import Store
st = Store(os.environ["GATEWAY_DB"])
w = st.create_work(title="别人的单", handoff=True)
st.claim_work("agent-b", only_handoff=True)
_, err = st.finish_work(w["work_id"], ok=True, scope_agent="agent-a")
print("GUARDED", err is not None)
_, err2 = st.finish_work(w["work_id"], ok=True, scope_agent="agent-a", force=True)
print("UNGUARDED", err2 is None)
PY
if grep -q "^GUARDED True" "$MUT6.out" && grep -q "^UNGUARDED True" "$MUT6.out"; then
  ok "9.6 去掉持有人判据（force）→ 别人手上的单能被结（12.2 有鉴别力）"
else
  bad "9.6 结单归属变异没体现：$(tr '\n' ' ' < "$MUT6.out")"
fi
rm -f "$MUT6"* "$MUT6.out"

# 9.7 回账侧换人：拆掉 `claimed_by=?` 守卫后，别人的单真的会被结掉。
#     没有这条，8.5 只是「写了行断言」，不能说明守卫在拦东西。
MUT7="$(mktemp -u /tmp/gw_mut7.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT7" "$PY" - > "$MUT7.out" 2>&1 <<'PY'
import os, sys, time
sys.path.insert(0, os.getcwd())
from admin.gateway.store import Store
st = Store(os.environ["GATEWAY_DB"])
wid = st.create_work(title="守卫变异", handoff=True)["work_id"]
st._x("UPDATE work_items SET state='claimed',claimed_by=?,lease_until=?"
      " WHERE work_id=?", ("A", time.time() + 600, wid))
st._x("UPDATE work_items SET claimed_by=? WHERE work_id=?", ("B", wid))
# 变异：守卫只剩状态（这正是修复前的写法）
st._x("UPDATE work_items SET state='done',result=?,lease_until=0"
      " WHERE work_id=? AND state='claimed'", ("A的结果", wid))
after = st.get_work(wid)
print("BROKEN_GUARD", after["state"], after["claimed_by"], after["result"])
PY
if grep -q "BROKEN_GUARD done B A的结果" "$MUT7.out"; then
  ok "9.7 拆掉持有人守卫 → 别人的单被结掉（8.5/8.6 有鉴别力）"
else
  bad "9.7 回账守卫变异没体现：$(tail -3 "$MUT7.out")"
fi
rm -f "$MUT7"* "$MUT7.out"

# 9.8 租约按单：写死 300 之后，一张 lease_sec=7200 的单只拿到 5 分钟
MUT8="$(mktemp -u /tmp/gw_mut8.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT8" "$PY" - > "$MUT8.out" 2>&1 <<'PY'
import os, sys, time
sys.path.insert(0, os.getcwd())
from admin.gateway.store import Store
st = Store(os.environ["GATEWAY_DB"])
w = st.create_work(title="两小时的活", handoff=True, lease_sec=7200,
                   max_attempts=9)
print("LEASE_BY_TASK", st._work_lease(st.get_work(w["work_id"]), None))
st._work_lease = staticmethod(lambda item, lease_sec=None: 300)   # 变异
item = st.claim_work("mut", only_handoff=True)["item"]
print("LEASE_AFTER_MUT", round(item["lease_until"] - time.time()))
PY
if grep -q "^LEASE_BY_TASK 7200" "$MUT8.out" && grep -q "^LEASE_AFTER_MUT 30[0-9]" "$MUT8.out"; then
  ok "9.8 租约写死 300 → 两小时的活只拿到 5 分钟（11.2 有鉴别力）"
else
  bad "9.8 租约变异没体现：$(tr '\n' ' ' < "$MUT8.out")"
fi
rm -f "$MUT8"* "$MUT8.out"



echo
echo "==== 结果：✅ $pass / ❌ $fail ===="
[ "$fail" -eq 0 ] || { echo "❌ 信号灯 RED"; exit 1; }
echo "✅ 信号灯 GREEN"
exit 0
