#!/usr/bin/env bash
# ============================================================
# Agent 网关信号灯（agent gateway）
# ------------------------------------------------------------
# 口径：不采信自述。每条断言都是「跑一次 → 看输出」。
# 六组：
#   1 静态结构      包/入口/无第三方依赖/无上游耦合/手册存在
#   2 规则准入      放行/待验/拒绝/默认拒绝（fail-closed）
#   3 生命周期      合法跃迁放行、非法跃迁硬拒
#   4 触发与消息    扇出只给 active、未订阅收不到、ack 闭环
#   5 路由与中间件  404/405/401、版本前缀、错误形状统一
#   6 批量接入      预演不写库、批量落库、幂等重跑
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
         admin/gateway/api.py admin/gateway/http.py; do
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

echo "== 第 2–6 组：业务断言（router 直调） =="

"$PY" - > "$OUT" 2>&1 <<'PY'
import json, os, sys
sys.path.insert(0, os.getcwd())
from admin.gateway.api import build_router
from admin.gateway import http as gwhttp

router, gw = build_router()
FW = []

def call(method, path, body=None, headers=None, query=None):
    r = gwhttp.route_request(router, method, path, query=query or {},
                             body=body, headers=headers or {})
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

# pending 的 agent 收不到触发（这是「不假投」的关键断言）
s, b = call("GET", f"/api/v1/agents/{pend_id}/messages",
            None, {"X-Agent-Id": pend_id, "X-Agent-Secret": "x"})
check(s == 401, "4.6 pending agent 用错凭据拉消息被拒（401，未泄内容）", f"{s}")

# ---------- 组 5：路由与中间件 ----------
s, b = call("GET", "/api/v1/nope")
check(s == 404, "5.1 未知路径 → 404", f"{s}")
s, b = call("GET", "/api/v1/events")
check(s == 405, "5.2 路径存在但方法不对 → 405（不是 404）", f"{s}")
s, b = call("POST", f"/api/v1/agents/{a1}/suspend", {"reason": "x"})
check(s == 401, "5.3 写操作无凭据 → 401", f"{s}")
s, b = call("POST", f"/api/v1/agents/{a1}/suspend", {"reason": "x"},
            {"X-Agent-Id": a1, "X-Agent-Secret": "wrong"})
check(s == 401 and "凭据不符" in b.get("error", ""), "5.4 错凭据 → 401", f"{s}")
s, b = call("GET", "/api/v1/meta")
check(b.get("api_prefix") == "/api/v1" and len(b.get("endpoints", [])) >= 15,
      "5.5 /meta 自述带版本前缀与全部端点", f"{b.get('version')} {len(b.get('endpoints', []))}")

badshape = []
for method, path in [("GET", "/api/v1/nope"), ("GET", "/api/v1/events"),
                     ("POST", "/api/v1/agents")]:
    s, b = call(method, path, {} if method == "POST" else None)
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

for cond, tag, detail in FW:
    print(("PASS" if cond else "FAIL") + "\t" + tag + ("\t" + detail if detail else ""))
PY

if ! test -s "$OUT"; then
  bad "驱动脚本无输出（语法/导入错误）"; cat "$OUT"
else
  while IFS=$'\t' read -r verdict tag detail; do
    [ -z "$verdict" ] && continue
    if [ "$verdict" = "PASS" ]; then ok "$tag"; else bad "$tag${detail:+（$detail）}"; fi
  done < "$OUT"
fi

echo
echo "==== 结果：✅ $pass / ❌ $fail ===="
[ "$fail" -eq 0 ] || { echo "❌ 信号灯 RED"; exit 1; }
echo "✅ 信号灯 GREEN"
exit 0
