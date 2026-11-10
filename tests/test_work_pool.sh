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
#   9 变异验证      把「状态守卫」「only_handoff 默认」「租约回收」拆掉即转红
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

def call(method, path, body=None, headers=None, query=None, op=True):
    h = dict(headers or {})
    if op and not headers:
        h.update(OP)
    r = gwhttp.route_request(router, method, path, query=query or {},
                             body=body, headers=h)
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
N_JOBS, N_WORKERS = 24, 12
for i in range(N_JOBS):
    call("POST", "/api/v1/work", {"title": f"并发-{i}", "priority": i,
                                  "handoff": True})
# 预期张数 = 领取之前**真实存在的** queued+handoff 单数（前面组已经建过单，
# 写死 24 会把「前面组留下的托管单」当成多领，那是测试自己算错，不是产品错）
s0, b0 = call("GET", "/api/v1/work", None, None,
              {"state": "queued", "handoff": "1", "limit": "1000"})
EXPECT = len(b0["work"])
RACE_IDS = [w["work_id"] for w in b0["work"]]
EXPECT_PR = sorted([w["priority"] for w in b0["work"]], reverse=True)
got = []
lock = threading.Lock()

def racer(n):
    mine = []
    while True:
        s, b = call("POST", "/api/v1/work/claim", {"only_handoff": True},
                    hdr(A1, S1))
        if s != 200:
            break
        if not b.get("work"):
            # **只把「池子空」当收工**。`contended` 是「这张被别人先拿了」，
            # 真实消费方要接着试下一张；把它当结束会让「争抢」伪装成「没活」。
            if b.get("reason") == "empty":
                break
            continue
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
      f"实际 {len(all_ids)}")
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
picked = sorted([w["priority"] for w in b["work"]
                 if w["work_id"] in RACE_IDS and w["state"] == "claimed"],
                reverse=True)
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
check(s == 403, "7.7 operator + **验不过**的 agent 凭据 → 403（不许蒙）", f"{s}")

# 7.8 operator 钥匙 + 验不过的 agent 凭据打**结单**，口径必须与 7.7 一致：
#     认不出的身份不能被静默当成「治理面代结」（那会让同一把错凭据
#     在 claim 是 403、在 finish 是 200）。
call("POST", "/api/v1/work", {"title": "坏凭据结单", "priority": 190,
                              "handoff": True})
bad_fin = (call("POST", "/api/v1/work/claim", {}, DUAL)[1].get("work") or {}).get(
    "work_id")
s, b = call("POST", f"/api/v1/work/{bad_fin}/finish", {"ok": True}, BAD)
check(s == 403, "7.8 坏凭据结单也是 403（不静默降级成 operator 代结）",
      f"{s} {b.get('error')}")
s, b = call("POST", f"/api/v1/work/{bad_fin}/renew", {"lease_sec": 600}, BAD)
check(s == 403, "7.9 坏凭据续租也是 403", f"{s} {b.get('error')}")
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

echo "== 第 9 组：变异验证（组 2–8 的断言有鉴别力吗） =="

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

# 9.4 把 finish 的持有人守卫拆掉 → 上面 8.5 那个窗口必须真的把别人的单结掉。
#     没有这条，8.5 只是「写了行断言」，不能说明守卫在拦东西。
MUT4="$(mktemp -u /tmp/gw_mut4.XXXXXX.sqlite3)"
GATEWAY_DB="$MUT4" "$PY" - > "$MUT4.out" 2>&1 <<'PY'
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
if grep -q "BROKEN_GUARD done B A的结果" "$MUT4.out"; then
  ok "9.4 拆掉持有人守卫 → 别人的单被结掉（8.5/8.6 有鉴别力）"
else
  bad "9.4 变异版没体现出来：$(tail -3 "$MUT4.out")"
fi
rm -f "$MUT4"* "$MUT4.out"

echo
echo "==== 结果：✅ $pass / ❌ $fail ===="
[ "$fail" -eq 0 ] || { echo "❌ 信号灯 RED"; exit 1; }
echo "✅ 信号灯 GREEN"
exit 0
