# -*- coding: utf-8 -*-
"""Agent 网关 · API 装配（路由表 + 中间件 + 版本前缀）。

把 `handlers.Gateway` 的业务挂成 HTTP 接口。所有接口走 `/api/v1/` 前缀——
版本前缀是给「500 个 agent 各自在不同时间对接」准备的地基：将来变更协议
可以并行开 `/api/v2/`，不用把所有客户端拉齐。

## 中间件链（顺序即执行序）

洋葱模型：**先注册的在外层**（`router.dispatch` 里 `call(0)` 先跑第 0 个，
`nxt()` 才进下一层）。所以下面这个顺序 = 真实执行序：

    1. request_id    给每个请求打 id（日志/审计可追）
    2. authenticate  认「你是谁」（operator / master / agent / 匿名）
    3. signature     认「这条请求是不是你刚发的」（HMAC 签名 + 时间窗 + nonce）
    4. mode_tick     驱动降级回路（按间隔节流跑探针；不参与判定；匿名不驱动）
    5. authorize     认「你能开哪扇门」（按路由 level + 限流 + 拒绝留痕）
    6. error_shape   统一错误 JSON 形状（不让异常裸奔成 HTML）

`mode_tick` 必须在 `authorize` **之前**（更靠外）：降级回路的驱动权属于「有请求来」
这件事，不属于「这个请求拿到了钥匙」。放在里面的话，401/429 直接被 `authorize`
返回、根本不会调 `nxt()` —— 网关整天只收发垃圾流量（对接方钥匙过期、被限流、
被扫）的时候，探针一次都不跑，执行臂半夜挂了照样挂到早上。

它也不能比 `signature` 更靠外：那里还是「未认证的流量」，让匿名请求驱动
探针，等于开一个「不需要钥匙就能让网关去拨上游」的口子。所以正好卡在两者之间。

`signature` 放在 `authorize` **之前**，因为它是认证信息的一种：一个签名不对的
`POST /events` 不该先被判「你有没有 operator 钥匙」——那会把「伪造请求」
和「拿错钥匙」混成一类。

## 接口清单见 `router.describe()` 与 `docs/AGENT-ONBOARDING.md`
"""
import json
import os
import time
import uuid

from . import auth as _auth
from . import mode as _mode
from . import redact as _redact
from . import rules as _rules
from . import signing as _signing
from .signing import SCHEME_V1, build_auth  # noqa: F401
from .handlers import Gateway, GatewayError
from .router import Response, Router

API_PREFIX = "/api/v1"


def _deny_message(need, principal):
    """401 的措辞：说清「这个接口要谁的钥匙」，而不是笼统的「缺少凭据」。"""
    have = principal.cred_kind
    if need == "operator":
        return ("该接口需要 operator 令牌（治理面）：请带 X-Operator-Token。"
                f"当前身份：{have}")
    if need == "master":
        return ("该接口需要 master key 或 operator 令牌。"
                f"当前身份：{have}")
    return ("该接口需要 agent 凭据：X-Agent-Id + X-Agent-Secret"
            "（注册响应里的 credential）。"
            + ("" if have == "anonymous" else f"当前身份：{have}"))


def _deny_hint(need):
    if need == "operator":
        return ("operator 令牌由部署方设置（GATEWAY_OPERATOR_TOKEN）；"
                "本机默认值见 docs/AGENT-ONBOARDING.md §0.5 —— 对外部署必须换掉。")
    if need == "master":
        return "master key 由部署方设置（GATEWAY_MASTER_KEY）。"
    return "注册接口的响应里带 credential，务必保存（明文只给一次）。"


#: 签名失败的分类措辞。**分类而不是一句「签名错误」**：
#: 对接方要靠它决定「去校时」「换 nonce」还是「去换密钥」，三者的修法完全不同。
_SIG_REASON_TEXT = {
    "malformed": "签名头格式不对",
    "clock_skew": "时间戳超出允许窗口",
    "replay": "nonce 已被使用（重放）",
    "bad_sig": "签名与服务端复算不一致",
    "absent": "缺少签名头",
    "unknown_key_id": "网关不认识这个 key_id",
}


def _sig_reason_text(reason):
    return _SIG_REASON_TEXT.get(reason, reason or "未知原因")


def _sig_hint(reason):
    if reason == "clock_skew":
        return "客户端与服务端时钟差超出窗口；先校时（NTP）或调 GATEWAY_SIGN_WINDOW。"
    if reason == "replay":
        return "每次请求换一个新 nonce（不要复用同一签名头重试）。"
    if reason == "unknown_key_id":
        return "签名密钥由部署方持有：operator 用 GATEWAY_OPERATOR_SIGNING_KEY。"
    if reason == "absent":
        return ("带 `Authorization: " + build_auth('operator', '<hex>', 0, '<hex64>')
                + "`；本地没有密钥时用 python3 -m admin.gateway --sign 生成")
    return ("签名串 = `" + SCHEME_V1 + "` 换行 METHOD 换行 PATH 换行 "
            "sha256(body) 换行 ts 换行 nonce —— 见 docs/AGENT-ONBOARDING.md §6.6")


def _ascii(text):
    """把任意文本压成 latin-1 安全的头值。非 ASCII 字符换成 `?` 并标注截断。"""
    out = []
    for ch in str(text):
        out.append(ch if ord(ch) < 128 else "?")
    v = "".join(out)
    if any(ord(ch) >= 128 for ch in str(text)):
        v = (v[:80] + "-nonascii") if len(v) > 80 else v + "-nonascii"
    return v


def _actor(req):
    """审计里的操作者标签：取**已认证**主体的 actor，取不到就是 anonymous。"""
    p = (req.get("ctx") or {}).get("principal")
    return getattr(p, "actor", "anonymous")


def _int_q(q, key, default, lo=1, hi=100000):
    """取整数 query 参数。**不做静默兜底**：

    `int(q.get("limit") or 100)` 遇到 `?limit=abc` 会抛 ValueError，
    被 router 兜成 500 ——「客户端写错参数」被报成「服务端出故障」，
    对接方会去查网关日志，而真正要改的是它自己的 URL。
    所以这里给 422 + 说清取值范围；负数同理（`LIMIT -1` 在 sqlite 里是「不限」，
    那等于绕过 limit，必须挡）。
    """
    raw = q.get(key)
    if raw is None or raw == "":
        return default
    try:
        v = int(str(raw).strip())
    except (TypeError, ValueError):
        raise GatewayError(f"参数 {key} 必须是整数，收到 {raw!r}", code=422,
                           extra={"field": key, "limit_range": [lo, hi]})
    if v < lo or v > hi:
        raise GatewayError(f"参数 {key} 超出范围 [{lo},{hi}]，收到 {v}", code=422,
                           extra={"field": key, "limit_range": [lo, hi]})
    return v


def build_router(gateway=None):
    gw = gateway or Gateway()
    r = Router()

    # `auth` 布尔是给人和旧脚本看的（「要不要钥匙」）；`level` 才是事实源。
    # 两者由**同一处**推导，不各写一遍——不然迟早出现
    # 「auth=True 但 level=anonymous」这种自相矛盾的描述。
    def _anon(path, handler, desc, method="get"):
        getattr(r, method)(path, handler, auth=False, level="anonymous", desc=desc)

    def _gated(path, handler, desc, level, method="post"):
        getattr(r, method)(path, handler, auth=True, level=level, desc=desc)

    # ---------------- 中间件 ----------------
    @r.middleware
    def request_id(req, nxt):
        rid = req["headers"].get("X-Request-Id") or uuid.uuid4().hex[:12]
        req["ctx"]["request_id"] = rid
        resp = nxt()
        resp.headers["X-Request-Id"] = rid
        return resp

    @r.middleware
    def authenticate(req, nxt):
        """认证：认出「谁」——operator / master / agent / 匿名。

        **只认证，不授权**。授权看路由的 `level`，在下一个中间件里做。
        把两件事拆开，是因为混在一起时「这个接口该给谁」就散进 if 里了，
        而鉴权最怕的就是「漏了一条路」——散着写必然漏（Issue #34 说的就是这个）。
        """
        p = _auth.detect(req["headers"], store=gw.store)
        req["ctx"]["principal"] = p
        req["ctx"]["level"] = p.level
        # 把库递到 ctx 里：`router._internal_error()` 是**最后一道**兜底，
        # 它拿不到 Gateway 实例，只能靠这里递下去 —— 否则 500 的原文就无处可落，
        # 要么丢掉（排障无门），要么回给调用方（泄漏面）。
        req["ctx"]["store"] = gw.store
        # 兼容旧字段：业务层（handlers）过去用 ctx["agent_id"]/["secret"]，
        # 这里只在「agent 身份」时才填，别把 operator 的令牌当 agent 密钥递下去。
        if p.cred_kind == "agent":
            req["ctx"]["agent_id"] = p.agent_id
            req["ctx"]["secret"] = p.secret
        return nxt()

    @r.middleware
    def signature(req, nxt):
        """第二道：**请求签名 + 防重放**（Issue #34 之后那轮补的）。

        与 `authenticate` 刻意分开，因为它们回答不同的问题：

            authenticate  你是谁？（钥匙对不对）
            signature     这条请求**是你刚发的**吗？（不可重放、密钥不上链路）

        三段判定，各自独立可测：

        ① `GATEWAY_REQUIRE_SIGNING=1` 时**没有有效签名一律拒**（401）；
           没开时「带了就必须验过」——带了错签名仍然拒（否则「伪签名」形同虚设）。
        ② 时间戳超窗 → `clock_skew`；nonce 用过 → `replay`。两者都是 401，
           但 `reason` 不同：对接方要能区分「去校时」和「换 nonce」。
        ③ 通过则把 `signed/key_id` 记进 principal —— 审计里能看出这次调用
           **是签过名的还是裸密钥**，这正是「上线后怎么知道签名真开了」的凭据。

        为什么签名的 key_id 用 `operator`（而不是复用 agent 的 `agt_*`）：
        网关只持有 operator 那把明文的部署密钥，agent 的签名密钥库里只有哈希
        （不落明文是纪律）。这条边界写在 docs/SECURITY.md §6，不假装支持。
        """
        # 签名覆盖 **path + query**：只签路径的话，「改 query」等于改了一条
        # 已被认可的请求；而两边口径不一致时带参数的 GET 会一律 bad_sig。
        st = _auth.signing_status(req["headers"], gw.store, req["method"],
                                  _signing.signed_path(req["path"],
                                                       req["query"]),
                                  req["body"])
        p = req["ctx"]["principal"]
        if st["present"]:
            if not st["ok"]:
                gw.store.audit(p.actor, "auth.deny.signature", req["path"],
                               {"reason": st["reason"], "key_id": st["key_id"]})
                return Response(401, {
                    "ok": False,
                    "error": f"请求签名无效：{_sig_reason_text(st['reason'])}",
                    "signature": {"present": True, **{k: st[k] for k in
                                  ("ok", "reason", "key_id")},
                                  "detail": st.get("detail") or {}},
                    "principal": p.to_dict(),
                    "hint": _sig_hint(st["reason"])})
            # 防重放：**验过签名之后**才查 nonce。顺序不能反——
            # 先查 nonce 的话，伪签名者可以拿别人的 nonce 去「占位」，
            # 让真客户端的合法请求变成 replay（一个不需要密钥就能造成的拒绝服务）。
            if gw.nonces.seen(st["key_id"], st["detail"]["nonce"],
                              at=st["detail"]["ts"]):
                gw.store.audit(p.actor, "auth.deny.replay", req["path"],
                               {"key_id": st["key_id"],
                                "nonce": st["detail"]["nonce"]})
                return Response(401, {
                    "ok": False, "error": "请求签名已被使用过（重放）",
                    "signature": {"present": True, "ok": False,
                                  "reason": "replay", "key_id": st["key_id"]},
                    "principal": p.to_dict(),
                    "hint": "nonce 一只用一次；重试请换新 nonce(与时间戳)。"})
            gw.nonces.remember(st["key_id"], st["detail"]["nonce"],
                               st["detail"]["ts"])
            p.signed, p.key_id = True, st["key_id"]
            req["ctx"]["signed"] = True
            # 「持有 gk_」本身就是身份：这条请求只有该 agent 签得出来。
            # 不升级的话，agent 即使签过了仍必须再带 `ak_` 明文头 ——
            # 签名的意义（密钥不上链路）当场作废一半。所以这里补上：
            # 匿名 + `agent:<id>` 的有效签名 → 认成该 agent 的 agent 平面身份。
            if p.cred_kind == "none":
                aid_signed = _auth.parse_agent_key_id(st["key_id"])
                if aid_signed:
                    p.cred_kind, p.level = "agent", _auth.LEVELS["agent"]
                    p.actor, p.agent_id = f"agent:{aid_signed}", aid_signed
                    p.via = "agent_signature"
                    req["ctx"]["agent_id"] = aid_signed
        elif _auth.signing_required():
            gw.store.audit(p.actor, "auth.deny.signature", req["path"],
                           {"reason": "required_but_absent"})
            return Response(401, {
                "ok": False,
                "error": ("本网关要求请求签名（GATEWAY_REQUIRE_SIGNING=1）："
                          "请带 Authorization 签名头"),
                "signature": {"present": False, "ok": False,
                              "reason": "absent"},
                "principal": p.to_dict(),
                "hint": _sig_hint("absent")})
        return nxt()

    @r.middleware
    def mode_tick(req, nxt):
        """降级回路的**驱动源**：按间隔节流地跑一次探针（Issue #37 复查）。

        为什么挂在中间件而不是「定时器」：本仓是纯标准库 + 单进程 http.server，
        没有调度器可用；加一个线程池去跑探针，一来多一份并发隐患，
        二来 `--serve` 之外（CLI、测试）就跑不到，会出现「同一条降级逻辑
        在两种入口下行为不同」——那比不做更糟。挂在请求路径上，
        `--serve` 是唯一真去派单的形态，也就成了唯一需要它的形态。

        四条纪律：

        - **先转再放行**：`tick()` 在 `nxt()` **之前**调。放在返回之后的话，
          凡是提前 `return Response(...)` 的路径（404 / 405 / 401 / 429 /
          业务异常）都走不到 tick —— 连路由都没匹配上的请求也白来了。
        - **不参与判定**：`tick()` 自己吞掉所有异常，这里再兜一层 ——
          探针坏了不能让一次注册 / 触发失败。
        - **不拖请求**：调的是 `tick_async()`，探针在旁路线程里跑。`--serve` 是
          单进程 `http.server`，同步调的话执行臂一卡（探针最长 300ms）**每个请求
          都得白等**，而本该「降级后照常能用」的 manual 就被一个探测动作拖住了。
        - **节流**（`GATEWAY_MODE_TICK_SEC`，默认 60s，0=关）：
          请求路径上拨上游，得按时间算，不能按请求算。
        - **不带信息回来**：要看结果走 `/api/v1/mode`，中间件只负责「让回路转」。

        顺序卡在 `signature` **之后**、`authorize` **之前**，两个方向都不是随便放的：

        - 比 `signature` 更外 → 匿名流量就能驱动网关去拨上游（给自己开的口子）。
        - 比 `authorize` 更内 → 被 401 / 429 挡掉的请求根本进不来，
          「网关整天只收发垃圾流量」时就再也不体检了（这正是上一轮的坑，只修了一半）。

        **但只靠位置挡不住匿名**：`signature` 的职责是「这条请求有没有被签过」，
        不是「你是谁」—— 匿名请求在那层一律放行（没开 `GATEWAY_REQUIRE_SIGNING`
        时更是原样往下走）。所以「不许匿名驱动探针」必须在这里**显式判**：
        主体是 `none`（没认出任何凭据）就直接放行，不拨上游。

        这也正是 `authorize` 挡不住的那一类：它挡的是「你这个身份不够」，
        而匿名本身是合法身份（`/meta`、`/health` 就靠它）。

        洋葱模型下「更靠外」= **先注册**，所以这个函数要写在 `authorize` 声明之前。
        """
        p = req["ctx"].get("principal")
        if getattr(p, "cred_kind", "none") != "none":
            try:
                gw.mode.tick_async()
            except Exception:  # noqa: BLE001
                pass
        return nxt()

    @r.middleware
    def authorize(req, nxt):
        """授权 + 限流 + 拒绝审计。三道都在这里，理由是它们同源：

        ① 没到路由要求的身份等级 → 401（没钥匙/钥匙不对）
        ② 到了但额度用尽       → 429（有钥匙，但别刷）
        ③ 拒绝也要留痕         → 审计 `auth.deny.*`（"谁被挡了"和"谁做了什么"同等重要）

        401 的措辞按路由要求分档：要 operator 就说 operator，要 agent 就说 agent。
        统一成「缺少凭据」会让对接方去翻半天手册才知道该找谁要钥匙。
        """
        route = req.get("route")
        need = route.level if route is not None else "agent"
        p = req["ctx"]["principal"]
        need_lv = _auth.required_level(need)
        # 「自己」类路由：operator/master 越过自限；agent 必须是本人。
        # 这一条是**授权**里的第二问（「你有钥匙」→「这钥匙能开这扇门吗」），
        # 只做 401 不做这条的话，任何一个接入方都能停掉别人的 agent。
        if _auth.self_scoped(need):
            aid = (req.get("params") or {}).get("agent_id")
            # 匿名先判 401：没钥匙的人该去解决「钥匙」，不是「范围」。
            # 先出 403 会把一个「未认证」误报成「越权」，把对接方指向错误的方向。
            if aid and p.level >= _auth.LEVELS["agent"] \
                    and not _auth.agent_matches(p, aid):
                gw.store.audit(p.actor, "auth.deny.scope", req["path"],
                               {"need": need, "target": aid,
                                "have": p.cred_kind})
                return Response(403, {
                    "ok": False,
                    "error": (f"只能操作自己的 agent：目标 {aid}，"
                              f"当前身份 {p.actor}"),
                    "need": need, "target": aid, "principal": p.to_dict(),
                    "hint": "停别人的 agent / 拉别人的消息要 operator 令牌。"})
        if p.level < need_lv:
            gw.store.audit(p.actor, "auth.deny.level", req["path"],
                           {"need": need, "have": p.cred_kind,
                            "method": req["method"]})
            return Response(401, {"ok": False,
                                  "error": _deny_message(need, p),
                                  "need": need, "have": p.cred_kind,
                                  "principal": p.to_dict(),
                                  "hint": _deny_hint(need)})
        kind = "write" if _auth.is_write(req["method"], req["path"]) else "read"
        rl = gw.limiter.check(p, kind)
        if not rl["ok"]:
            gw.store.audit(p.actor, "auth.deny.rate", req["path"],
                           {"kind": kind, "limit": rl["limit"]})
            resp = Response(429, {"ok": False, "error": rl["reason"],
                                  "rate": rl, "principal": p.to_dict()})
            resp.headers["Retry-After"] = str(rl["retry_after"])
            return resp
        resp = nxt()
        resp.headers["X-RateLimit-Limit"] = str(rl["limit"])
        resp.headers["X-RateLimit-Remaining"] = str(rl["remaining"])
        resp.headers["X-RateLimit-Kind"] = kind
        # 认证提示走**响应头**，而 HTTP 头只能是 latin-1。
        # 中文提示直接塞进去会让整个响应在 send_header 处炸掉
        # （实跑踩过：RemoteDisconnected + UnicodeEncodeError，页面全白）。
        # 所以这里只放可打印 ASCII 摘要，中文原文放在 body/日志口径里。
        if p.note:
            resp.headers["X-Auth-Note"] = _ascii(p.note)
        return resp

    @r.middleware
    def scrub_egress(req, nxt):
        """出口兜底扫描：`GATEWAY_STRICT_SCRUB=1` 时，响应体里**不许有明文密钥形状**。

        它是最后一道，不是第一道。正常路径都不该需要它 —— 留着是因为
        「正常路径」这个假设错过一次（幂等注册分支漏摘哈希）。
        常态不扫：它要遍历整个响应体，热路径上不该付这份钱。
        """
        resp = nxt()
        if not _redact.strict():
            return resp
        try:
            hits = _redact.tripwire(resp.body)
        except Exception:  # noqa: BLE001
            return resp      # 扫描器自己坏了，不该把一次正常响应变成 500
        if hits:
            gw.store.audit(_actor(req), "gateway.scrub.violation", req["path"],
                           {"fields": hits[:10], "count": len(hits),
                            "note": "严格模式下响应体里出现了明文密钥形状"})
            return Response(500, {
                "ok": False,
                "error": "响应脱敏自检未通过（详情已记入审计）",
                "fields": hits[:10],
                "hint": "这是网关自身的缺陷：某条返回路径漏了 redact.scrub()",
            })
        return resp

    @r.middleware
    def error_shape(req, nxt):
        """统一形状：**失败一定带 `ok:false` + `error`**。

        原来只把非 dict/list 的 body 包一层，于是 `{...}` 这种「碰巧是 dict」
        的失败响应可能不带 `ok` —— 5.6 那条断言在验的就是这个形状，
        所以这里显式补：状态码 >=400 而 body 里没有 `ok` 时补上 `ok:false`。
        """
        resp = nxt()
        if not isinstance(resp.body, (dict, list)):
            resp.body = {"ok": True, "data": resp.body}
        elif isinstance(resp.body, dict) and resp.status >= 400 \
                and "ok" not in resp.body:
            resp.body = dict(resp.body, ok=False)
        return resp

    # ---------------- 只读：自描述 ----------------
    def h_meta(req):
        return {"ok": True, "gateway": "agent-gateway", "version": "0.1.0",
                "api_prefix": API_PREFIX,
                "endpoints": r.describe(),
                "rule_templates": [x.get("id") for x in _rules.load_rules()],
                "handbook": "docs/AGENT-ONBOARDING.md"}

    def h_health(req):
        """健康 + 总览。**匿名可读但只放三层无敏感数据**：

        - 计数（agents/subscriptions/messages 的规模）——排障必需，但不是身份；
        - 安全态势里**唯一**一条对外该说的：`operator_token_default`。

        为什么不整个 `security_posture()` 抛出来：里面有 `rate_limit` 额度表，
        那等于把「拿什么身份刷多少不会被拦」告诉未认证方。**该公开的公开，
        不该公开的别混在一起公开**——所以这里做投影，不是直接转述。
        """
        ov = gw.store.overview()
        sec = gw.security_posture()
        return {"ok": True, "time": time.time(),
                "overview": {
                    "agents": {"total": ov["agents"]["total"]},
                    "subscriptions": ov["subscriptions"],
                    "messages": {"total": ov["messages"]["total"]},
                    "security": {
                        "operator_token_default": sec["operator_token_default"],
                        "operator_token_advice": sec["operator_token_advice"],
                    },
                },
                "note": "规模与「是否仍在用默认令牌」；身份细节在 /api/v1/agents（要 operator）"}

    def h_rules(req):
        return {"ok": True, "rules": _rules.load_rules()}

    def h_security(req):
        return {"ok": True, "security": gw.security_posture()}

    def h_rules_dry(req):
        """预演：给一批注册请求，看会不会被放行（不写库）。"""
        body = req["body"] or {}
        reqs = body.get("agents") or []
        if not reqs:
            raise GatewayError("缺 agents 数组", code=422)
        # 预演也过一遍地址闸门：不然报告里看不出「这条地址真写会被 422」，
        # 预演就成了一张假承诺（预演说 allow，真写被拒 —— 最难查的那种不一致）。
        plan = gw.batch_plan(reqs, dry_run=True)
        # `rules` 一起带出来：不给的话，预演报告只说「会怎样」，不说「按哪几条
        # 规则算的」—— 同一个请求在别人的规则集下结论会变，没有这一点就复现不了。
        return {"ok": True,
                "plan": {"results": plan["plan"]["results"],
                         "summary": plan["summary"],
                         "rules": plan["plan"].get("rules") or []},
                "summary": plan["summary"]}

    # ---------------- 注册 ----------------
    def h_register(req):
        body = req["body"] or {}
        # `actor` 只由**已认证的主体**决定，不接受 body 传入 ——
        # 否则调用方可以自称任何身份，审计流水就成了一张自述表。
        return gw.register(body, actor=_actor(req))

    def h_register_batch(req):
        body = req["body"] or {}
        reqs = body.get("agents") or []
        if not reqs:
            raise GatewayError("缺 agents 数组", code=422)
        return gw.register_batch(reqs, actor=_actor(req),
                                 dry_run=bool(body.get("dry_run")),
                                 batch=body.get("batch"))

    def _acting_agent(req):
        """这次领单/结单**以谁的账**来做，以及**谁按的这个键**。

        返回 `(scope_agent, secret, audited_as, rejected)`。两个值刻意分开：

            scope_agent  `claimed_by` 记谁 —— "这张单是谁干的"
            audited_as   审计 actor 记谁 —— "谁按的这个键"

        上一版只返回一个，于是 `X-Actor: operator` 能改 `claimed_by` 的判据：
        agent 带一个头就能结掉别人手上的单（`force` 的判定看的是它为 None）。
        **一个字段同时承担两件事，迟早会有一处按错的理解接上。**

        两种来源，都要求「本人证据」，不接受自报：

        ① 认证主体本身就是 agent（最常见）；
        ② 主体是 operator/master，**但同时带了 agent 凭据**
           （`X-Agent-Id` + `X-Agent-Secret`）。原来这里是「验得过就按 agent 记账」，
           验不过就静默落回 operator → 于是 `force=True`，**代理面代结的口子
           被"写错密钥"打开了**。现在验不过一律拒（401），不落回。

        operator 单独来（没带 agent 凭据）时 `scope_agent=None` ——
        领单要拒（403），结单可以（但记 force + behalf 审计）。

        **「带了但验不过」是第三种情况**，不是前两种的任何一种：它既不是治理面，
        也没有身份。返回「查无此人」会让结单侧把 `force` 算成真，于是认不出的身份
        被静默记成「operator 代结」，而同一把错凭据在 `claim` 是 403、在 `finish` 是 200。
        所以这里直接 401 ——「认不出」就明说认不出，别替它找个身份。
        """
        p = req["ctx"].get("principal")
        aid = getattr(p, "agent_id", None)
        if aid:
            return aid, req["ctx"].get("secret"), getattr(p, "actor", f"agent:{aid}"), None
        h = req["headers"] or {}
        said = (h.get("X-Agent-Id") or "").strip()
        sec = h.get("X-Agent-Secret") or ""
        actor = _actor(req)
        if said or sec:
            if not (said and sec):
                return None, None, actor, (
                    "带了 X-Agent-Id 却没带 X-Agent-Secret（或反之）——"
                    "要么两把都带，要么都不带：半把钥匙没法验，"
                    "而「验不过就当 operator」正是上一版的口子。")
            stored = gw.store.get_secret_hash(said)
            if not stored or not _auth.verify_secret(sec, stored):
                return None, None, actor, "X-Agent-Secret 与 X-Agent-Id 不匹配"
            return said, sec, f"agent:{said}", None
        return None, None, actor, None

    # ---------------- 工单池（Issue #45） ----------------
    def h_work_create(req):
        return gw.work_create(req["body"] or {}, actor=_actor(req),
                              auditor=_actor(req))

    def h_work_list(req):
        q = req["query"]
        handoff = q.get("handoff")
        if handoff is not None:
            # 空串**不是** false：`?handoff=` 与 `?handoff=0` 看着像一回事，
            # 但前者是「这个筛选没给值」。上一版把空串当 false，
            # 于是 `?handoff=1` 之外的所有写法都在筛「人的单」——
            # 而调用方以为自己筛的是「托管单」。这里只认显式的真假值。
            raw = str(handoff).strip().lower()
            if raw in ("", "all", "any"):
                handoff = None
            else:
                handoff = raw not in ("0", "false", "no", "off")
        return gw.work_list(state=q.get("state"), project=q.get("project"),
                            holder=q.get("holder"), handoff=handoff,
                            limit=_int_q(q, "limit", 200))

    def h_work_get(req):
        # payload 是任务内容，默认不出。要看要显式 `?include=payload`，
        # 且**落一条审计** —— 「有人翻了这张单的内容」这件事本身要留下痕迹。
        q = req["query"]
        want = str(q.get("include") or "").strip().lower()
        allow = ("payload", "result") if want in ("payload", "result", "all") else ()
        if allow:
            gw.store.audit(_actor(req), "work.read.payload",
                           req["params"]["work_id"], {"include": want})
        return gw.work_get(req["params"]["work_id"], allow=allow)

    def h_work_claim(req):
        # 身份取自**认证主体**（或验得过的 agent 凭据），不取 body：
        # `claimed_by` 要是自报的，两个人可以同时声称自己是同一个 agent，
        # 原子性就白做了。
        aid, sec, audited, deny = _acting_agent(req)
        if deny:
            raise GatewayError(deny, code=401,
                               extra={"hint": "agent 凭据要么两把都带且验得过，"
                                              "要么就只带 operator 钥匙"})
        if not aid:
            raise GatewayError(
                "领单要 agent 身份（注册时签发的那把 ak_）",
                code=403,
                extra={"hint": ("operator 钥匙代表治理方，不代表某个干活的人；"
                                "租约、回收、审计都按『谁拿着』算账，代领会让每一笔账"
                                "都对不上人。两条正当做法：① 只带自己的 ak_"
                                "（X-Agent-Id + X-Agent-Secret）② 两把钥匙都带 —— "
                                "验得过的那把 agent 凭据说了算。")})
        return gw.work_claim(aid, req["body"] or {}, actor=audited, secret=sec)

    def h_work_finish(req):
        aid, sec, audited, deny = _acting_agent(req)
        if deny:
            raise GatewayError(deny, code=401,
                               extra={"hint": "验不过的凭据不许落回治理面代结"})
        # `force` **只**由「这次有没有 agent 身份」决定，不由 `actor` 决定 ——
        # 后者是客户端能自报的（`X-Actor` 头），拿它当权限判据等于没判。
        return gw.work_finish(req["params"]["work_id"], req["body"] or {},
                              scope_agent=aid, auditor=audited,
                              force=aid is None, secret=sec)

    def h_work_renew(req):
        aid, sec, audited, deny = _acting_agent(req)
        if deny:
            raise GatewayError(deny, code=401,
                               extra={"hint": "验不过的凭据不许落回治理面"})
        return gw.work_renew(req["params"]["work_id"], req["body"] or {},
                             scope_agent=aid, force=aid is None,
                             auditor=audited, secret=sec)

    def h_work_handoff(req):
        body = req["body"] or {}
        return gw.work_handoff(req["params"]["work_id"],
                               on=bool(body.get("handoff", True)),
                               actor=_actor(req))

    def h_work_cancel(req):
        body = req["body"] or {}
        return gw.work_cancel(req["params"]["work_id"],
                             reason=body.get("reason", ""), actor=_actor(req))

    def h_work_stats(req):
        return gw.work_stats()

    def h_work_reclaim(req):
        return gw.work_reclaim(actor=_actor(req))

    def h_work_dir(req):
        """`GET /work` 顺带回答「文档在哪、哪个路由名是真的」。

        后者是被 Issue #45 逼出来的：两份文档指向的路由名在本仓并不存在
        （`POST /agents/{id}/subscriptions` 实际是 **PUT**；改托管是
        `/work/{id}/handoff` 而不是再 POST 一次 `/work`）。对接方照文档写会撞
        405 或把「改单」当成「建单」。所以这里把**真实注册的路由**投影出来 ——
        而且 `router` 是 `_endpoints()` 的同一个来源，不是另抄一份。
        """
        q = req["query"]
        handoff = q.get("handoff")
        if handoff is not None:
            raw = str(handoff).strip().lower()
            # 空串 / all **不是** false：`?handoff=` 是「这个筛选没给值」。
            # 上一版把空串当 false，于是除了 `handoff=1` 之外的写法都在筛
            # 「人的单」，而调用方以为自己筛的是「托管单」。
            handoff = (None if raw in ("", "all", "any")
                       else raw not in ("0", "false", "no", "off"))
        rows = gw.store.list_work(
            state=(q.get("state") or None), project=(q.get("project") or None),
            holder=(q.get("holder") or None), handoff=handoff,
            limit=_int_q(q, "limit", 50))
        return {
            "ok": True,
            "count": len(rows),
            "work": [gw.store._project_work(i) for i in rows],
            "stats": gw.store.work_stats(),
            "docs": {
                "protocol": "docs/WORK-POOL.md",
                "create": "POST /api/v1/work  {title,priority,payload,handoff,"
                          "lease_sec,max_attempts}",
                "handoff": "POST /api/v1/work/{id}/handoff  {\"handoff\": true}",
                "subscribe": "PUT /api/v1/agents/{agent_id}/subscriptions"
                             "（**PUT，不是 POST**）",
                "meta": "GET /api/v1/meta  —— 机器可读的全量路由表",
                "note": "路由以本节与 /meta 为准；文档里写的名字若在本仓不存在，"
                        "就是文档错了，不是路由错了。",
            },
        }

    # ---------------- 生命周期 ----------------
    def h_list_agents(req):
        q = req["query"]
        return gw.list_agents(state=q.get("state"), tenant=q.get("tenant"),
                              batch=q.get("batch"), project=q.get("project"),
                              limit=_int_q(q, "limit", 1000))

    def h_get_agent(req):
        return gw.get_agent(req["params"]["agent_id"])

    def h_activate(req):
        return gw.activate(req["params"]["agent_id"], actor=_actor(req),
                           secret=req["ctx"].get("secret"))

    def h_rotate(req):
        return gw.rotate_secret(req["params"]["agent_id"], actor=_actor(req))

    def h_revoke(req):
        body = req["body"] or {}
        return gw.revoke_secret(req["params"]["agent_id"],
                                reason=body.get("reason", ""), actor=_actor(req))

    def h_suspend(req):
        body = req["body"] or {}
        return gw.suspend(req["params"]["agent_id"], reason=body.get("reason", ""),
                          actor=_actor(req), secret=req["ctx"].get("secret"))

    def h_retire(req):
        body = req["body"] or {}
        return gw.retire(req["params"]["agent_id"], reason=body.get("reason", ""),
                         actor=_actor(req), secret=req["ctx"].get("secret"))

    # ---------------- 订阅 ----------------
    def h_subscribe(req):
        body = req["body"] or {}
        return gw.subscribe(req["params"]["agent_id"],
                            body.get("event_type") or "*",
                            body.get("match") or {},
                            secret=req["ctx"].get("secret"), actor=_actor(req))

    def h_unsubscribe(req):
        q = req["query"]
        return gw.unsubscribe(req["params"]["agent_id"], q.get("event_type"),
                              secret=req["ctx"].get("secret"), actor=_actor(req))

    def h_subscriptions(req):
        return gw.list_subscriptions(req["query"].get("agent_id"))

    # ---------------- 触发 + 消息 ----------------
    def h_trigger(req):
        body = req["body"] or {}
        et = body.get("event_type")
        if not et:
            raise GatewayError("缺 event_type", code=422)
        return gw.trigger(et, body.get("payload") or {}, actor=_actor(req))

    def h_pull(req):
        q = req["query"]
        return gw.pull(req["params"]["agent_id"],
                       limit=_int_q(q, "limit", 50),
                       secret=req["ctx"].get("secret"),
                       principal=req["ctx"].get("principal"))

    def h_ack(req):
        body = req["body"] or {}
        return gw.ack(req["params"]["agent_id"], req["params"]["msg_id"],
                      ok=body.get("ok", True), note=body.get("note", ""),
                      secret=req["ctx"].get("secret"), actor=_actor(req),
                      principal=req["ctx"].get("principal"))

    def h_messages(req):
        q = req["query"]
        return gw.messages(q.get("agent_id"), q.get("status"),
                           _int_q(q, "limit", 100))

    def h_audit(req):
        q = req["query"]
        return gw.audit_tail(_int_q(q, "limit", 50), q.get("action"))

    def h_audit_verify(req):
        # 审计链自检：**结果进响应**，不只是拒绝时用。
        # 「append-only」如果是靠约定，那就等于没有；这里给可验证的形态。
        return {"ok": True, "audit_chain": gw.store.audit_verify()}

    def h_maintenance(req):
        q = req["query"]
        keep = _int_q(q, "nonce_keep_sec", _auth.window() * 2)
        return gw.maintenance(nonce_keep_sec=keep, actor=_actor(req))

    # ---------------- 模式开关（Issue #37） ----------------
    def h_mode(req):
        return gw.mode_status()

    def h_mode_set(req):
        body = req["body"] or {}
        m = body.get("mode") or req["query"].get("mode")
        if not m:
            raise GatewayError("缺 mode（auto/manual/off）", code=422,
                               extra={"modes": list(_mode.MODES)})
        return gw.mode_switch(m, actor=_actor(req),
                              reason=body.get("reason", ""))

    def h_mode_probe(req):
        return gw.mode_probe(actor=_actor(req))

    def h_mode_reset(req):
        return gw.mode_reset(actor=_actor(req))

    # ---------------- 挂路由 ----------------
    # `level` = 要谁的钥匙：
    #   anonymous 谁都能调（**只剩自描述与健康探针**）
    #   agent_or_operator / operator_or_self  agent 只能动自己，operator 不受限
    #   operator  治理方：注册表全景 / 事件触发 / 审计 / 轮换
    #
    # 只读不等于公开：注册表、订阅、消息体、审计全是**别的 agent 的身份与内容**，
    # 读到就等于拿到一份「谁在这个系统里、在聊什么」的地图。这是 Issue #34
    # 「权限能造成大麻烦」最直接的一处，所以它们全部 ≥ operator。
    _anon(f"{API_PREFIX}/meta", h_meta,
          "接口自描述（对接方先看这个；不含任何运行态数据）")
    _anon(f"{API_PREFIX}/health", h_health,
          "健康与总览（无敏感数据；含是否仍在用默认令牌）")

    # 治理面
    _gated(f"{API_PREFIX}/rules", h_rules, "准入规则模板（谁被免审、谁要人工）",
           "operator", method="get")
    _gated(f"{API_PREFIX}/rules/dry-run", h_rules_dry,
           "批量注册预演（不写库；会暴露注册表规模）", "operator")
    _gated(f"{API_PREFIX}/agents", h_list_agents, "agent 列表（注册表全景）",
           "operator", method="get")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}", h_get_agent,
           "单个 agent 详情（含订阅）", "operator_or_self", method="get")
    _gated(f"{API_PREFIX}/subscriptions", h_subscriptions, "订阅列表",
           "operator", method="get")
    _gated(f"{API_PREFIX}/messages", h_messages,
           "消息列表（他人消息体也在内 → 治理面）", "operator", method="get")
    _gated(f"{API_PREFIX}/audit", h_audit,
           "审计流水（append-only；含被拒记录）", "operator", method="get")
    _gated(f"{API_PREFIX}/audit/verify", h_audit_verify,
           "校验审计哈希链（返回断在第几行；老库未链上的行会如实报）",
           "operator", method="get")
    _gated(f"{API_PREFIX}/maintenance", h_maintenance,
           "运维清理（过期 nonce；窗口外的 nonce 本来就过不了校验）",
           "operator")
    # 模式开关：**读要 operator**（它暴露「自动派单开没开」，属于治理态势），
    # 切更要 operator（这是能「让机器停下来」的旋钮，比停一个 agent 影响大）。
    _gated(f"{API_PREFIX}/mode", h_mode,
           "当前模式（auto/manual/off）+ 降级状态 + 执行臂探针", "operator",
           method="get")
    _gated(f"{API_PREFIX}/mode", h_mode_set, "切模式（auto/manual/off）",
           "operator")
    _gated(f"{API_PREFIX}/mode/probe", h_mode_probe,
           "体检一次执行臂（auto 下跌到阈值会当场降级）", "operator")
    _gated(f"{API_PREFIX}/mode/reset", h_mode_reset,
           "清失败计数（不清模式；恢复 auto 用 POST /mode）", "operator")
    _gated(f"{API_PREFIX}/security", h_security,
           "安全态势（凭据存储形态 / 令牌是否默认 / 限流额度）",
           "operator", method="get")
    _gated(f"{API_PREFIX}/agents", h_register,
           "注册一个 agent（按规则准入，返回凭据）", "operator")
    _gated(f"{API_PREFIX}/agents/batch", h_register_batch,
           "批量注册（500 个 agent 主入口，支持 dry_run 预演）", "operator")
    _gated(f"{API_PREFIX}/events", h_trigger,
           "触发事件 → 按订阅扇出消息（事件源，要 operator 钥匙）", "operator")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/rotate", h_rotate,
           "轮换凭据（旧密钥当场失效）", "operator")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/revoke", h_revoke,
           "吊销凭据（不删身份；失窃后第一步）", "operator")

    # 接入面（agent 自己 / operator）
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/activate", h_activate,
           "激活（pending→active）", "agent_or_operator")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/suspend", h_suspend, "暂停",
           "agent_or_operator")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/retire", h_retire,
           "退役（终态，清理订阅）", "agent_or_operator")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/subscriptions", h_subscribe,
           "新增/覆盖订阅", "agent_or_operator")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/subscriptions", h_unsubscribe,
           "删除订阅（可带 event_type）", "agent_or_operator", method="delete")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/messages", h_pull,
           "拉取待投消息（只能拉自己的）", "agent_or_operator", method="get")
    _gated(f"{API_PREFIX}/agents/{{agent_id}}/messages/{{msg_id}}/ack", h_ack,
           "确认消息（只能确认自己的）", "agent_or_operator")

    # ---------------- 工单池（Issue #45：外部调度方按同一套协议领活） ----------------
    # 读要 operator：池子里的标题/项目本身就是「谁在做什么」的地图（与 §6 同判据）。
    # 领/结要 agent：**干活的人是 agent，不是治理方** —— 租约、回收、审计都按
    # 「谁拿着」算账，代领会让每一笔账都对不上人。
    _gated(f"{API_PREFIX}/work", h_work_create,
           "建单（往池子里放活；默认不托管给人，handoff=true 才让 AI 领）",
           "operator")
    # 目录：`GET /work`。只注册**一次** —— 上一版这里先挂了 `h_work_list`
    # 又挂了 `h_work_dir`，两条 `GET /work` 同时存在，路由器线性先匹配先返回，
    # 于是 `?handoff=1` 这些筛选条件被**静默丢弃**（落到目录那条上）。
    # 这就是本仓 §9 那类「注册成功 ≠ 会被命中」：`--endpoints` 里两条都在，
    # 调起来只有一条生效，而且不报错。
    # 现在合成一条：既给目录，也给「文档名字 ↔ 真实路由」。
    _gated(f"{API_PREFIX}/work", h_work_dir,
           "工单池目录（按优先级降序；支持 state/handoff/holder/project/limit；"
           "**不含 payload**）+ 真实路由名",
           "operator", method="get")
    _gated(f"{API_PREFIX}/work/stats", h_work_stats,
           "接单池概况（积压/在做/托管存量）", "operator", method="get")
    _gated(f"{API_PREFIX}/work/reclaim", h_work_reclaim,
           "回收租约到期的单（占坑不干活自动回池；超次数判 failed）",
           "operator")
    _gated(f"{API_PREFIX}/work/claim", h_work_claim,
           "领一张单（原子；默认只领显式托管单；一次一张不瞬发）",
           "agent_or_operator")
    _gated(f"{API_PREFIX}/work/{{work_id}}", h_work_get,
           "单张工单详情（payload 默认不给；?include=payload 要 operator 且落审计）",
           "operator", method="get")
    _gated(f"{API_PREFIX}/work/{{work_id}}/finish", h_work_finish,
           "回传结果（只有持有人能结；治理面代结会记 force）",
           "agent_or_operator")
    _gated(f"{API_PREFIX}/work/{{work_id}}/renew", h_work_renew,
           "续租（心跳；干得比租约长必须续，否则单子会被回收给别人）",
           "agent_or_operator")
    _gated(f"{API_PREFIX}/work/{{work_id}}/handoff", h_work_handoff,
           "托管/收回托管（决定 AI 能不能领这张单）", "operator")
    _gated(f"{API_PREFIX}/work/{{work_id}}/cancel", h_work_cancel,
           "取消（终态；已结的单不能再取消）", "operator")

    r.shadow_report = _shadow_check(r)
    return r, gw


def _shadow_check(router):
    """**路由影子自检**：给每条路由喂一条假路径，看是不是它自己接住。

    Router 是线性先匹配先返回，路径里写错一个字符（`work/stats` 与
    `work/{work_id}` 这种）不会有任何报错 —— 只是**新路由永远不被命中**，
    而请求悄悄落到邻居身上。这一轮真的踩到了：`/work/stats` 被
    `/work/{work_id}` 遮住，于是「看积压」变成「查一张叫 stats 的单」→ 404。

    这类错误的形状很难看：接口在 `--endpoints` 里**列得出来**（注册成功了），
    真调却 404 或落到别人身上。所以判据不能用「注册成功」，
    只能用「**同一个 method + 同一条路径，先撞到的是它自己**」。
    """
    import re as _re
    bad = []
    for r in router._routes:
        probe = _re.sub(r"\{\w+\}", "x", r.path)
        hit, _params = router._find(r.method, probe)
        if hit is None:
            bad.append({"method": r.method, "path": r.path,
                        "problem": "注册了但匹配不上自己的路径"})
        elif hit is not r:
            bad.append({"method": r.method, "path": r.path,
                        "problem": f"被 {hit.method} {hit.path} 遮住"}
                       | {"shadowed_by": f"{hit.method} {hit.path}"})
    return bad
