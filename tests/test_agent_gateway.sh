#!/usr/bin/env bash
# ============================================================
# Agent 网关信号灯（agent gateway）
# ------------------------------------------------------------
# 口径：不采信自述。每条断言都是「跑一次 → 看输出」。
# 七组：
#   1 静态结构      包/入口/无第三方依赖/无上游耦合/手册存在
#   2 规则准入      放行/待验/拒绝/默认拒绝（fail-closed）
#   3 生命周期      合法跃迁放行、非法跃迁硬拒
#   4 触发与消息    扇出只给 active、未订阅收不到、ack 闭环
#   5 路由与中间件  404/405/401、版本前缀、错误形状统一
#   6 批量接入      预演不写库、批量落库、幂等重跑
#   7  鉴权与密钥（Issue #34）两个平面 / 自限 / 无明文 / 无匿名探测面
#   8  加固闸门            限流 429（额度降到 1 逼出来）/ 默认令牌必须自己招认
#   9  哈希与吊销          库里不存明文 / 吊销后旧密钥作废 / 轮换后旧密钥作废
#   10 事件源与自描述      触发要 operator、/meta 不带运行态、层级在自述里
#   11 审计留痕            拒绝也进流水、actor 是已认证身份不是自报
#   12 回调地址闸门        SSRF：协议/回环/私有段/元数据，预演与真写同结论
#   13 审计链              改一行就断在那一行；安全态势与自检同结论
#   14 运维清理            过期 nonce 可清；清理要 operator
# 无需网络、无需上游 local-agent，直接用 router 直调（不起端口）。
# ============================================================
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PY:-python3}"
pass=0; fail=0

ok()  { echo "  ✅ $1"; pass=$((pass+1)); }
bad() { echo "  ❌ $1"; fail=$((fail+1)); }

TMPDB="$(mktemp -u /tmp/gw_test.XXXXXX.sqlite3)"
export GATEWAY_DB="$TMPDB"
OUT="$TMPDB.out"
cleanup() { rm -f "$TMPDB" "$TMPDB-wal" "$TMPDB-shm" "$TMPDB.rules.json" "$OUT"; }
trap cleanup EXIT

echo "== 第 1 组：静态结构与解耦 =="

for f in admin/gateway/__init__.py admin/gateway/__main__.py admin/gateway/store.py \
         admin/gateway/rules.py admin/gateway/handlers.py admin/gateway/router.py \
         admin/gateway/api.py admin/gateway/http.py admin/gateway/signing.py; do
  test -f "$f" && ok "1.x 存在 $f" || bad "1.x 缺 $f"
done

# 1.6 不引第三方依赖（本仓纪律：能标准库解决就不加依赖）
if grep -rnE "^\s*(import|from)\s+(fastapi|flask|starlette|uvicorn|pydantic|requests)" \
     admin/gateway/ >/dev/null 2>&1; then
  bad "1.6 网关引入了第三方依赖（应为纯标准库）"
else
  ok "1.6 网关无第三方依赖（纯标准库可跑）"
fi

# 1.7 不与上游耦合：不 import local-agent 的模块
if grep -rnE "(import|from)\s+(local_agent|dispatcher|collab|entries|data)\b" \
     admin/gateway/ >/dev/null 2>&1; then
  bad "1.7 网关 import 了上游模块（耦合未解除）"
else
  ok "1.7 网关零上游耦合（不 import local-agent 任何模块）"
fi

# 1.8 对接手册存在且提到协议要点
test -f docs/AGENT-ONBOARDING.md \
  && grep -q "api/v1" docs/AGENT-ONBOARDING.md \
  && ok "1.8 对接手册存在且含协议路径" || bad "1.8 对接手册缺失/不完整"

# 1.9 示例客户端存在
test -f docs/examples/agent_client.py && ok "1.9 对接示例客户端存在" || bad "1.9 示例客户端缺失"

echo "== 第 2–7 组：业务断言（router 直调） =="

"$PY" - > "$OUT" 2>&1 <<'PY'
import json, os, sys
sys.path.insert(0, os.getcwd())
from admin.gateway.api import build_router
from admin.gateway import auth as _auth_mod
from admin.gateway import http as gwhttp

router, gw = build_router()
FW = []

# 治理面钥匙。注册/触发/读全景现在都要它——这是 Issue #34 改的口径，
# 下面凡是不显式带头的地方都走这里；**要验「没钥匙会怎样」的用例显式传 {}**。
OP = {"X-Operator-Token": os.environ.get("GATEWAY_OPERATOR_TOKEN", "op_local_dev_token")}

def call(method, path, body=None, headers=None, query=None, op=True):
    # `headers` 显式给了 → **就是它说了算**，不再叠 operator 钥匙。
    # 否则「agent 想动别人」会被测试自己偷偷升格成 operator，
    # 自限那两条断言就会绿得毫无意义（踩过：7.6/7.7 先在正确实现下 FAIL 过一次）。
    h = dict(headers or {})
    if op and not headers:
        for k, v in OP.items():
            h.setdefault(k, v)
    r = gwhttp.route_request(router, method, path, query=query or {},
                             body=body, headers=h)
    return r.status, r.body

def check(cond, tag, detail=""):
    FW.append((bool(cond), tag, detail))

# ---------- 组 2：规则准入 ----------
s, b = call("POST", "/api/v1/agents", {"name": "self-a", "project": "dongjiagoushi",
                                        "endpoint": "http://h/1"})
check(s == 200 and b["agent"]["state"] == "active", "2.1 受信项目免审直接 active",
      f"{s} {b.get('error')}")
self_id = b["agent"]["agent_id"]; self_sec = b["credential"]["secret"]

s, b = call("POST", "/api/v1/agents", {"name": "ext-a", "project": "acme",
                                        "endpoint": "http://h/2"})
check(s == 200 and b["agent"]["state"] == "pending", "2.2 外部项目进 pending（不假绿）",
      f"{b['agent']['state']}")

s, b = call("POST", "/api/v1/agents", {"name": "bad", "project": "acme",
                                        "endpoint": " "})
check(s == 403 and "deny-empty" in json.dumps(b), "2.3 缺字段拒（403 + 规则 id 可溯）",
      f"{s} {b.get('error')}")

s, b = call("POST", "/api/v1/agents", {"name": "miss", "project": "x"})
check(s == 422, "2.4 缺必填字段 → 422", f"{s}")

rules_path = os.environ["GATEWAY_DB"] + ".rules.json"
with open(rules_path, "w") as f:
    json.dump({"rules": [{"id": "only-trusted", "when": {"project_in": ["onlythis"]},
                          "then": {"admit": True, "state": "active"}}]}, f)
os.environ["GATEWAY_RULES"] = rules_path
import importlib
import admin.gateway.rules as _r
importlib.reload(_r)
s, b = call("POST", "/api/v1/agents", {"name": "nope", "project": "other",
                                        "endpoint": "http://h/9"})
check(s == 403 and "无规则命中" in b.get("error", ""), "2.5 无规则命中 = 默认拒绝（fail-closed）",
      f"{s} {b.get('error')}")
os.environ.pop("GATEWAY_RULES")
# 还原内置规则
importlib.reload(_r)
gw.ruleset = None

# ---------- 组 3：生命周期 ----------
s, b = call("POST", f"/api/v1/agents/{self_id}/suspend",
            {"reason": "test"}, {"X-Agent-Id": self_id, "X-Agent-Secret": self_sec})
check(s == 200 and b["agent"]["state"] == "suspended", "3.1 active→suspended 合法", f"{s}")
s, b = call("POST", f"/api/v1/agents/{self_id}/activate",
            {}, {"X-Agent-Id": self_id, "X-Agent-Secret": self_sec})
check(s == 200 and b["agent"]["state"] == "active", "3.2 suspended→active 合法", f"{s}")
s, b = call("POST", f"/api/v1/agents/{self_id}/retire",
            {"reason": "done"}, {"X-Agent-Id": self_id, "X-Agent-Secret": self_sec})
check(s == 200 and b["agent"]["state"] == "retired", "3.3 active→retired 合法", f"{s}")
s, b = call("POST", f"/api/v1/agents/{self_id}/activate",
            {}, {"X-Agent-Id": self_id, "X-Agent-Secret": self_sec})
check(s == 409, "3.4 retired 是终态，再激活 → 409（非法跃迁硬拒）", f"{s} {b.get('error')}")

# ---------- 组 4：触发与消息 ----------
def register_active(name, project, subs):
    s, b = call("POST", "/api/v1/agents",
                {"name": name, "project": project, "endpoint": f"http://h/{name}",
                 "subscriptions": subs})
    return b["agent"]["agent_id"], b["credential"]["secret"]

def agent_hdr(aid, sec):
    return {"X-Agent-Id": aid, "X-Agent-Secret": sec}

a1, s1 = register_active("live-1", "dongjiagoushi", [{"event_type": "issue.comment"}])
a2, s2 = register_active("live-2", "dongjiagoushi", [{"event_type": "pr.review"}])
s, b = call("POST", "/api/v1/agents", {"name": "pend-1", "project": "acme",
                                        "endpoint": "http://h/p",
                                        "subscriptions": [{"event_type": "issue.comment"}]})
pend_id = b["agent"]["agent_id"]

s, b = call("POST", "/api/v1/events", {"event_type": "issue.comment",
                                       "payload": {"issue": 32}})
check(s == 200 and b["dispatched"] == 1, "4.1 触发按订阅扇出，只投匹配事件类型",
      f"dispatched={b.get('dispatched')}")

s, b = call("GET", f"/api/v1/agents/{a1}/messages",
            None, {"X-Agent-Id": a1, "X-Agent-Secret": s1})
check(s == 200 and b["count"] == 1, "4.2 active agent 拉到消息", f"{b.get('count')}")
msgs = b["messages"]; mid = msgs[0]["msg_id"]

s, b = call("GET", f"/api/v1/agents/{a2}/messages",
            None, {"X-Agent-Id": a2, "X-Agent-Secret": s2})
check(s == 200 and b["count"] == 0, "4.3 未订阅该事件类型的 active 收不到", f"{b.get('count')}")

s, b = call("POST", f"/api/v1/agents/{a1}/messages/{mid}/ack", {"ok": True},
            {"X-Agent-Id": a1, "X-Agent-Secret": s1})
check(s == 200 and b["message"]["status"] == "acked", "4.4 ack 闭环", f"{b.get('message')}")

s, b = call("POST", f"/api/v1/agents/{a2}/messages/{mid}/ack", {"ok": True},
            {"X-Agent-Id": a2, "X-Agent-Secret": s2})
check(s == 404, "4.5 别人的消息确认不了（404）", f"{s}")

# pending 的 agent 收不到触发（这是「不假投」的关键断言）。
# 两条路都要挡住，且**判据不同**：
#   ① 带错凭据 → 401（认证先拦，不泄任何内容）
#   ② 用 operator 钥匙（治理面允许）→ 200，但 count 必须是 0 ——
#      「拉得到自己」不等于「收到过消息」，pending 就是不该收。
s, b = call("GET", f"/api/v1/agents/{pend_id}/messages",
            None, {"X-Agent-Id": pend_id, "X-Agent-Secret": "x"}, op=False)
check(s == 401, "4.6 pending agent 用错凭据拉消息被拒（401，未泄内容）", f"{s}")
s, b = call("GET", f"/api/v1/agents/{pend_id}/messages")
check(s == 200 and b.get("count") == 0,
      "4.7 pending 没收到过触发（count=0，不假投）", f"{b.get('count')}")

# ---------- 组 5：路由与中间件 ----------
s, b = call("GET", "/api/v1/nope")
check(s == 404, "5.1 未知路径 → 404", f"{s}")
s, b = call("GET", "/api/v1/events")
check(s == 405, "5.2 路径存在但方法不对 → 405（不是 404）", f"{s}")
s, b = call("POST", f"/api/v1/agents/{a1}/suspend", {"reason": "x"}, op=False)
check(s == 401, "5.3 写操作无凭据 → 401", f"{s}")
s, b = call("POST", f"/api/v1/agents/{a1}/suspend", {"reason": "x"},
            {"X-Agent-Id": a1, "X-Agent-Secret": "wrong"}, op=False)
check(s == 401 and "凭据不符" in b.get("error", ""), "5.4 错凭据 → 401", f"{s}")
s, b = call("GET", "/api/v1/meta")
check(b.get("api_prefix") == "/api/v1" and len(b.get("endpoints", [])) >= 15,
      "5.5 /meta 自述带版本前缀与全部端点", f"{b.get('version')} {len(b.get('endpoints', []))}")

badshape = []
for method, path in [("GET", "/api/v1/nope"), ("GET", "/api/v1/events"),
                     ("POST", "/api/v1/agents")]:
    s, b = call(method, path, {} if method == "POST" else None, op=False)
    if not (isinstance(b, dict) and b.get("ok") is False and "error" in b):
        badshape.append(f"{method} {path} -> {b}")
check(not badshape, "5.6 错误响应形状统一（ok:false + error）", "; ".join(badshape))

# ---------- 组 6：批量接入 ----------
batch = [{"name": f"bulk{i}", "project": "trusted-org",
          "endpoint": f"http://h/b{i}"} for i in range(8)]
batch.append({"name": "bulk-bad", "project": "trusted-org", "endpoint": ""})

s, b = call("POST", "/api/v1/rules/dry-run", {"agents": batch})
n_before = gw.store.count_agents()
check(s == 200 and b["summary"]["allow"] == 8 and b["summary"]["deny"] == 1,
      "6.1 预演给出准确 summary（8 allow / 1 deny）", f"{b.get('summary')}")
check(gw.store.count_agents() == n_before, "6.2 预演不写库（agent 数不变）",
      f"{n_before} -> {gw.store.count_agents()}")

s, b = call("POST", "/api/v1/agents/batch", {"agents": batch, "batch": "onboard-1"})
check(s == 200 and b["summary"]["created"] == 8 and b["summary"]["rejected"] == 1,
      "6.3 批量落库 8 建 1 拒", f"{b.get('summary')}")

s, b = call("POST", "/api/v1/agents", {"name": "bulk0", "project": "trusted-org",
                                        "endpoint": "http://h/b0"})
check(s == 200 and b.get("idempotent") is True, "6.4 重复注册幂等（返回既有 agent）",
      f"{b.get('idempotent')}")

s, b = call("GET", "/api/v1/agents", query={"limit": "1000"})
names = {a["name"] for a in b["agents"]}
check("bulk-bad" not in names, "6.5 被拒的 agent 不落库", "bulk-bad 落库了")

# 6.6 审计 append-only：有 register/transition/trigger 记录
s, b = call("GET", "/api/v1/audit", query={"limit": "200"})
acts = [x["action"] for x in b["audit"]]
check("agent.register" in acts and "event.trigger" in acts and "agent.transition" in acts,
      "6.6 审计流水覆盖注册/触发/跃迁", f"{sorted(set(acts))[:6]}")

# ---------- 组 7：鉴权与密钥（两个平面） ----------
# 判据不是「带了 token 能过」，而是**不带就该被挡**——所以这几条全部 op=False。
for path in ("/api/v1/agents", "/api/v1/subscriptions", "/api/v1/messages",
             "/api/v1/audit", "/api/v1/rules", "/api/v1/security"):
    s, b = call("GET", path, op=False)
    check(s == 401, f"7.1 匿名读 {path} → 401（治理面不裸奔）", f"{s}")

s, b = call("POST", "/api/v1/events", {"event_type": "issue.comment",
                                       "payload": {}}, op=False)
check(s == 401, "7.2 匿名触发事件被拒（事件源要 operator，不能伪造扇出）",
      f"{s}")

s, b = call("POST", "/api/v1/agents",
            {"name": "sneak", "project": "x", "endpoint": "http://h/s"}, op=False)
check(s == 401, "7.3 匿名注册被拒（不能往注册表灌身份）", f"{s}")

s, b = call("POST", "/api/v1/rules/dry-run", {"agents": []}, op=False)
check(s == 401, "7.4 匿名预演被拒（规则/规模是侦察面）", f"{s}")

# 401 的措辞要分档：说清要谁的钥匙，不然对接方不知道去找谁
s, b = call("GET", "/api/v1/agents", op=False)
check("operator" in json.dumps(b, ensure_ascii=False),
      "7.5 401 措辞分档（说要 operator 钥匙，不是笼统「缺少凭据」）",
      str(b.get("error"))[:60])

# 7.5b **令牌内容要被校验**，不能「带了就算」（这是最像加固的假加固）
s, b = call("GET", "/api/v1/agents", None, {"X-Operator-Token": "wrong-token"})
check(s == 401, "7.5b 错的 operator 令牌 → 401（带了钥匙 ≠ 钥匙对）", f"{s}")
s, b = call("GET", "/api/v1/agents", None, {"X-Operator-Token": "op_local_dev_token"})
check(s == 200, "7.5c 对的 operator 令牌 → 200（反向锁：不能一味拒）", f"{s}")

# 自限：agent 只能动自己。
# 这里**新建两个 active agent**，不用前面的 a1（它在第 3 组已被退役，
# 拿它测自限会同时撞上「已退役」和「不是自己」两种情况，判据就不干净了）。
self_a, self_sec = register_active("scope-self", "dongjiagoushi", [])
other_a, other_sec = register_active("scope-other", "dongjiagoushi", [])
s, b = call("GET", f"/api/v1/agents/{other_a}", None, agent_hdr(self_a, self_sec))
check(s == 403 and b.get("need") == "operator_or_self",
      "7.6 agent 读**别人**的详情 → 403（自限）", f"{s} {b.get('error')}")
s, b = call("POST", f"/api/v1/agents/{other_a}/suspend", {"reason": "x"},
            agent_hdr(self_a, self_sec))
check(s == 403, "7.7 agent 停**别人**的 agent → 403（自限）", f"{s}")
s, b = call("GET", f"/api/v1/agents/{self_a}", None, agent_hdr(self_a, self_sec))
check(s == 200, "7.8 agent 读自己 → 200（自限没把正常路也堵了）", f"{s}")

# 匿名 + 自限路由：要出 401（未认证）而不是 403（越权）
s, b = call("POST", f"/api/v1/agents/{self_a}/suspend", {"reason": "x"}, op=False)
check(s == 401, "7.9 匿名碰自限路由 → 401（先要钥匙，不是先判范围）", f"{s}")

# ---------- 组 8：加固闸门 ----------
s, b = call("GET", "/api/v1/security")
sec = b.get("security") or {}
check(sec.get("credential") == "hashed",
      "8.1 /security 自报凭据存储形态为 hashed", str(sec.get("credential")))
check(sec.get("operator_token_default") is True,
      "8.2 未换默认令牌时 /security 必须自己招认（不许看着绿）",
      str(sec.get("operator_token_default")))

# 8.1b 凭据形态必须是**库里的真值**，不是一句写死的 `hashed`。
#      老库（升级前直接存明文）里那几行不会被升级代码自动改写，
#      这时报 `hashed` 就是「看着绿、其实没加固」 —— 而 /security 正是
#      部署方判断「要不要现在轮换」的依据。
#      做法：把一行改回明文，看自报会不会跟着变；再改回来，看它会不会变回去。
#      只验「默认情况报 hashed」是不够的（写死常量也能过）。
import sqlite3 as _sq
_con = _sq.connect(os.environ["GATEWAY_DB"])
_row = _con.execute("SELECT agent_id,secret FROM agents WHERE state='active' LIMIT 1").fetchone()
if _row is None:
    _row = _con.execute("SELECT agent_id,secret FROM agents LIMIT 1").fetchone()
_orig = _row[1]
_con.execute("UPDATE agents SET secret=? WHERE agent_id=?", ("ak_plaintext_0011", _row[0]))
_con.commit(); _con.close()
s, b = call("GET", "/api/v1/security")
# 这时库里**混着**明文与哈希 → 正确答案是 `mixed`，不是 `hashed`。
# 判据取「不再是 hashed」而不是「等于 plaintext」：混着就是混着，
# 报 plaintext 也不对（会把「只有一行没升级」说成「全都没升级」）。
_form = (b or {}).get("security", {}).get("credential")
check(s == 200 and _form == "mixed",
      "8.1b 有历史明文行时自报 mixed（不写死 hashed）", str(_form))

_con = _sq.connect(os.environ["GATEWAY_DB"])
_con.execute("UPDATE agents SET secret=? WHERE agent_id=?", (_orig, _row[0]))
_con.commit(); _con.close()
s, b = call("GET", "/api/v1/security")
check((b or {}).get("security", {}).get("credential") == "hashed",
      "8.1c 改回哈希后自报回 hashed（这条判据会跟着库变，不是恒真）",
      str((b or {}).get("security", {}).get("credential")))
check(bool(sec.get("operator_token_advice")),
      "8.3 招认的同时要给补法（否则只是一句抱怨）",
      str(sec.get("operator_token_advice"))[:40])

# 限流：把额度临时降到 1，第二次必须 429 且带 Retry-After
_lv = _auth_mod.RATE_LIMITS["operator"]["read"]
_auth_mod.RATE_LIMITS["operator"]["read"] = 1
gw.limiter.reset()
s1_, b1_ = call("GET", "/api/v1/security")
s2_, b2_ = call("GET", "/api/v1/security")
_auth_mod.RATE_LIMITS["operator"]["read"] = _lv
gw.limiter.reset()
check(s1_ == 200 and s2_ == 429,
      "8.4 超过额度 → 429（有钥匙也不许刷）", f"{s1_}/{s2_}")
check(b2_.get("rate", {}).get("limit") == 1 and "retry_after" in b2_.get("rate", {}),
      "8.5 429 带额度与 Retry-After（可判可退避）", str(b2_.get("rate")))

# ---------- 组 9：哈希与吊销 ----------
import sqlite3 as _sq
_row = _sq.connect(os.environ["GATEWAY_DB"]).execute(
    "SELECT secret,secret_fp FROM agents WHERE agent_id=?", (self_a,)).fetchone()
check(_row and _row[0] and _row[0] != self_sec,
      "9.1 库里存的不是明文（明文只在注册响应给一次）", str(_row[0])[:12])
check(_row and _row[0].count("$") == 1 and len(_row[0]) > 40,
      "9.2 存的是加盐哈希（salt$sha256）", str(_row[0])[:16])
check(_row and _row[1] == self_sec[:8],
      "9.3 指纹留着（对账用：前 8 位，不能当钥匙）", str(_row[1]))

s, b = call("POST", f"/api/v1/agents/{self_a}/rotate")
new_sec = (b.get("credential") or {}).get("secret")
check(s == 200 and new_sec and new_sec != self_sec,
      "9.4 轮换签发新凭据", f"{s}")
s, b = call("GET", f"/api/v1/agents/{self_a}/messages", None,
            agent_hdr(self_a, self_sec), op=False)
check(s == 401, "9.5 轮换后**旧**凭据当场失效", f"{s}")
s, b = call("GET", f"/api/v1/agents/{self_a}/messages", None,
            agent_hdr(self_a, new_sec), op=False)
check(s == 200, "9.6 轮换后新凭据可用（换了不是锁死）", f"{s}")

s, b = call("POST", f"/api/v1/agents/{self_a}/revoke", {"reason": "test"})
check(s == 200 and b.get("credential") is None,
      "9.7 吊销不回报新明文（吊销不是换钥匙）", str(b.get("credential")))
s, b = call("GET", f"/api/v1/agents/{self_a}/messages", None,
            agent_hdr(self_a, new_sec), op=False)
check(s == 401, "9.8 吊销后该凭据作废", f"{s}")
s, b = call("GET", f"/api/v1/agents/{self_a}", None, op=True)
check(s == 200 and b.get("agent", {}).get("state") == "active",
      "9.9 吊销后 agent 仍在注册表里（吊销的是钥匙，不是身份）", f"{s}")

# 9.10 吊销后再轮换应能恢复（吊销不是不可逆的死锁）
s, b = call("POST", f"/api/v1/agents/{self_a}/rotate")
rec = (b.get("credential") or {}).get("secret")
s, b = call("GET", f"/api/v1/agents/{self_a}/messages", None,
            agent_hdr(self_a, rec), op=False)
check(s == 200, "9.10 吊销后可轮换恢复（不是死锁）", f"{s}")

# ---------- 组 10：事件源与自描述 ----------
s, b = call("GET", "/api/v1/meta", op=False)
txt = json.dumps(b, ensure_ascii=False)
check(s == 200, "10.1 /meta 匿名可读（对接方要能先看协议）", f"{s}")
check("agents" not in b and "overview" not in b,
      "10.2 /meta 不带运行态（自描述 ≠ 侦察面；注册表不能从这漏）",
      str([k for k in b.keys()])[:60])
eps = {e["path"]: e for e in b.get("endpoints", [])}
check(eps.get("/api/v1/agents", {}).get("level") == "operator",
      "10.3 自描述里带 level（对接方能判该找谁要钥匙）",
      str(eps.get("/api/v1/agents")))
check(all("level" in e for e in b.get("endpoints", [])),
      "10.4 每条路由都声明 level（漏一条就是漏一条路）", "")
# 10.4b `auth=False` 只能出现在 anonymous 路由上。
# 「auth 说不要钥匙、level 说要 operator」这种自相矛盾的描述，
# 会让对接方按 auth 写客户端然后全 401 —— 两个字段必须一致。
bad_pairs = [(e["path"], e["auth"], e["level"]) for e in b.get("endpoints", [])
             if (not e["auth"]) and e["level"] != "anonymous"]
check(not bad_pairs, "10.4b `auth=False` 只出现在 anonymous 路由（描述不自相矛盾）",
      str(bad_pairs[:3]))
check(sum(1 for e in b.get("endpoints", []) if not e["auth"]) == 2,
      "10.4c 匿名路由只剩 2 条（自描述 + 健康）——旧口径是 15 条",
      str([e["path"] for e in b.get("endpoints", []) if not e["auth"]]))
s, b = call("GET", "/api/v1/health", op=False)
h = b.get("overview", {})
check(h.get("agents", {}).get("total", 0) > 0
      and h.get("security", {}).get("operator_token_default") is True,
      "10.5 /health 匿名可读但含「仍在用默认令牌」的告警（部署方能一眼看见）",
      str(h.get("security", {}).get("operator_token_default")))

# ---------- 组 10b：响应头必须 latin-1 安全（真端口才暴露得出来） ----------
# 这一条是踩出来的：认证提示里带中文，塞进响应头会让整个响应在 send_header
# 处抛 UnicodeEncodeError → 连接被断（客户端只看到 RemoteDisconnected，
# 页面全白）。router 直调**测不出来**，必须起真端口。
import threading, urllib.request, urllib.error
from http.server import HTTPServer
from admin.gateway.http import handler_class as _hc

_srv = HTTPServer(("127.0.0.1", 0), _hc(router, gw))
_port = _srv.server_address[1]
threading.Thread(target=_srv.serve_forever, daemon=True).start()

def _real(path, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{_port}{path}")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.loads(e.read().decode())
    except Exception as e:  # 连接被断也在这一类
        return -1, {}, {"error": f"{type(e).__name__}: {e}"}

try:
    st, hd, bd = _real("/api/v1/meta")
    check(st == 200, "10b.1 真端口 GET /meta 通（头里没塞非 latin-1 字符）",
          f"{st} {str(bd)[:60]}")
    check(all(all(ord(ch) < 128 for ch in k + str(v)) for k, v in hd.items()),
          "10b.2 响应头全 ASCII（中文提示不能进头）",
          str([k for k, v in hd.items() if any(ord(c) > 127 for c in str(v))]))
    st, hd, bd = _real("/api/v1/agents")
    check(st == 401, "10b.3 真端口匿名 /agents → 401（连接没被断）", f"{st}")
    check(any("nonascii" in str(v) or all(ord(c) < 128 for c in str(v))
              for v in hd.values()),
          "10b.4 中文提示被转写成 ASCII 摘要（`X-Auth-Note` 可读）",
          str(hd.get("X-Auth-Note"))[:80])
finally:
    _srv.shutdown()

# ---------- 组 10c：队列语义与参数校验（对端要靠这两条对齐） ----------
# 这一组是「本地中控接上去之后能不能按预期工作」的判据：
# 订单来了要**按到达顺序**被处理，参数写错要说是参数错（422），不是服务端 500。

s, b = call("POST", "/api/v1/agents", {"name": "fifo-1", "project": "piliangzijiedan-dong",
                                        "endpoint": "http://h/f1",
                                        "subscriptions": [{"event_type": "order.created"}]})
_fid = b["agent"]["agent_id"]
_fsec = ((b or {}).get("credential") or {}).get("secret", "")
for i in range(3):
    call("POST", "/api/v1/events", {"event_type": "order.created",
                                    "payload": {"order_id": f"o-{i}"}})
s, b = call("GET", f"/api/v1/agents/{_fid}/messages", query={"limit": "10"},
            headers={"X-Agent-Id": _fid, "X-Agent-Secret": _fsec})
_ids = [m["payload"]["order_id"] for m in (b or {}).get("messages", [])]
check(_ids == ["o-0", "o-1", "o-2"],
      "10c.1 队列先入先出（先触发的订单先被拉走，不是最新优先）",
      str(_ids))

s, b = call("GET", "/api/v1/messages", query={"limit": "abc"})
check(s == 422 and "整数" in (b or {}).get("error", ""),
      "10c.2 limit 写错 → 422（说清是参数错；不是 500「服务端故障」）",
      f"{s} {(b or {}).get('error', '')[:60]}")

s, b = call("GET", "/api/v1/audit", query={"limit": "-1"})
check(s == 422,
      "10c.3 负数 limit → 422（sqlite 的 LIMIT -1 是「不限」，等于绕过上限）",
      f"{s} {(b or {}).get('error', '')[:60]}")

s, b = call("GET", "/api/v1/agents", query={"limit": "999999"})
check(s == 422,
      "10c.4 超上限 limit → 422（一次拉全库会把内存打满）",
      f"{s} {(b or {}).get('error', '')[:60]}")

# ---------- 组 11：审计留痕 ----------
s, b = call("GET", "/api/v1/audit", query={"limit": "300"})
acts = [x["action"] for x in b["audit"]]
check("auth.deny.level" in acts, "11.1 被拒的调用也进审计（auth.deny.level）",
      str([a for a in acts if a.startswith("auth.deny")][:4]))
check("agent.rotate_secret" in acts and "agent.revoke_secret" in acts,
      "11.2 轮换/吊销进审计（密钥生命周期可追）", "")
# 注意：`anonymous` 也在里面——**被拒的匿名调用也是事实**，该记。
# 判据是「已认证操作不再记成 anonymous/external」，而不是「所有行都是 operator」。
acts_rows = b["audit"]
ok_rows = [x for x in acts_rows if not x["action"].startswith("auth.deny")]
actors = {x["actor"] for x in acts_rows}
check("operator" in actors and any(a.startswith("agent:") for a in actors),
      "11.3 审计里的 actor 是**已认证身份**（不再一律 external）", str(sorted(actors)))
check(all(x["actor"] != "external" for x in ok_rows),
      "11.3b 成功操作里不再出现自报的 `external`（actor 由认证决定）",
      str(sorted({x["actor"] for x in ok_rows})))
s, b = call("POST", "/api/v1/agents",
            {"name": "spoof", "project": "dongjiagoushi",
             "endpoint": "http://h/sp", "actor": "root"})
check(all(x["actor"] != "root" for x in call("GET", "/api/v1/audit",
                                            query={"limit": "50"})[1]["audit"]),
      "11.4 body 里的 actor 不生效（不能让调用方自称身份）", "")

# ---------- 组 12：回调地址闸门（SSRF 前置） ----------
# 只要哪天加投递 worker，`endpoint` 就是「服务端主动连接的目标」。
# 登记时不拦，就等于把内网当跳板。判据是**分类码**，不是散文——
# 对接方要知道该改协议、还是换主机、还是换地址。
BAD_EPS = [
    ("ftp://h/x", "scheme", "12.1a 非 http(s) 协议拒（ftp）"),
    # file:// 单独列一条：它是最容易被「顺手加进白名单」的一个
    # （本机调试时很想用），所以白名单本身也要被断言钉住。
    ("file:///etc/passwd", "scheme", "12.1b 非 http(s) 协议拒（file）"),
    ("http://localhost:9000/x", "loopback_host", "12.2 localhost 拒"),
    ("http://127.0.0.1:8091/", "private_ip", "12.3 回环 IP 拒（别把自己登记成回调）"),
    ("http://169.254.169.254/latest/meta-data/", "private_ip",
     "12.4 云元数据地址拒（SSRF 的经典目标）"),
    ("http://[::1]/x", "private_ip", "12.5 IPv6 回环拒"),
    ("http://10.1.2.3:6379/", "private_ip", "12.6 私有段拒"),
]
for ep, reason, tag in BAD_EPS:
    s, b = call("POST", "/api/v1/agents",
                {"name": "bad-ep-" + reason, "project": "dongjiagoushi",
                 "endpoint": ep})
    check(s == 422 and (b or {}).get("reason") == reason,
          tag + f" → 422/{reason}", f"{s} {(b or {}).get('reason')}")

s, b = call("GET", "/api/v1/agents", query={"limit": "500"})
check(all(a["endpoint"] != "http://169.254.169.254/latest/meta-data/"
          for a in b["agents"]),
      "12.7 被拒的地址没有落进注册表", "")
s, b = call("GET", "/api/v1/audit", query={"limit": "300"})
acts = [x["action"] for x in b["audit"]]
check("agent.endpoint.reject" in acts,
      "12.8 拒收地址进审计（不然「谁试过登记元数据地址」查不到）",
      str([a for a in acts if "endpoint" in a][:3]))

# 12.9 重名 + 坏地址 → **不许**走幂等静静 200。
# 这是刻意构造的分歧点：幂等分支返回 200 看起来很「友好」，
# 但那样坏地址就永远不会被报出来。
s, b = call("POST", "/api/v1/agents",
            {"name": "self-a", "project": "dongjiagoushi",
             "endpoint": "http://169.254.169.254/"})
check(s == 422 and not (b or {}).get("idempotent"),
      "12.9 重名 + 坏地址不走幂等 200（坏地址必须被报出来）", f"{s}")

# 12.10/12.11 预演与真写**同结论**：预演说 allow 的，真写不该 422。
# 反过来更致命——预演说 allow、真写被拒，等于预演在骗人。
dry_req = [{"name": "dry-ok-1", "project": "dongjiagoushi",
            "endpoint": "https://ok.example/h1"},
           {"name": "dry-bad-1", "project": "dongjiagoushi",
            "endpoint": "ftp://nope/h"}]
s, b = call("POST", "/api/v1/rules/dry-run", {"agents": dry_req})
check(s == 200 and (b or {}).get("summary", {}).get("allow") == 1,
      "12.10 预演计入地址闸门（坏地址不算 allow）", str((b or {}).get("summary")))
# 12.10b 预演报告要带**规则清单**：只说「会怎样」不说「按哪几条算的」，
# 同一个请求换个规则集结论就变，报告也就复现不了。
s, b = call("POST", "/api/v1/rules/dry-run", {"agents": dry_req})
_rules_in_plan = (b or {}).get("plan", {}).get("rules")
check(isinstance(_rules_in_plan, list) and len(_rules_in_plan) > 0,
      "12.10b 预演带 `plan.rules`（复现得出用的是哪几条规则）",
      str(_rules_in_plan)[:80])

# 12.12 元数据主机名的**别名**也要拒。字面量判据下，名单就是唯一的墙；
# 漏一个别名等于放行一个别名 —— `documentation(.help)` 是最不像元数据的那个。
META_EPS = ["http://metadata./x", "http://www.metadata/x",
            "http://documentation/x", "http://documentation.help/x",
            "http://instance-data./x", "http://a.metadata.goog/x"]
_bad_meta = []
for ep in META_EPS:
    s, b = call("POST", "/api/v1/agents",
                {"name": "meta-" + str(len(_bad_meta)), "project": "dongjiagoushi",
                 "endpoint": ep})
    if not (s == 422 and (b or {}).get("reason") == "metadata_host"):
        _bad_meta.append(f"{ep}→{s}/{(b or {}).get('reason')}")
check(not _bad_meta, "12.12 元数据主机名的别名/尾点写法也拒（metadata_host）",
      str(_bad_meta))

s, b = call("POST", "/api/v1/agents/batch",
            {"batch": "dry-gate", "agents": dry_req})
check(s == 200 and len((b or {}).get("created") or []) == 1
      and len((b or {}).get("rejected") or []) == 1,
      "12.11 批量真写与预演同结论（1 建 1 拒，不是 2 建）",
      f"created={len((b or {}).get('created') or [])} "
      f"rejected={len((b or {}).get('rejected') or [])}")

# 12.13 「同一台回环机」的简写写法也要拒。`ipaddress` 拒掉的四个写法
# socket 全认成 127.0.0.1 —— 闸门的解析口径必须和 connect() 一致，
# 否则墙立着、门在旁边（实测过：这四条全 PASS 到 12.13 才补上）。
LOOPBACK_EPS = ["http://2130706433/x", "http://0x7f000001/x",
                "http://127.1/x", "http://0177.0.0.1/x", "http://0/x"]
_bad_loop = []
for ep in LOOPBACK_EPS:
    s, b = call("POST", "/api/v1/agents",
                {"name": "loop-" + str(len(_bad_loop)), "project": "dongjiagoushi",
                 "endpoint": ep})
    if not (s == 422 and (b or {}).get("reason") == "private_ip"):
        _bad_loop.append(f"{ep}→{s}/{(b or {}).get('reason')}")
check(not _bad_loop, "12.13 回环地址的简写/十六进制/整数写法也拒（private_ip）",
      str(_bad_loop))

# 12.14 CGNAT 段也拒：`is_private` 对它返回 False，但那一样是别人的内网
s, b = call("POST", "/api/v1/agents",
            {"name": "cgnat", "project": "dongjiagoushi",
             "endpoint": "http://100.64.0.1/x"})
check(s == 422 and (b or {}).get("reason") == "private_ip",
      "12.14 运营商内网段（100.64/10）同样拒", f"{s}/{(b or {}).get('reason')}")

# 12.15 幂等命中不能冒充「本批新建」。
# 重放整批是文档明说的安全动作，但把既有身份塞进 `created` 会让
# `created: 1` 无处对账（既不在本批次里、也没有新凭据）。
_idem_req = [{"name": "idem-b", "project": "acme", "endpoint": "https://idem.example.com/cb"}]
s, b1 = call("POST", "/api/v1/agents/batch", {"batch": "idem-1", "agents": _idem_req})
s, b2 = call("POST", "/api/v1/agents/batch", {"batch": "idem-2", "agents": _idem_req})
_created2 = (b2 or {}).get("created") or []
_rej2 = (b2 or {}).get("rejected") or []
check(s == 200 and len(_created2) == 0 and len(_rej2) == 1
      and _rej2[0].get("rule") == "idempotent",
      "12.15 重放整批：幂等命中进 rejected（rule=idempotent），不算本批新建",
      f"created={len(_created2)} rejected={_rej2}")
check((b2 or {}).get("summary", {}).get("created") == 0,
      "12.15b 重放的 summary.created 归零（不把既有身份算成新建）",
      f"{(b2 or {}).get('summary')}")
# 12.16 凭据哈希不许从**任何**响应里漏出去。
#      `_redact_agent()` 是白名单式脱敏，但它只挂在 `get_agent` / `list_agents` 上。
#      幂等分支（`register` 命中同名）直接把 `find_agent_by_name()` 读出的**库行**
#      塞进了响应 —— 那行里是 `salt$sha256(...)`：重复注册一次就白拿一份
#      离线爆破对象，和列表接口漏哈希是同一个洞。
#      判据：拿一个已存在的名字再注册一次，响应体里不许出现任何 `$哈希` 形态的值。
def _has_hash(v):
    if not isinstance(v, str):
        return False
    return len(v.split("$")) == 2 and len(v.split("$")[1]) >= 32

s, b = call("POST", "/api/v1/agents",
            {"name": "dup-probe", "project": "acme-bot",
             "endpoint": "https://dup.example.com/cb"})
s2, b2 = call("POST", "/api/v1/agents",
              {"name": "dup-probe", "project": "acme-bot",
               "endpoint": "https://dup.example.com/cb"})
_leak = [k for k, v in ((b2 or {}).get("agent") or {}).items() if _has_hash(v)]
check(s2 == 200 and (b2 or {}).get("idempotent") is True and not _leak,
      "12.16 幂等注册不泄凭据哈希（重复注册不该白拿一份爆破对象）",
      f"idempotent={(b2 or {}).get('idempotent')} 泄漏字段={_leak}")
# 12.16b 脱敏后的 `has_secret` 必须判**这一列是不是一把可用的钥匙**，
#        不是「这一列是不是非空」。老库里的明文行（早期版本直接存明文）非空、
#        但拿它做 `X-Agent-Secret` 认证一定失败（`verify_secret` 只认 `salt$sha256`）——
#        报成「还在」等于把「这把钥匙能不能用」答反了，而 12.16 只看有没有
#        `$哈希` 形态的值，答反了照样绿。
#        做法：把库里那行的凭据改回明文，看脱敏字段会不会跟着变。
_dup_id = ((b2 or {}).get("agent") or {}).get("agent_id") \
    or ((b or {}).get("agent") or {}).get("agent_id")
import sqlite3  # 下面要直接改库：脱敏字段的判据得跟着库变
_con = sqlite3.connect(os.environ["GATEWAY_DB"])
_row = _con.execute("SELECT agent_id,secret FROM agents WHERE name='dup-probe'").fetchone()
_con.execute("UPDATE agents SET secret=? WHERE agent_id=?",
             ("ak_plain_1234567890", _row[0]))
_con.commit(); _con.close()
s, b = call("GET", f"/api/v1/agents/{_dup_id}")
_cred = ((b or {}).get("agent") or {}).get("credential") or {}
check(s == 200 and _cred.get("has_secret") is False,
      "12.16b 明文行报 has_secret=false（要问「是不是可用哈希」，不是「非空」）",
      f"status={s} has_secret={_cred.get('has_secret')!r} body={str(b)[:160]}")
_con = sqlite3.connect(os.environ["GATEWAY_DB"])
_con.execute("UPDATE agents SET secret=? WHERE agent_id=?", (_row[1], _row[0]))
_con.commit(); _con.close()
s, b = call("GET", f"/api/v1/agents/{_dup_id}")
check(s == 200 and (((b or {}).get("agent") or {}).get("credential") or {}).get("has_secret") is True,
      "12.16c 改回哈希后 has_secret 回 true（这条判据跟着库变，不是恒假）",
      str(((b or {}).get("agent") or {}).get("credential")))

# 12.17 批量报告里 **created 不留明文**，凭据单独一栏。
#      批量报告会进日志、看板、issue；`created` 是报告不是交付。
#      反过来 `credentials` 必须有——否则这条修复把「只此一次」的交付也弄丢了。
s, b = call("POST", "/api/v1/agents/batch",
            {"batch": "cred-split",
             "agents": [{"name": "cred-split-a", "project": "acme-bot",
                         "endpoint": "https://cs.example.com/cb"}]})
_cr = ((b or {}).get("created") or [{}])[0]
_plain = [k for k in ("secret", "signing_key", "_signing_key_salt") if k in _cr]
_creds = (b or {}).get("credentials") or []
check(not _plain and len(_creds) == 1 and _creds[0].get("secret")
      and _creds[0].get("signing_key"),
      "12.17 批量 created 不含明文，凭据单独走 credentials（交付没丢）",
      f"created 明文={_plain} credentials={len(_creds)}")

# 顺手把它们清出注册表，免得后面几组的分母被这两条改掉
for _a in (_created2 or []):
    call("POST", f"/api/v1/agents/{_a['agent_id']}/retire", {"reason": "test cleanup"})

# ---------- 组 13：审计链可验证 ----------
s, b = call("GET", "/api/v1/audit/verify")
ch = (b or {}).get("audit_chain", {})
check(s == 200 and ch.get("ok") is True, "13.1 审计链自洽（head 可对账）",
      str(ch.get("reason")))
check(ch.get("checked", 0) > 0, "13.2 链上确实有行（不是空链报绿）",
      str(ch.get("checked")))

# 13.3 改一行 → 必须断在那一行。**直接改库**，走接口是改不动的（没有更新入口）。
import sqlite3
_con = sqlite3.connect(os.environ["GATEWAY_DB"])
_target = _con.execute("SELECT seq FROM audit ORDER BY seq LIMIT 1").fetchone()[0]
_con.execute("UPDATE audit SET subject='forged' WHERE seq=?", (_target,))
_con.commit(); _con.close()
s, b = call("GET", "/api/v1/audit/verify")
ch = (b or {}).get("audit_chain", {})
check(ch.get("ok") is False and ch.get("broken_at") == _target
      and ch.get("reason") == "hash_mismatch",
      "13.3 改过的行被指出来（hash_mismatch + broken_at）",
      f"{ch.get('ok')} {ch.get('broken_at')} {ch.get('reason')}")
# 安全态势里也要自报同一结论 —— 不许「一个接口说破了、另一个说没事」
s, b = call("GET", "/api/v1/security")
check((b or {}).get("security", {}).get("audit_chain", {}).get("ok") is False,
      "13.4 安全态势与自检接口同结论（不分裂）", "")

# 13.5/13.6 升级上来的库（老库补列 → 一段历史行没链上）。
# 这是**最该被覆盖**的场景：没有它，这条链只在「全新装的库」上有效，
# 而全新装的库本来也丢不了东西。构造一份独立库，不污染主库。
import subprocess as _sp
_up = os.environ["GATEWAY_DB"] + ".upgrade.sqlite3"
for _f in (_up, _up + "-wal", _up + "-shm"):
    if os.path.exists(_f):
        os.remove(_f)
_drv = r"""
import json, os, sqlite3, sys
sys.path.insert(0, os.getcwd())
os.environ["GATEWAY_DB"] = sys.argv[1]
from admin.gateway.store import Store
st = Store(sys.argv[1])
for i in range(3):
    st.audit("op", "legacy", "h%d" % i, {"i": i})
c = sqlite3.connect(sys.argv[1])
c.execute("UPDATE audit SET hash='', prev_hash=''")
c.commit(); c.close()
# 升级之后新写两行（这两行**必须**被链住）
st.audit("op", "legacy", "new-1", {})
st.audit("op", "legacy", "new-2", {})
out = {"before": st.audit_verify()}
c = sqlite3.connect(sys.argv[1])
c.execute("UPDATE audit SET subject='forged' WHERE seq=(SELECT MAX(seq) FROM audit)")
c.commit(); c.close()
out["tampered"] = st.audit_verify()
for f in (sys.argv[1] + "-wal", sys.argv[1] + "-shm"):
    if os.path.exists(f):
        os.remove(f)
st.close()
print(json.dumps(out))
"""
_r = _sp.run([sys.executable, "-c", _drv, _up], capture_output=True, text=True,
             cwd=os.getcwd())
try:
    _d = json.loads(_r.stdout.strip().splitlines()[-1])
except Exception:
    _d = {}
_before, _tam = _d.get("before", {}), _d.get("tampered", {})
check(_before.get("reason") == "unchained",
      "13.5 升级库如实报 `unchained`（历史段没链住，不假绿）",
      f"{_before.get('reason')} {_before.get('detail', '')[:50]}")
check(_tam.get("ok") is False and _tam.get("reason") == "hash_mismatch"
      and _tam.get("broken_at") == 5,
      "13.6 升级库上**新写的行**被改也能指出来（断点不再永远停在历史段）",
      f"{_tam.get('reason')} broken_at={_tam.get('broken_at')}")

# ---------- 组 13b：max_agents 的计数口径（和幂等键对齐） ----------
# 原先两处口径不一致：幂等按全局 `name` 判，`max_agents` 按 `project` 数人头。
# 后果不是「算错一点」，是「重跑同一批注册时，先被上限挡成 degraded、
# 再被幂等分支报成 idempotent」—— 两句话在报告里同时出现，而实际什么都没发生。
from admin.gateway import rules as _R
_rules_cap = [{"id": "cap", "desc": "", "when": {},
               "then": {"admit": True, "state": "active"},
               "limits": {"max_agents": 2}}]
_existing = [{"project": "p", "name": "x"}, {"project": "q", "name": "y"}]

_v = _R.evaluate({"name": "z", "project": "p", "endpoint": "http://h"}, _rules_cap,
                 existing=_existing)
check(_v.get("degraded") is True,
      "13b.1 真有新身份、且已满额 → 降级为 pending（这条判据平时是响的）",
      str(_v.get("degraded")))

_v = _R.evaluate({"name": "x", "project": "p", "endpoint": "http://h"}, _rules_cap,
                 existing=_existing)
check(not _v.get("degraded"),
      "13b.2 幂等重放不占新名额（它不会让注册表变大）", str(_v.get("degraded")))

_v = _R.evaluate({"name": "x", "project": "brand-new", "endpoint": "http://h"},
                 _rules_cap, existing=_existing)
check(_v.get("degraded") is True,
      "13b.3 同名但换了 project = **另一个身份**，照占名额（不按 name 去重）",
      str(_v.get("degraded")))

# ---------- 组 13c：CLI 默认不打印明文（终端会进 shell 历史 / CI 日志） ----------
# 这两个形状判据在组 13c 和组 16 都要用，所以在这里先定义 ——
# 定义在使用之后时，整段会抛 NameError，而**每一发变异都跟着崩**，
# 变异报告的「转红」就全变成了「崩在这里」，没有一条在真验东西。
import re as _re
_AK = _re.compile(r"\bak_[0-9a-f]{32}\b")
_GK = _re.compile(r"\bgk_[0-9a-f]{32}\b")
# 起子进程跑真 CLI：这条路径**只有**在子进程里才走得对（`_out()` 会读 env，
# 同进程里改 env 会让前面几组的行为一起变）。
import subprocess as _sp2
_cli_db = os.environ["GATEWAY_DB"] + ".cli.sqlite3"
_env = {k: v for k, v in os.environ.items() if not k.startswith("GATEWAY_")}
_env["GATEWAY_DB"] = _cli_db
_env["PYTHONPATH"] = os.getcwd()

def _cli(*args):
    r = _sp2.run([sys.executable, "-m", "admin.gateway", *args],
                 capture_output=True, text=True, env=_env, timeout=120)
    return r.returncode, r.stdout

def _one(s):
    """把子进程输出压成**一行**再当 detail 用。

    驱动脚本的协议是「`PASS<TAB>断言<TAB>detail` 一行一条」，而 CLI 的输出是
    格式化过的 JSON —— 直接塞进 detail 会把一条断言拆成几十行，
    父 shell 的 `while read` 每行都当成一条结果，于是报出一堆空的 ❌。
    （踩过：156 通过 / 23 失败，23 条全是空断言。）
    """
    return " ".join(str(s or "").split())[:160]

_rc, _out = _cli("--register", '{"name":"cli-a","project":"dongjiagoushi","endpoint":"http://h/cli"}')
check(_rc == 0 and _AK.search(_out) is None,
      "13c.1 CLI 注册默认不打印明文密钥", _one(_out))
check("secrets_withheld" in _out,
      "13c.2 「没给你」要显式说出来（不说清楚，人会去翻文档找一个不存在的字段）",
      _one(_out))
check(_GK.search(_out) is None, "13c.3 签名密钥同样不打印", "")

_rc, _out2 = _cli("--register", '{"name":"cli-b","project":"dongjiagoushi","endpoint":"http://h/cli2"}',
                  "--reveal-secrets")
check(_rc == 0 and _AK.search(_out2) and _GK.search(_out2),
      "13c.4 --reveal-secrets 时**确实**给明文（交付路径不能断）", _one(_out2))

_rc, _aud = _cli("--audit", "--audit-limit", "50")
check("cli.secret.reveal" in _aud,
      "13c.5 明文被打印这件事进审计（事后要能查钥匙从哪漏的）", _one(_aud))

# 13c.6 审计里**没有**明文（append-only，删不掉 —— 这条最要紧）
check(_AK.search(_aud) is None and _GK.search(_aud) is None,
      "13c.6 审计流水里没有明文（append-only 的东西不许带钥匙）", "")

# 13c.7 老的上游兼容：`--overview` 这类「永远不该带明文」的子命令也照旧
_rc, _ov = _cli("--overview")
check(_rc == 0 and _AK.search(_ov) is None, "13c.7 总览输出不含明文", _one(_ov))

# 16.17 严格脱敏模式：出口兜底扫描**真的挂在中间件上**（不是一句自我声明）。
#      验的不是「判据对不对」（16.10a/b 验过了），是「它有没有被接上」——
#      函数对 ≠ 接线对，本仓在这件事上栽过。
#      做法：往**真正的那张路由表**上临时挂一条「会泄漏」的假接口。
#      拿新 `Router()` 测是错的 —— 中间件注册在 `build_router()` 里，
#      新实例上一条都没有，于是「拦不住」看起来像 bug、其实是测错了对象
#      （第一版就是这么写的，报了个假的 200）。
_old_strict = os.environ.get("GATEWAY_STRICT_SCRUB")
def _planted(req):
    """一条会泄漏的假处理函数：返回体里带明文密钥形状。"""
    return {"ok": True, "leak": "ak_" + "9" * 32}
router.get("/leak", _planted, auth=False, level="anonymous")
os.environ["GATEWAY_STRICT_SCRUB"] = "1"
s, b = call("GET", "/leak", headers=None, op=False)
check(s == 500 and "脱敏" in json.dumps(b, ensure_ascii=False),
      "16.17a 严格模式下出口扫描拦住了泄漏（中间件真的接上了）",
      f"{s} {str(b)[:80]}")
os.environ.pop("GATEWAY_STRICT_SCRUB", None)
s, b = call("GET", "/leak", headers=None, op=False)
check(s == 200 and b.get("leak"),
      "16.17b 默认模式下不拦（不替所有部署付这份扫描开销）", f"{s}")
if _old_strict is not None:
    os.environ["GATEWAY_STRICT_SCRUB"] = _old_strict
# 拆掉这条假接口，别让它留在路由表里影响后面的断言
router._routes[:] = [r for r in router._routes if r.path != "/leak"]

# ---------- 组 14：运维清理 ----------
s, b = call("POST", "/api/v1/maintenance")
check(s == 200 and "pruned_nonces" in (b or {}),
      "14.1 过期 nonce 可清理（表随流量长，不清理迟早撑爆）",
      f"{s} {(b or {}).get('error')}")
# `headers={}` 在 call() 里是「就是它说了算」，但 `op` 默认 True 时仍会叠钥匙 ——
# 要验匿名必须显式 `op=False`（踩过：这条先假绿过一次）。
s, b = call("POST", "/api/v1/maintenance", headers={}, op=False)
check(s == 401, "14.2 清理要 operator 钥匙（匿名不能清库）", f"{s}")

# ---------- 组 16：密钥分级与出口脱敏（Issue #37） ----------
# 这一组问的是一句话：**明文钥匙除了「签发的那一次响应」，还出现在哪儿？**
# 逐条路径去问，因为「各路径各摘一次」正是漏过的那个形状（幂等注册分支）。
from admin.gateway import redact as _redact

def _plain_secrets(obj):
    """把响应体里所有明文密钥形状挖出来（递归扫）。"""
    found = []
    def walk(n):
        if isinstance(n, dict):
            for v in n.values(): walk(v)
        elif isinstance(n, (list, tuple)):
            for v in n: walk(v)
        elif isinstance(n, str):
            found.extend(_AK.findall(n)); found.extend(_GK.findall(n))
    walk(obj)
    return found

# 一只新 agent，走完注册/详情/列表/幂等/轮换/批量 六条路径
s, b = call("POST", "/api/v1/agents", {"name": "grade-x", "project": "dongjiagoushi",
                                        "endpoint": "http://h/g", "subscriptions": [{"event_type": "e1"}]})
_gx = b["agent"]["agent_id"]
_sec = b["credential"]["secret"]; _gk = b["credential"]["signing_key"]
check(bool(_sec) and bool(_gk), "16.1 注册响应给一次明文（交付不能丢）", f"{s}")

# 16.2 注册响应里的 `agent` 那一栏**不许**带明文：它是「注册结果」（进日志/看板/issue）。
check(_plain_secrets(b["agent"]) == [],
      "16.2 注册响应的 agent 栏不带明文（凭据只在 credential 那栏一次）",
      str(_plain_secrets(b["agent"]))[:60])

s, b = call("GET", f"/api/v1/agents/{_gx}")
check(_plain_secrets(b) == [], "16.3 详情接口不带明文", str(_plain_secrets(b))[:60])
check((b.get("agent") or {}).get("credential", {}).get("has_secret") is True,
      "16.4 但要说清「有没有钥匙」（不给钥匙不等于不给信息）", "")

s, b = call("GET", "/api/v1/agents", query={"limit": "100000"})
check(_plain_secrets(b) == [], "16.5 列表接口不带明文", str(_plain_secrets(b))[:60])

# 16.6 幂等重注册：这条路径漏过一次（直接塞库行出去）
s, b = call("POST", "/api/v1/agents", {"name": "grade-x", "project": "dongjiagoushi",
                                        "endpoint": "http://h/g"})
check(s == 200 and _plain_secrets(b) == [] and b.get("credential") is None,
      "16.6 幂等重注册不带明文、也不重发凭据", f"{s} {_plain_secrets(b)[:2]}")

# 16.7 轮换：明文只在这一次；旧的一把立刻失效（不能因为「加了脱敏」把交付弄丢）
s, b = call("POST", f"/api/v1/agents/{_gx}/rotate")
_new_sec = (b.get("credential") or {}).get("secret")
check(s == 200 and _AK.match(_new_sec or "") and _new_sec != _sec,
      "16.7 轮换仍交付新明文（脱敏不许把交付一起抹掉）", f"{s}")

# 16.8 批量：`created` 是报告（进日志），`credentials` 才是交付
s, b = call("POST", "/api/v1/agents/batch", {"agents": [
    {"name": "grade-b1", "project": "dongjiagoushi", "endpoint": "http://h/b1"},
    {"name": "grade-b2", "project": "dongjiagoushi", "endpoint": "http://h/b2"}]})
check(_plain_secrets(b.get("created") or []) == []
      and len(b.get("credentials") or []) >= 2,
      "16.8 批量报告不带明文、交付栏仍有（两份数据分开）",
      f"{len(_plain_secrets(b.get('created') or []))} / {len(b.get('credentials') or [])}")

# 16.9 审计流水：**永远**不该有明文（append-only，删不掉）
s, b = call("GET", "/api/v1/audit", query={"limit": "100000"})
check(_plain_secrets(b) == [], "16.9 审计流水里没有明文", str(_plain_secrets(b))[:60])

# 16.10 出口兜底扫描器本体：它必须抓得住，也必须不冤枉人。
check(_redact.tripwire({"a": "ak_" + "0" * 32}) == ["a"],
      "16.10a 兜底扫描抓得住明文形状", "")
check(_redact.tripwire({"a": "ak_short", "b": "salt$abcdef"}) == [],
      "16.10b 兜底扫描不冤枉短串（判据不是「像密钥就算」）", "")

# 16.11 分级：**同一个字段名，值是密钥就该抹**。
#       「按名字白名单」和「按值判」的差别全在这一条上 —— 只按名字的话，
#       任何没登记的新字段都会默认放行（或默认全抹，两种都错）。
check(_redact.scrub({"x": "ak_" + "1" * 32})["x"] == _redact.MASK,
      "16.11a 未登记字段但值是明文 → 抹掉", "")
check(_redact.scrub({"note": "已轮换"})["note"] == "已轮换",
      "16.11b 未登记字段但值是人话 → 放行（否则输出没法排障）", "")

# 16.12 盐不许出去：`salt` 是复算 HMAC 的一半材料，比指纹敏感得多
s, b = call("GET", f"/api/v1/agents/{_gx}")
# 16.12 盐不出接口。两处各挡一次（`_redact_agent` 摘 + `scrub` 按名字判），
#       所以要**分别**验，否则只拆一处仍绿 —— 那正是这一发变异报出来的假绿：
#       第一版断言只看输出里没有这个键，而 `scrub()` 当时正好把它当「密钥形状」
#       抹掉了，于是「`_redact_agent` 有没有摘」这件事根本没被验到。
#       「双保险」和「假绿灯」在输出上长得一样，区别只能靠分别验一层。
from admin.gateway.handlers import _redact_agent as _ra
_raw = {"agent_id": "a", "secret_fp": "ak_1234",
        "_signing_key_salt": "cafebabe12345678", "has_secret": True}
check("_signing_key_salt" not in _ra(_raw),
      "16.12a `_redact_agent` 那一层摘掉盐（形状层的责任）", str(list(_ra(_raw))))
check(_redact.scrub({"_signing_key_salt": "cafebabe12345678"})["_signing_key_salt"]
      == _redact.MASK,
      "16.12b `scrub` 那一层也抹盐（名字层的责任，且认得这个名字）", "")
check("_signing_key_salt" not in json.dumps(b),
      "16.12c 接口输出里确实没有盐（两层叠加的结果）", "")

# 16.13 500 不许回显内部细节（异常消息里可能有路径、入参、甚至密钥）
s, b = call("POST", "/api/v1/agents",
            {"name": "boom", "project": "dongjiagoushi", "endpoint": "http://h/boom",
             "meta": {"f": object()}})
check(s == 500 and "error_id" in (b or {}) and "object" not in json.dumps(b),
      "16.13 500 只回 error_id，不回异常原文", f"{s} {str(b)[:80]}")
check(bool((b or {}).get("error_id")), "16.14 error_id 可用于查审计", "")
def _err_audited(eid):
    return any(a.get("detail", {}).get("error_id") == eid
               for a in gw.store.audit_tail(200, action="gateway.internal_error"))
check(_err_audited((b or {}).get("error_id")), "16.15 原文进了审计（排障有路）", "")

# 16.16 pull/ack 的业务层自限：路由层只挡「路径里的 agent_id」，
#       挡不住「这条 **msg_id** 归不归你」—— 那件事路由层看不见（它不读消息表）。
#       所以这里验的是**业务层**那一层：直接调 handler，绕过路由。
#       绕过是有意的：路由那层已经挡住了，不绕就永远测不到第二层。
def _biz():
    from admin.gateway.handlers import GatewayError
    out = {}
    # 一只 agent 试图确认别人的消息：必须 403（而不是「消息不存在」的 404，
    # 也不是静默成功 —— 前者会让人以为消息没了，后者根本不报）
    s2, b2 = call("POST", "/api/v1/agents", {"name": "grade-own", "project": "dongjiagoushi",
                                             "endpoint": "http://h/own",
                                             "subscriptions": [{"event_type": "e2"}]})
    own = b2["agent"]["agent_id"]
    call("POST", "/api/v1/agents", {"name": "grade-pub", "project": "dongjiagoushi",
                                    "endpoint": "http://h/pub",
                                    "subscriptions": [{"event_type": "e2"}]})
    _s, _b = call("POST", "/api/v1/events", {"event_type": "e2", "payload": {}})
    for m in _b.get("messages") or []:
        if m["agent_id"] == own:
            try:
                gw.ack(own, m["msg_id"], secret=None, principal=None,
                       actor="agent")
                out["no_principal"] = "ok"
            except GatewayError as e:
                out["no_principal"] = e.code
            break
    return own, out

_own, _o = _biz()
check(_o.get("no_principal") == "ok",
      "16.16a 无 principal（CLI 直调）时业务层不拦（不自造身份）",
      str(_o.get("no_principal")))

# 16.16b 有 principal 且是**别人** → 业务层必须 403
from admin.gateway import auth as _A
def _foreign_ack():
    s2, b2 = call("POST", "/api/v1/agents", {"name": "grade-thief", "project": "dongjiagoushi",
                                             "endpoint": "http://h/thief",
                                             "subscriptions": [{"event_type": "e3"}]})
    _s, _b = call("POST", "/api/v1/events", {"event_type": "e3", "payload": {}})
    mine = [m for m in _b.get("messages") or [] if m["agent_id"] == b2["agent"]["agent_id"]]
    if not mine:
        return "no-msg"
    p = _A.Principal("agent", _A.LEVELS["agent"], "agent:other", agent_id="agt_other",
                     via="agent_secret")
    try:
        gw.ack(b2["agent"]["agent_id"], mine[0]["msg_id"], secret=None, principal=p)
        return "allowed"
    except Exception as e:  # noqa: BLE001
        return getattr(e, "code", 500)
check(_foreign_ack() == 403,
      "16.16b 别人来确认 → 业务层 403（路由层看不见的那一问）", str(_foreign_ack()))

for cond, tag, detail in FW:
    print(("PASS" if cond else "FAIL") + "\t" + tag + ("\t" + detail if detail else ""))
PY

if ! test -s "$OUT"; then
  bad "驱动脚本无输出（语法/导入错误）"; cat "$OUT"
else
  while IFS=$'\t' read -r verdict tag detail; do
    # 空行 / 只有空白：跳过。判据必须是「verdict 里有没有字」，
    # 不能是 `[ -z "$verdict" ]` —— 那一行如果是**空格**（比如断言 detail 里的
    # 换行被 shell 处理过），`-z` 判不出来，于是每个空行都变成一条 ❌。
    case "$verdict" in
      ""|" "*|$'\t'*) [[ "$verdict" =~ ^[[:space:]]*$ ]] && continue ;;
    esac
    [ -z "${verdict//[[:space:]]/}" ] && continue
    if [ "$verdict" = "PASS" ]; then ok "$tag"; else bad "$tag${detail:+（$detail）}"; fi
  done < "$OUT"
fi

echo "== 第 15 组：变异验证（组 12–14 的断言有鉴别力吗） =="
MUT_OUT="$(bash tests/.gateway_mutations.sh 2>&1)"
echo "$MUT_OUT"
if echo "$MUT_OUT" | grep -q "❌"; then
  bad "15 变异验证有未转红的项（见上）"
else
  ok "15 变异验证：地址闸门/协议白名单/预演一致/审计链 全部拆掉即转红"
fi

echo
echo "==== 结果：✅ $pass / ❌ $fail ===="
[ "$fail" -eq 0 ] || { echo "❌ 信号灯 RED"; exit 1; }
echo "✅ 信号灯 GREEN"
exit 0
