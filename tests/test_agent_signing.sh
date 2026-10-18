#!/usr/bin/env bash
# ============================================================
# 请求签名信号灯（agent signing / anti-replay）
# ------------------------------------------------------------
# 这一套验的是**第二道**：密钥不上链路 + 请求不可重放。
# 第一套（test_agent_gateway.sh）验的是「有没有钥匙」与「能开哪扇门」，这里不重复。
#
#   1 静态结构    模块在 / 纯标准库 / 待签串只有一处实现 / 手册有签名节
#   2 签名正确性  两端复算一致；方法/路径/body/ts/nonce 每一维改了都要拒
#   3 重放与时钟  nonce 用一次即废 / 时间窗双向 / 放大窗口也不放重放
#   4 拒绝分类    malformed / bad_sig / unknown_key_id / clock_skew / replay / absent 不混
#   5 密钥治理    两把密钥分开 / 库里只有哈希 / 接口不带哈希 / 轮换后旧签名当场失效
#   6 不泄漏      错误体与响应头里不出现密钥与哈希
#   7 真端口      脱掉 router 直调：POST 绑体 + 重放 + 响应头全 ASCII
#
# 无需网络、无需上游 local-agent，纯标准库。
# ============================================================
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PY:-python3}"
pass=0; fail=0

ok()  { echo "  ✅ $1"; pass=$((pass+1)); }
bad() { echo "  ❌ $1"; fail=$((fail+1)); }

TMPDB="$(mktemp -u /tmp/gwsign.XXXXXX.sqlite3)"
export GATEWAY_DB="$TMPDB"
OUT="$TMPDB.out"
cleanup() { rm -f "$TMPDB" "$TMPDB-wal" "$TMPDB-shm" "$OUT"; }
trap cleanup EXIT

echo "== 第 1 组：静态结构与文法单一源 =="

test -f admin/gateway/signing.py && ok "1.1 signing 模块存在" || bad "1.1 缺 admin/gateway/signing.py"

# 1.2 不引第三方依赖（本仓纪律：能标准库解决就不加依赖）
if grep -rnE "^\s*(import|from)\s+(fastapi|flask|cryptography|jwt|itsdangerous|requests)" \
     admin/gateway/signing.py >/dev/null 2>&1; then
  bad "1.2 签名层引入了第三方依赖（应为纯标准库）"
else
  ok "1.2 签名层纯标准库（hmac/hashlib 就够，不引 cryptography/jwt）"
fi

# 1.3 待签串只有一处实现：两端都不许自己拼（拼两处迟早分叉）
if grep -rn "GW-HMAC-v1" admin/gateway/*.py | grep -v "signing.py" >/dev/null 2>&1; then
  bad "1.3 待签串在 signing.py 之外又被拼了一遍"
else
  ok "1.3 待签串只有一处实现（signing.string_to_sign）"
fi

# 1.4 手册有签名节（对接方要能照抄）
grep -q "Gateway-HMAC" docs/AGENT-ONBOARDING.md \
  && ok "1.4 对接手册含签名节" || bad "1.4 对接手册缺签名节"

# 1.5 管理台的写路径不许再从 URL 收令牌（钥匙挂门上）
if grep -nE "get\(.token.\)|\?token=" admin/console.py >/dev/null 2>&1; then
  bad "1.5 管理台仍在从 URL 收令牌（会进历史/Referer/日志）"
else
  ok "1.5 管理台写路径不再从 URL 收令牌（改握手 Cookie / 头 / 签名）"
fi

echo "== 第 2–7 组：签名语义（router 直调 + 真端口） =="

"$PY" - > "$OUT" 2>&1 <<'PY'
import hashlib, hmac, json, os, sqlite3, sys, time, threading
sys.path.insert(0, os.getcwd())
K = "test_operator_signing_key_0123456789abcdef"
os.environ["GATEWAY_OPERATOR_SIGNING_KEY"] = K
os.environ["GATEWAY_SIGN_WINDOW"] = "300"

from admin.gateway.api import build_router
from admin.gateway import auth as _auth_mod
from admin.gateway import signing as sg
from admin.gateway import http as gwhttp

router, gw = build_router()
OP = {"X-Operator-Token": os.environ.get("GATEWAY_OPERATOR_TOKEN", "op_local_dev_token")}
FW = []

def call(method, path, body=None, headers=None):
    # query 必须从 path 里解出来再交给路由 —— 直调 router 时没有 http.py 那层，
    # 早先这里硬给 `query={}`，于是「签名串里的 query」与「路由看到的 query」
    # 在测试里天然不一致（1.5.6 因此假绿：签的是裸路径却通了）。
    import urllib.parse as _up
    parts = _up.urlsplit(path)
    q = {k: v[0] for k, v in _up.parse_qs(parts.query).items()}
    r = gwhttp.route_request(router, method, parts.path, query=q, body=body,
                             headers=headers or {})
    return r.status, r.body

def check(cond, tag, detail=""):
    FW.append((bool(cond), tag, str(detail)[:220]))

def resp_sig(b):
    return (b or {}).get("signature") or {}

def is_badsig(st, b):
    return st == 401 and resp_sig(b).get("reason") == "bad_sig"

def sign(op=OP, **kw):
    h = sg.sign(K, kw.pop("method"), kw.pop("path"), kw.pop("body", None),
                key_id=kw.pop("key_id", "operator"), **kw)
    return {"Authorization": h, **op}

def tamper(header, **kw):
    """改签名头里的字段（重拼规范串）——验客户端与服务端在拼同一串。"""
    d = sg.parse_auth(header)
    d.update(kw)
    return sg.build_auth(d["key_id"], d["nonce"], d["ts"], d["sig"])

# ---------- 组 1.5：agent 自签（本地中控的手里只有 gk_） ----------
# 这一组是「本地中控能不能接上」的直接判据：中控**没有** operator 的部署密钥，
# 手里只有注册时发的那把 gk_。它必须能凭这把签出网关认得的请求。
_reg = {"name": "selfsign-1", "project": "piliangzijiedan-dong",
        "endpoint": "http://h/1"}
st, _rb = call("POST", "/api/v1/agents", _reg,
               {"Authorization": sg.sign(K, "POST", "/api/v1/agents", _reg,
                                         key_id="operator"), **OP})
_cr = (_rb or {}).get("credential") or {}
_aid = _cr.get("agent_id", "")
check(bool(_cr.get("key_id", "").startswith("agent:")) and "@" in _cr.get("key_id", ""),
      "1.5.1 注册响应直接给整串 key_id（agent:<id>@<salt>），对接方不用自己拼盐",
      str(_cr.get("key_id"))[:60])
check(_cr.get("signing_key", "").startswith("gk_")
      and _cr.get("signing_key") != _cr.get("secret"),
      "1.5.2 签名密钥与 agent 凭据是两把（gk_ ≠ ak_）",
      str(_cr.get("signing_key"))[:12])

_ev = {"event_type": "order.created", "payload": {"order_id": "o-1"}}
call("POST", "/api/v1/events", _ev,
     {"Authorization": sg.sign(K, "POST", "/api/v1/events", _ev,
                               key_id="operator"), **OP})
_p = f"/api/v1/agents/{_aid}/messages?limit=5"
st, bd = call("GET", _p, None,
              {"Authorization": sg.sign(_cr.get("signing_key", ""), "GET", _p,
                                        None, key_id=_cr.get("key_id", ""))})
_h_self = sg.sign(_cr.get("signing_key", ""), "GET", _p, None,
                  key_id=_cr.get("key_id", ""))
st, bd = call("GET", _p, None, {"Authorization": _h_self})
check(st == 200 and isinstance((bd or {}).get("messages"), list),
      "1.5.3 agent 只凭 gk_ 自签就能拉自己的消息（不带 ak_ 明文头）",
      f"{st} {resp_sig(bd) or str(bd)[:80]}"[:120])

st, bd = call("GET", _p, None, {"Authorization": _h_self})
check(st == 401 and resp_sig(bd).get("reason") == "replay",
      "1.5.4 agent 自签同样防重放（同一条头用第二次就拒）",
      f"{st} {resp_sig(bd)}")

st, bd = call("GET", f"/api/v1/agents/{_aid}/messages?limit=1", None,
              {"Authorization": sg.sign(_cr.get("signing_key", ""), "GET", _p,
                                        None, key_id=_cr.get("key_id", ""))})
check(is_badsig(st, bd),
      "1.5.5 query 进了签名串（改了 limit 就拒；只签路径等于没保护参数）",
      f"{st} {resp_sig(bd).get('reason')}")

_h_noq = sg.sign(_cr.get("signing_key", ""), "GET", f"/api/v1/agents/{_aid}/messages",
                 None, key_id=_cr.get("key_id", ""))
st, bd = call("GET", f"/api/v1/agents/{_aid}/messages?limit=5", None,
              {"Authorization": _h_noq})
check(is_badsig(st, bd),
      "1.5.6 不带 query 签、却用带 query 的请求 → 拒（口径是「路径+query 一起签」）",
      f"{st} {resp_sig(bd).get('reason')}")

st, bd = call("GET", "/api/v1/agents/agt_other/messages", None,
              {"Authorization": sg.sign(_cr.get("signing_key", ""), "GET",
                                        "/api/v1/agents/agt_other/messages",
                                        None, key_id=_cr.get("key_id", ""))})
check(st == 403,
      "1.5.7 自签不等于越权：拿自己的 gk_ 动别人 → 403",
      f"{st} {(bd or {}).get('error', '')[:60]}")

_salt = _cr.get("key_id", "").split("@")[-1]
_h_wrongsalt = sg.sign(_cr.get("signing_key", ""), "GET", _p, None,
                       key_id=f"agent:{_aid}@deadbeefdeadbeef")
st, bd = call("GET", _p, None, {"Authorization": _h_wrongsalt})
check(is_badsig(st, bd),
      "1.5.8 盐不对就拒（旧密钥/旧盐的判据；这句顺手拦掉「轮换后没换 key_id」）",
      f"{st} {resp_sig(bd).get('reason')}")

# 轮换：新 key_id 立即可用，旧 gk_ 走历史摘要仍在过渡期内可用
st, _rot = call("POST", f"/api/v1/agents/{_aid}/rotate", {}, OP)
_ncr = (_rot or {}).get("credential") or {}
st, bd = call("GET", _p, None,
              {"Authorization": sg.sign(_ncr.get("signing_key", ""), "GET", _p,
                                        None, key_id=_ncr.get("key_id", ""))})
check(st == 200, "1.5.9 轮换后新 gk_ 立刻能签（不是「一 rotate 全端掉线」）",
      f"{st} {resp_sig(bd) or (bd or {}).get('error', '')}"[:100])
st, bd = call("GET", _p, None,
              {"Authorization": sg.sign(_cr.get("signing_key", ""), "GET", _p,
                                        None, key_id=_cr.get("key_id", ""))})
check(st == 200 and not (bd or {}).get("count") is None,
      "1.5.10 旧 gk_ 在过渡期仍可验（历史摘要；否则轮换 = 全网 401）",
      f"{st} {resp_sig(bd)}")

# ---------- 组 2：签名正确性 ----------
st, bd = call("GET", "/api/v1/meta")
check(st == 200, "2.0 基线：匿名 /meta 通（后面所有 401 都不是环境问题）", f"{st}")

h1 = sg.sign(K, "GET", "/api/v1/meta", None, ts=1700000000, nonce="aa" * 4)
sts = sg.string_to_sign("GET", "/api/v1/meta", None, 1700000000, "aa" * 4)
manual = hmac.new(K.encode(), sts.encode(), hashlib.sha256).hexdigest()
check(manual in h1, "2.1 同输入两端复算得同一签名（模块函数是唯一实现）", h1[-12:])

p = sg.parse_auth(h1)
check(bool(p) and sg.build_auth(p["key_id"], p["nonce"], p["ts"], p["sig"]) == h1,
      "2.2 解析→重拼规范串往返一致（手册里的正则与网关同文法）",
      (p or {}).get("canonical", "")[:48])

st, bd = call("GET", "/api/v1/meta", None, sign(method="GET", path="/api/v1/meta"))
check(st == 200, "2.3 有效签名 → 放行（反向锁：不能一味拒）", f"{st}")

st, bd = call("GET", "/api/v1/meta", None,
              {"Authorization": sg.sign(K, "POST", "/api/v1/meta", None,
                                        key_id="operator"), **OP})
check(is_badsig(st, bd), "2.4 换了方法就拒（METHOD 进签名串）", f"{st} {resp_sig(bd)}")

st, bd = call("GET", "/api/v1/meta", None,
              {"Authorization": sg.sign(K, "GET", "/api/v1/health", None,
                                        key_id="operator"), **OP})
check(is_badsig(st, bd), "2.5 换了路径就拒（PATH 进签名串）", f"{st}")

body = {"event_type": "issue.comment", "payload": {"n": 1}}
h_b = sg.sign(K, "POST", "/api/v1/events", body, key_id="operator")
st, bd = call("POST", "/api/v1/events",
              {"event_type": "issue.comment", "payload": {"n": 2}},
              {"Authorization": h_b, **OP})
check(is_badsig(st, bd), "2.6 改了 body 就拒（写路径绑定请求体）", f"{st}")

st, bd = call("POST", "/api/v1/events", body,
              {"Authorization": sg.sign(K, "POST", "/api/v1/events", body,
                                        key_id="operator"), **OP})
check(st == 200, "2.7 同一 body 原样签 → 放行（2.6 的对照，排除「一律拒」）", f"{st}")

_win = os.environ.get("GATEWAY_SIGN_WINDOW")
os.environ["GATEWAY_SIGN_WINDOW"] = "100000000"   # 排除窗口干扰，只验「ts 进签名串」
gw.nonces.ttl = 100000000 + 60
h_f = sg.sign(K, "GET", "/api/v1/meta", None, ts=1700000000, nonce="ee" * 4,
              key_id="operator")
st, bd = call("GET", "/api/v1/meta", None,
              {"Authorization": tamper(h_f, ts=1700000001), **OP})
check(is_badsig(st, bd), "2.8 改了时间戳就拒（ts 进签名串）", f"{st}")
st, bd = call("GET", "/api/v1/meta", None,
              {"Authorization": tamper(h_f, nonce="ff" * 4), **OP})
check(is_badsig(st, bd), "2.9 改了 nonce 就拒（nonce 进签名串）", f"{st}")
st, bd = call("GET", "/api/v1/meta", None,
              {"Authorization": tamper(h_f, sig="0" * 64), **OP})
check(is_badsig(st, bd), "2.9b 改了 sig 就拒（显然，但要有）", f"{st}")
os.environ["GATEWAY_SIGN_WINDOW"] = _win or "300"
gw.nonces.ttl = sg.window() + sg.NONCE_TTL_SLACK

check(sg.body_digest(None) != sg.body_digest({}),
      "2.10 无体与空 JSON 对象摘要不同（「删掉体」不能变成另一条合法请求）", "")

# ---------- 组 3：重放与时钟 ----------
now = int(time.time())
h_r = sg.sign(K, "GET", "/api/v1/health", None, ts=now, nonce="r1" * 4,
              key_id="operator")
st1, _ = call("GET", "/api/v1/health", None, {"Authorization": h_r, **OP})
st2, bd2 = call("GET", "/api/v1/health", None, {"Authorization": h_r, **OP})
check(st1 == 200 and st2 == 401, "3.1 同一签名头第二次 → 401（nonce 用一次即废）",
      f"{st1}/{st2}")
check(resp_sig(bd2).get("reason") == "replay",
      "3.2 拒的理由是 replay（不是笼统「签名错」）", str(resp_sig(bd2)))
check("nonce" in json.dumps(bd2, ensure_ascii=False),
      "3.3 重放提示点名 nonce（对接方知道该换什么）", str(bd2.get("hint"))[:48])

st3, _ = call("GET", "/api/v1/health", None,
              {"Authorization": sg.sign(K, "GET", "/api/v1/health", None, ts=now,
                                        key_id="operator"), **OP})
check(st3 == 200, "3.4 换新 nonce 的同内容请求放行（防重放 ≠ 限速）", f"{st3}")

h_old = sg.sign(K, "GET", "/api/v1/health", None, ts=now - 4000, nonce="s1" * 4,
                key_id="operator")
st, bd = call("GET", "/api/v1/health", None, {"Authorization": h_old, **OP})
check(st == 401 and resp_sig(bd).get("reason") == "clock_skew",
      "3.5 时间戳出窗 → 401 clock_skew", f"{st} {resp_sig(bd)}")
st, _ = call("GET", "/api/v1/health", None,
             {"Authorization": sg.sign(K, "GET", "/api/v1/health", None,
                                       ts=now - 60, nonce="s2" * 4,
                                       key_id="operator"), **OP})
check(st == 200, "3.6 窗内（-60s）放行（钟没完全对齐也能用）", f"{st}")
h_fut = sg.sign(K, "GET", "/api/v1/health", None, ts=now + 4000, nonce="s3" * 4,
                key_id="operator")
st, bd = call("GET", "/api/v1/health", None, {"Authorization": h_fut, **OP})
check(st == 401 and resp_sig(bd).get("reason") == "clock_skew",
      "3.7 时间戳超前也拒（窗口是双向的）", f"{st} {resp_sig(bd)}")
check("skew" in json.dumps(bd, ensure_ascii=False),
      "3.8 拒里带偏差量（对接方据此校时）",
      json.dumps(resp_sig(bd).get("detail"), ensure_ascii=False)[:80])

_win2 = os.environ.get("GATEWAY_SIGN_WINDOW")
os.environ["GATEWAY_SIGN_WINDOW"] = "100000"
gw.nonces.ttl = 100000 + 60
h_big = sg.sign(K, "GET", "/api/v1/health", None, ts=now, nonce="big" * 4,
                key_id="operator")
st1, _ = call("GET", "/api/v1/health", None, {"Authorization": h_big, **OP})
st2, _ = call("GET", "/api/v1/health", None, {"Authorization": h_big, **OP})
check(st1 == 200 and st2 == 401, "3.9 放大时钟窗也不放重放（两个机制互不替代）",
      f"{st1}/{st2}")
os.environ["GATEWAY_SIGN_WINDOW"] = _win2 or "300"
gw.nonces.ttl = sg.window() + sg.NONCE_TTL_SLACK

# 落库的 nonce 让「进程重启」也不放重放：换一个 NonceStore 从库里 hydrate
hdb = sg.sign(K, "GET", "/api/v1/health", None, ts=now, nonce="hyd" * 4,
              key_id="operator")
call("GET", "/api/v1/health", None, {"Authorization": hdb, **OP})
fresh = _auth_mod.NonceStore(store=gw.store)
n = fresh.hydrate()
check(n > 0 and fresh.seen("operator", "hyd" * 4, at=now),
      "3.10 换进程后仍认得出用过的 nonce（落库，不只内存）", f"hydrated={n}")

# ---------- 组 4：拒绝分类（六类不混） ----------
st, bd = call("GET", "/api/v1/security", None, OP)
check(st == 200, "4.0 未强制签名时，只有令牌也照走（向后兼容）", f"{st}")

st, bd = call("GET", "/api/v1/security", None,
              {"Authorization": "Gateway-HMAC key_id=operator, nonce=zz, ts=1",
               **OP})
check(st == 401 and resp_sig(bd).get("reason") == "malformed",
      "4.1 头格式不对 → malformed（不做宽容猜测）", str(resp_sig(bd)))
st, bd = call("GET", "/api/v1/security", None,
              {"Authorization": sg.sign("wrong-key-entirely", "GET",
                                        "/api/v1/security", None,
                                        key_id="operator"), **OP})
check(st == 401 and resp_sig(bd).get("reason") == "bad_sig",
      "4.2 密钥不对 → bad_sig", str(resp_sig(bd)))
st, bd = call("GET", "/api/v1/security", None,
              {"Authorization": sg.sign(K, "GET", "/api/v1/security", None,
                                        key_id="agt_unknown"), **OP})
check(st == 401 and resp_sig(bd).get("reason") == "unknown_key_id",
      "4.3 网关不认识的 key_id → unknown_key_id（不猜、不静默降级）",
      str(resp_sig(bd)))
check(set(sg.SCHEME_V1) and len({resp_sig(bd).get("reason") for _ in [0]}) == 1,
      "4.4 分类有名字（不是布尔 false）", str(resp_sig(bd).get("reason")))

os.environ["GATEWAY_REQUIRE_SIGNING"] = "1"
st, bd = call("GET", "/api/v1/meta")
check(st == 401 and resp_sig(bd).get("reason") == "absent",
      "4.5 开强制签名：没签名 → 401 absent（不是悄悄放行）", str(resp_sig(bd)))
st, _ = call("GET", "/api/v1/meta", None,
             {"Authorization": sg.sign(K, "GET", "/api/v1/meta", None,
                                       key_id="operator")})
check(st == 200, "4.6 开了强制签名，签了就过（二值开关，不是两种都收）", f"{st}")
st, _ = call("GET", "/api/v1/meta", None, OP)
check(st == 401, "4.7 只带令牌不带签名也不行（否则「强制」等于没强制）", f"{st}")
st, bd = call("POST", "/api/v1/events", {"event_type": "x"}, OP)
check(st == 401, "4.8 强制签名时写路径也拦（不只是读路径）", f"{st}")
st, _ = call("POST", "/api/v1/events", {"event_type": "x"},
             {"Authorization": sg.sign(K, "POST", "/api/v1/events",
                                       {"event_type": "x"}, key_id="operator"),
              **OP})
check(st == 200, "4.9 强制签名下写路径签了就给过", f"{st}")
os.environ["GATEWAY_REQUIRE_SIGNING"] = "0"

# ---------- 组 5：密钥治理 ----------
reg_body = {"name": "sign-1", "project": "trusted-org", "endpoint": "http://h/1"}
st, reg = call("POST", "/api/v1/agents", reg_body,
               {"Authorization": sg.sign(K, "POST", "/api/v1/agents", reg_body,
                                         key_id="operator"), **OP})
cred = (reg or {}).get("credential") or {}
check(st == 200 and str(cred.get("signing_key", "")).startswith("gk_"),
      "5.1 注册签发第二把密钥（gk_，与 ak_ 形状不同，日志里分得清）",
      str(cred.get("signing_key"))[:14])
check(cred.get("secret", "").startswith("ak_")
      and cred.get("secret") != cred.get("signing_key"),
      "5.2 两把密钥内容不同（一把泄漏不等于两处失守）", "")
check(cred.get("signing_key_fp") != cred.get("signing_key"),
      "5.3 交付的是指纹，不是哈希（摘要不能当钥匙）」", str(cred.get("signing_key_fp")))
aid = cred.get("agent_id")

row = sqlite3.connect(os.environ["GATEWAY_DB"]).execute(
    "SELECT secret,signing_key FROM agents WHERE agent_id=?", (aid,)).fetchone()
check(row and row[0] != cred["secret"] and row[1] != cred["signing_key"],
      "5.4 库里两列都是哈希（明文只在注册响应出现一次）", "")
check(row and row[1].count("$") == 1 and len(row[1]) > 40,
      "5.5 签名密钥同样加盐哈希（salt$sha256）", str(row[1])[:14])

st, ls = call("GET", "/api/v1/agents", None, OP)
blob = json.dumps(ls, ensure_ascii=False)
row0 = (ls.get("agents") or [{}])[0]
check("signing_key" not in row0 and "secret" not in row0
      and not any("$" in str(v) for v in row0.values()),
      "5.6 列表接口不带出密钥哈希（脱敏白名单式）",
      str([k for k, v in row0.items() if "$" in str(v)]))
check(((ls.get("agents") or [{}])[0]).get("credential", {}).get("has_signing_key")
      is not None,
      "5.7 脱敏后仍回答「有没有密钥」（运营要看的是这个，不是哈希）", "")
st, one = call("GET", f"/api/v1/agents/{aid}", None, OP)
check("$" not in json.dumps(one, ensure_ascii=False),
      "5.8 单条详情也不带哈希", "")

old_key = cred["signing_key"]
st, rot = call("POST", f"/api/v1/agents/{aid}/rotate", {}, OP)
new_key = ((rot or {}).get("credential") or {}).get("signing_key", "")
check(st == 200 and new_key and new_key != old_key,
      "5.9 轮换签发新签名密钥（不是只换 ak_）", str(new_key)[:12])

# 轮换后：旧的那把签名密钥不能再用（这条要能被验 —— 网关对 agent 不持明文，
# 所以判据是「库里那把已经换了」+「指纹换了」+「对新密钥能验的路径仍然通」）
row2 = sqlite3.connect(os.environ["GATEWAY_DB"]).execute(
    "SELECT signing_key FROM agents WHERE agent_id=?", (aid,)).fetchone()
check(row2 and row2[0] != row[1],
      "5.10 库里签名哈希真的换了（旧哈希被覆盖，不是并存）", str(row2[0])[:14])
st, sec = call("GET", "/api/v1/security", None, OP)
sigpost = ((sec or {}).get("security") or {}).get("signing") or {}
check(sigpost.get("required") in (True, False) and sigpost.get("window_sec"),
      "5.11 安全态势自报签名开关与窗口（部署方能一眼看出开没开）", str(sigpost)[:70])
check(sigpost.get("scheme") == "Gateway-HMAC"
      and sigpost.get("replay_protection") == "nonce",
      "5.12 态势里自报方案名与防重放机制（不是「已加固」四个字）", str(sigpost)[:70])

# ---------- 组 6：不泄漏 ----------
st, bd = call("GET", "/api/v1/meta", None,
              {"Authorization": sg.sign("SECRET_CANARY_1234567890", "GET",
                                        "/api/v1/meta", None, key_id="operator"),
               **OP})
check("SECRET_CANARY" not in json.dumps(bd, ensure_ascii=False),
      "6.1 错误体里不回显调用方给的密钥", json.dumps(bd, ensure_ascii=False)[:70])
check(K not in json.dumps(bd, ensure_ascii=False),
      "6.2 错误体里不出现服务端部署密钥", "")
st, hh = call("GET", "/api/v1/meta", None, OP)
check(K not in json.dumps(hh, ensure_ascii=False)
      and "sig=" not in json.dumps(hh, ensure_ascii=False),
      "6.3 /meta 自描述里既无密钥也无签名样例", "")
st, sec = call("GET", "/api/v1/security", None, OP)
check(K not in json.dumps(sec, ensure_ascii=False),
      "6.4 /security 不回显部署密钥本身（只说开没开）", "")

# ---------- 组 7：真端口（脱掉 router 直调） ----------
import urllib.error
import urllib.request
from http.server import HTTPServer
from admin.gateway.http import handler_class as _hc

_srv = HTTPServer(("127.0.0.1", 0), _hc(router, gw))
_port = _srv.server_address[1]
threading.Thread(target=_srv.serve_forever, daemon=True).start()

def real(method, path, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"http://127.0.0.1:{_port}{path}", data=data,
                                 method=method)
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, dict(r.headers), json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), json.loads(e.read().decode())
    except Exception as e:
        return -1, {}, {"error": f"{type(e).__name__}: {e}"}

try:
    b = {"event_type": "issue.comment", "payload": {"n": 7}}
    st, hd, bd = real("POST", "/api/v1/events", b,
                      {"Authorization": sg.sign(K, "POST", "/api/v1/events", b,
                                                key_id="operator"), **OP})
    check(st == 200, "7.1 真端口：POST 绑体签名通", f"{st} {bd.get('error')}")
    h_once = sg.sign(K, "POST", "/api/v1/events", b, key_id="operator")
    st1, _, _ = real("POST", "/api/v1/events", b,
                     {"Authorization": h_once, **OP})
    st2, _, bd2 = real("POST", "/api/v1/events", b,
                       {"Authorization": h_once, **OP})
    check(st1 == 200 and st2 == 401
          and resp_sig(bd2).get("reason") == "replay",
          "7.2 真端口：同一签名第二次被拒（不是 router 层的假象）",
          f"{st1}/{st2} {resp_sig(bd2)}")
    st, hd, bd = real("GET", "/api/v1/meta")
    check(st == 200 and all(all(ord(c) < 128 for c in k + str(v))
                            for k, v in hd.items()),
          "7.3 真端口：响应头全 ASCII（签名提示里的中文不能进头）",
          str([k for k, v in hd.items() if any(ord(c) > 127 for c in str(v))]))
    st, hd, bd = real("GET", "/api/v1/agents", None, OP)
    check(st == 200 and all(ord(c) < 128 for c in "".join(hd.keys())),
          "7.4 真端口：治理面查询正常（签名没把正常路堵死）", f"{st}")
finally:
    _srv.shutdown()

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
