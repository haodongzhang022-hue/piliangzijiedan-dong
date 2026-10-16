# -*- coding: utf-8 -*-
"""Agent 网关 · API 装配（路由表 + 中间件 + 版本前缀）。

把 `handlers.Gateway` 的业务挂成 HTTP 接口。所有接口走 `/api/v1/` 前缀——
版本前缀是给「500 个 agent 各自在不同时间对接」准备的地基：将来变更协议
可以并行开 `/api/v2/`，不用把所有客户端拉齐。

## 中间件链（顺序即执行序）

    1. request_id    给每个请求打 id（日志/审计可追）
    2. auth          写操作校验 agent 凭据（X-Agent-Id / X-Agent-Secret）
    3. error_shape   统一错误 JSON 形状（不让异常裸奔成 HTML）

## 接口清单见 `router.describe()` 与 `docs/AGENT-ONBOARDING.md`
"""
import json
import os
import time
import uuid

from . import auth as _auth
from . import rules as _rules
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
        # 兼容旧字段：业务层（handlers）过去用 ctx["agent_id"]/["secret"]，
        # 这里只在「agent 身份」时才填，别把 operator 的令牌当 agent 密钥递下去。
        if p.cred_kind == "agent":
            req["ctx"]["agent_id"] = p.agent_id
            req["ctx"]["secret"] = p.secret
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
        plan = _rules.batch_plan(reqs, gw.ruleset,
                                 existing=gw.store.list_agents(limit=100000))
        return {"ok": True, "plan": plan, "summary": plan["summary"]}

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

    # ---------------- 生命周期 ----------------
    def h_list_agents(req):
        q = req["query"]
        return gw.list_agents(state=q.get("state"), tenant=q.get("tenant"),
                              batch=q.get("batch"), project=q.get("project"),
                              limit=int(q.get("limit") or 1000))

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
                       limit=int(q.get("limit") or 50),
                       secret=req["ctx"].get("secret"))

    def h_ack(req):
        body = req["body"] or {}
        return gw.ack(req["params"]["agent_id"], req["params"]["msg_id"],
                      ok=body.get("ok", True), note=body.get("note", ""),
                      secret=req["ctx"].get("secret"), actor=_actor(req))

    def h_messages(req):
        q = req["query"]
        return gw.messages(q.get("agent_id"), q.get("status"),
                           int(q.get("limit") or 100))

    def h_audit(req):
        q = req["query"]
        return gw.audit_tail(int(q.get("limit") or 50), q.get("action"))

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

    return r, gw
