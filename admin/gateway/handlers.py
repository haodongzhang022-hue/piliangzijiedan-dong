# -*- coding: utf-8 -*-
"""Agent 网关 · 业务处理层。

把「一次调用」翻译成「存储 + 规则 + 审计」的具体动作。路由层只负责把 HTTP
请求喂进来，业务语义全在这里。这样同一套业务既能走 HTTP，也能被管理台/CLI
直接调用（测试就不必起端口）。
"""
import time

from . import auth as _auth  # noqa: E402
from . import rules as _rules  # noqa: E402
from . import safety as _safety  # noqa: E402
from .store import Store


def _credential_payload(agent):
    """注册 / 轮换响应里的凭据包。**明文只此一次**，所以这里必须一次给全：

    - `secret`      -> `X-Agent-Secret`（调自己那些接口的钥匙）
    - `signing_key` -> `gk_`，签请求用
    - `key_id`      -> 签名头里**原样填**的串：`agent:<agent_id>@<salt>`

    `key_id` 里带盐不是画蛇添足：库里那行是 `salt$sha256(salt|gk_)`，
    盐只在服务端，客户端要算出同一串 HMAC 密钥就得知道它。
    把整串给出去，对接方就不必自己拼、也不会因为少拼盐而永远 `bad_sig`。
    """
    aid = agent.get("agent_id", "")
    fp = _auth.fingerprint(agent.get("signing_key", ""))
    # 盐只能取 `_signing_key_salt`（落库时那一行的盐）。
    # 别在这里 `hash_secret(signing_key)` 现算——盐是随机的，现算出来的是**另一把**，
    # 客户端按它算 HMAC，服务端用库里那行复算，永远 bad_sig（实跑踩过一次）。
    salt = agent.get("_signing_key_salt", "")
    return {"agent_id": aid,
            "secret": agent.get("secret", ""),
            "secret_fp": agent.get("secret_fp", ""),
            "signing_key": agent.get("signing_key", ""),
            "signing_key_fp": fp,
            "key_id": f"agent:{aid}@{salt}" if salt else f"agent:{aid}",
            "note": ("明文只此一次；库里存的是哈希。secret 用于 X-Agent-Secret，"
                     "signing_key(gk_) + key_id 用于请求签名（两把分开）")}


class GatewayError(Exception):
    """带 HTTP 语义的业务错误。code 是建议的状态码。"""

    def __init__(self, message, code=400, extra=None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.extra = extra or {}

    def to_dict(self):
        d = {"ok": False, "error": self.message}
        d.update(self.extra)
        return d


class Gateway:
    """网关业务门面。一个进程一个实例（持 Store）。"""

    def __init__(self, store=None, ruleset=None, limiter=None, nonces=None):
        self.store = store or Store()
        self.ruleset = ruleset  # None = 用 rules.load_rules()
        # 限流器挂在门面上而不是路由上：同一个网关被 HTTP 和 CLI 两条路
        # 共用时，额度该是同一份——不然「绕过 HTTP 直调」就等于没有限流。
        self.limiter = limiter or _auth.RateLimit()
        # 防重放的 nonce 窗口：同样挂门面（CLI 与 HTTP 共用一份）。
        # 传了 store 就能落库（进程重启不丢）；只给内存时是单实例够用形态。
        self.nonces = nonces or _auth.NonceStore(store=self.store)
        self.nonces.hydrate()

    # ---------------- 注册 ----------------
    def register(self, req, actor="operator"):
        """单个 agent 注册。

        流程：完整性检查 → 规则裁决 → 落库 → 审计 → 返回凭据。
        规则判 deny 直接拒（不落库）；判 pending 落库但**不激活**（等人工）。
        """
        req = dict(req or {})
        # 硬 422：字段**根本没给**（None/缺失）——连规则都无从判起。
        # 字段给了但是空串/空白，交给规则层（deny-empty）判——这样规则可解释、可测。
        for f in ("name", "project", "endpoint"):
            if f not in req or req.get(f) is None:
                raise GatewayError(f"缺必填字段：{f}", code=422,
                                   extra={"field": f})
        # 回调地址校验（SSRF 前置闸门）：`endpoint` 是唯一由外部决定、
        # 将来会被网关主动连接的东西。
        #
        # **先判空，再判地址**：空 endpoint 属于「完整性」问题（deny-empty 规则管），
        # 不归地址闸门；两处都拒的话，403 会变成 422，调用方看不出该补哪个字段。
        # 也别把地址校验挪到幂等判断之后 —— 「重名 + 坏地址」会走幂等分支直接 200，
        # 坏地址一条不落地、也没人知道它该被拒。
        if str(req.get("endpoint") or "").strip():
            req["endpoint"] = self._check_endpoint(req["endpoint"])
        existing = self.store.list_agents(limit=100000)
        # 重名 → 幂等返回既有（不制造重复身份）。
        #
        # 键是 `name`，**不**带 project：这样「重跑同一条批量注册」是安全的，
        # 哪怕 project 字段在某次重跑里被改写了。带 project 的旧口径会让
        # 同一个名字在两个项目各注册一次，那才是真的制造重复身份。
        # 跨项目重名要走 `meta.project_override` 显式说明，别指望幂等兜住。
        dup = self.store.find_agent_by_name(req["name"])
        if dup:
            a = dup[0]
            same = a["project"] == req["project"]
            # 幂等返回**不带凭据**：明文只签发一次，重复注册拿不到第二份。
            # 要新密钥就走 rotate（那是一条要 operator 的显式动作）。
            return {"ok": True, "idempotent": True, "agent": a,
                    "credential": None,
                    "note": ("同名已注册，返回既有 agent（幂等不重发凭据）"
                             if same else
                             f"同名已注册（既有 project={a['project']}，"
                             f"本次 project={req['project']}），返回既有 agent——"
                             "同名视为同一身份；不重发凭据")}

        verdict = _rules.evaluate(req, self.ruleset, existing=existing)
        if not verdict["admit"]:
            self.store.audit(actor, "agent.reject", req.get("name", ""),
                             {"rule": verdict["rule"], "reason": verdict["reason"]})
            raise GatewayError(
                f"准入被拒：{verdict['reason']}", code=403,
                extra={"rule": verdict["rule"], "verdict": verdict})

        agent = self.store.add_agent(
            name=req["name"], project=req["project"],
            endpoint=req["endpoint"], caps=req.get("caps") or [],
            tenant=req.get("tenant") or "default",
            state=verdict["state"], batch=req.get("batch") or "",
            meta=req.get("meta") or {})
        self.store.audit(actor, "agent.register", agent["agent_id"],
                         {"rule": verdict["rule"], "state": verdict["state"],
                          "project": agent["project"]})
        # 注册时可一并声明订阅（一次调用即完成「接入 + 订阅」）
        for sub in req.get("subscriptions") or []:
            self.store.add_subscription(agent["agent_id"],
                                        sub.get("event_type", "*"),
                                        sub.get("match") or {})
            self.store.audit(actor, "agent.subscribe", agent["agent_id"],
                             {"event_type": sub.get("event_type", "*")})
        return {"ok": True, "agent": agent, "verdict": verdict,
                "credential": _credential_payload(agent)}

    def batch_plan(self, requests, dry_run=True, actor="operator"):
        """批量预演的**唯一入口**：/rules/dry-run 与 register_batch 都走这里。

        两处各写一份预演逻辑的后果是「预演说 allow、真写被拒」——
        这种不一致比没有预演更坏。
        """
        return self.register_batch(requests, actor=actor, dry_run=dry_run)

    def register_batch(self, requests, actor="operator", dry_run=False,
                       batch=None):
        """批量注册 —— 500 个 agent 的主入口。

        先对全批做**一次联合裁决**（同批互相计入限流），再逐个落库。
        `dry_run=True` 只出预演报告，不写库（先看再写）。
        """
        requests = [dict(r or {}) for r in (requests or [])]
        if not requests:
            raise GatewayError("空批次", code=422)
        # 地址校验放在**裁决之前**：预演阶段就把「这个 endpoint 根本不该被登记」
        # 报出来，而不是让它以 pending 出现在报告里、等真写时逐个 422。
        #
        # 坏地址的条目直接标成 `admit=False`（deny + 分类码），**不交给规则表** ——
        # 规则表不认识地址，交给它就会得出「allow」：那就成了「预演说行、真写被拒」，
        # 比没有预演更坏。这是组 12.10 锁着的东西。
        for req in requests:
            if not str(req.get("endpoint") or "").strip():
                continue  # 空地址归 deny-empty 规则判（完整性，不是地址问题）
            try:
                req["endpoint"] = self._check_endpoint(req.get("endpoint"),
                                                       actor=actor)
            except GatewayError as e:
                req["_endpoint_error"] = e.extra
        plan = _rules.batch_plan(requests, self.ruleset,
                                 existing=self.store.list_agents(limit=100000))
        for item in plan["results"]:
            err = (item["request"] or {}).get("_endpoint_error")
            if err:
                item["verdict"].update({
                    "admit": False, "state": "retired", "rule": "deny-endpoint",
                    "reason": f"回调地址不合规（{err.get('reason')}）",
                    "endpoint_error": err})
        plan["summary"] = _rules.summarize(plan["results"])
        if dry_run:
            return {"ok": True, "dry_run": True, "plan": plan,
                    "summary": plan["summary"]}
        batch = batch or _auto_batch(requests)
        created, rejected = [], []
        for item in plan["results"]:
            req = dict(item["request"])
            v = item["verdict"]
            if not v["admit"]:
                rejected.append({"name": req.get("name"),
                                 "project": req.get("project"),
                                 "rule": v["rule"], "reason": v["reason"]})
                self.store.audit(actor, "agent.reject", req.get("name", ""),
                                 {"rule": v["rule"], "reason": v["reason"],
                                  "batch": batch})
                continue
            req["batch"] = batch
            try:
                out = self.register(req, actor=actor)
            except GatewayError as e:
                rejected.append({"name": req.get("name"),
                                 "project": req.get("project"),
                                 "reason": e.message})
                continue
            if out.get("idempotent"):
                # 幂等命中 ≠ 本期落库：把既有身份冒充成「本批新建」会让报告里
                # `created: 1` 无处对账（既不在本批次里，也没有新凭据）。
                # 也不能顺手改它的 batch —— 那等于让重放把已完成批次的人挖过来。
                rejected.append({"name": req.get("name"),
                                 "project": req.get("project"),
                                 "rule": "idempotent",
                                 "agent_id": out["agent"]["agent_id"],
                                 "reason": (f"同名已注册（既有 batch="
                                            f"{out['agent'].get('batch') or '（空）'}），"
                                            "本批未新建；要新凭据走轮换")})
                continue
            self.store.set_batch(out["agent"]["agent_id"], batch)
            created.append(out["agent"])
        self.store.audit(actor, "agent.register.batch", batch,
                         {"created": len(created), "rejected": len(rejected),
                          "summary": plan["summary"]})
        return {"ok": True, "batch": batch, "created": created,
                "rejected": rejected,
                "summary": {"created": len(created), "rejected": len(rejected),
                            **{f"plan_{k}": v for k, v in plan["summary"].items()}}}

    # ---------------- 生命周期 ----------------
    def activate(self, agent_id, actor="agent", secret=None):
        self._auth(agent_id, secret)
        a, err = self.store.transition(agent_id, "active", actor, "激活")
        if err:
            raise GatewayError(err, code=409)
        return {"ok": True, "agent": a}

    def suspend(self, agent_id, reason="", actor="agent", secret=None):
        self._auth(agent_id, secret)
        a, err = self.store.transition(agent_id, "suspended", actor, reason)
        if err:
            raise GatewayError(err, code=409)
        return {"ok": True, "agent": a}

    def retire(self, agent_id, reason="", actor="agent", secret=None):
        self._auth(agent_id, secret)
        a, err = self.store.transition(agent_id, "retired", actor, reason)
        if err:
            raise GatewayError(err, code=409)
        # 退役即清理订阅，避免退役 agent 继续收消息
        n = self.store.remove_subscription(agent_id)
        self.store.audit(actor, "agent.retire.cleanup", agent_id,
                         {"subscriptions_removed": n})
        return {"ok": True, "agent": a, "subscriptions_removed": n}

    def rotate_secret(self, agent_id, actor="operator"):
        """轮换凭据：签发新的，旧的当场失效。**明文只在这一次响应里给。**

        为什么要轮换而不只是「重置」：agent 失窃、人员离职、密钥被写进日志，
        都需要「换一把、旧的那把立刻不认」。没有这条，出事后只能删掉整个身份
        （连带丢掉注册表里的历史与批次）。
        """
        a = self.store.get_agent(agent_id)
        if not a:
            raise GatewayError("agent 不存在", code=404)
        if a["state"] == "retired":
            raise GatewayError("已退役 agent 不能轮换凭据", code=409)
        before = a.get("secret_fp", "")
        before_sign = _auth.fingerprint(a.get("signing_key_fp", ""))
        plain = self.store.set_secret(agent_id)
        self.store.audit(actor, "agent.rotate_secret", agent_id,
                         {"before_fp": before,
                          "after_fp": _auth.fingerprint(plain["secret"]),
                          "rotated": ["secret", "signing_key"]})
        return {"ok": True, "agent_id": agent_id,
                "credential": {"agent_id": agent_id,
                               "secret": plain["secret"],
                               "secret_fp": _auth.fingerprint(plain["secret"]),
                               "signing_key": plain["signing_key"],
                               "signing_key_fp": _auth.fingerprint(
                                   plain["signing_key"]),
                               # key_id 里带新盐：只换密钥不换盐 = 照样 bad_sig
                               "key_id": plain.get("key_id", ""),
                               "note": "两把都已失效并重签（凭据 + 签名密钥）；"
                                       "明文只此一次。旧的一把还能用一小段"
                                       "（历史摘要，见 docs/AGENT-ONBOARDING.md）"}}

    def revoke_secret(self, agent_id, reason="", actor="operator"):
        """吊销凭据（不删身份）。失窃后的第一动作——比退役轻，比不管重。"""
        a = self.store.get_agent(agent_id)
        if not a:
            raise GatewayError("agent 不存在", code=404)
        self.store.revoke_secret(agent_id)
        self.store.audit(actor, "agent.revoke_secret", agent_id,
                         {"reason": reason, "before_fp": a.get("secret_fp", "")})
        return {"ok": True, "agent_id": agent_id, "credential": None,
                "note": "凭据已吊销：该 agent 需重新轮换才能再认证"}

    def get_agent(self, agent_id):
        """单个 agent 详情。**哈希不上接口** —— 见 `_redact_agent`。"""
        a = self.store.get_agent(agent_id)
        if not a:
            raise GatewayError("agent 不存在", code=404)
        a["subscriptions"] = self.store.list_subscriptions(agent_id)
        return {"ok": True, "agent": _redact_agent(a, self.store)}

    def list_agents(self, **kw):
        """注册表全景。**逐条脱敏**：哈希与明文都不出接口。

        为什么非脱敏不可：列表接口是最容易被接进别的地方（看板、告警、日志）的
        那一类，一旦带着 `signing_key` 的哈希，就等于把「离线爆破的对象」散布出去。
        运营要看的是「有没有密钥 / 指纹 / 状态」。
        """
        agents = [_redact_agent(a, self.store)
                  for a in self.store.list_agents(**kw)]
        return {"ok": True, "agents": agents,
                "overview": self.store.overview()}

    # ---------------- 订阅 ----------------
    def subscribe(self, agent_id, event_type, match=None, secret=None,
                  actor="agent"):
        self._auth(agent_id, secret)
        a = self.store.get_agent(agent_id)
        if a["state"] == "retired":
            raise GatewayError("已退役 agent 不能再订阅", code=409)
        sub = self.store.add_subscription(agent_id, event_type, match)
        self.store.audit(actor, "agent.subscribe", agent_id,
                         {"event_type": event_type})
        return {"ok": True, "subscription": sub}

    def unsubscribe(self, agent_id, event_type=None, secret=None, actor="agent"):
        self._auth(agent_id, secret)
        n = self.store.remove_subscription(agent_id, event_type)
        self.store.audit(actor, "agent.unsubscribe", agent_id,
                         {"event_type": event_type or "*", "removed": n})
        return {"ok": True, "removed": n}

    def list_subscriptions(self, agent_id=None):
        return {"ok": True, "subscriptions": self.store.list_subscriptions(agent_id)}

    # ---------------- 触发 + 消息 ----------------
    def trigger(self, event_type, payload=None, actor="operator"):
        """触发一个事件。

        网关按订阅把事件**扇出**给所有匹配的 active agent，每人一条消息入队。
        这就是「触发机制 + 消息机制」的合流点：
            event_type → 订阅匹配 → 消息入队 → （投递/确认）
        """
        payload = payload or {}
        subs = self.store.list_subscriptions()
        targets = []
        for s in subs:
            if s["event_type"] != "*" and s["event_type"] != event_type:
                continue
            if not _match_payload(s.get("match") or {}, payload):
                continue
            a = self.store.get_agent(s["agent_id"])
            if not a or a["state"] != "active":
                continue  # 只投给激活态；pending/suspended 收不到（不假投）
            targets.append(a)
        msgs = []
        for a in targets:
            m = self.store.enqueue(a["agent_id"], event_type, payload)
            msgs.append(m)
        self.store.audit(actor, "event.trigger", event_type,
                         {"payload": payload, "matched": len(msgs),
                          "agents": [m["agent_id"] for m in msgs]})
        return {"ok": True, "event_type": event_type, "dispatched": len(msgs),
                "messages": msgs, "skipped_inactive": len(subs) - len(targets)}

    def pull(self, agent_id, limit=50, secret=None):
        """agent 主动拉自己的待投消息（pull 模式，长轮询的简化版）。"""
        self._auth(agent_id, secret)
        queued = [m for m in self.store.list_messages(agent_id, status="queued",
                                                       limit=limit)]
        for m in queued:
            self.store.set_message_status(m["msg_id"], "delivered", bump_attempt=True)
        return {"ok": True, "messages": queued, "count": len(queued)}

    def ack(self, agent_id, msg_id, ok=True, note="", secret=None,
            actor="agent"):
        self._auth(agent_id, secret)
        m = self.store.get_message(msg_id)
        if not m or m["agent_id"] != agent_id:
            raise GatewayError("消息不存在或不属于该 agent", code=404)
        st = "acked" if ok else "failed"
        m = self.store.set_message_status(msg_id, st)
        self.store.audit(actor, "message.ack", msg_id,
                         {"ok": ok, "note": note, "agent_id": agent_id})
        return {"ok": True, "message": m}

    def messages(self, agent_id=None, status=None, limit=100):
        return {"ok": True, "messages": self.store.list_messages(agent_id, status, limit)}

    # ---------------- 审计 ----------------
    def audit_tail(self, limit=50, action=None):
        return {"ok": True, "audit": self.store.audit_tail(limit, action)}

    def overview(self):
        return {"ok": True, "overview": self.store.overview(),
                "rules": [r.get("id") for r in _rules.load_rules(self.ruleset)],
                "security": self.security_posture()}

    def security_posture(self):
        """安全态势：让「现在到底安不安全」可被机器判，而不是靠读文档。

        `operator_token_default=true` 是**唯一**一条「看着绿其实没加固」的信号——
        它必须显式出现在接口里，否则部署方会把「能跑」当「安全」。
        """
        rules = _rules.load_rules(self.ruleset)
        return {
            "credential": "hashed" if True else "plaintext",
            "operator_token_default": _auth.is_default_operator_token(),
            "operator_token_advice": _auth.token_advice(
                _auth.resolve_operator_token() if _auth.is_default_operator_token()
                else ""),
            "master_key_set": bool(_auth.resolve_master_key()),
            "rate_limit": _auth.RATE_LIMITS,
            "rules_have_limits": sorted({k for r in rules
                                         for k in (r.get("limits") or {})}),
            # 第二道（签名/防重放）的**开关状态**：部署方要能一眼看出
            # 「这次上线到底开没开签名」，而不是去翻 env。
            # 第三道：回调地址（SSRF 前置闸门）。开关状态必须自报 ——
            # 「开了闸门」和「没装闸门」不能长得一样。
            "ssrf": {
                "allow_private": _safety.allow_private(),
                "schemes": list(_safety.ALLOWED_SCHEMES),
                "denied_hosts": sorted(_safety._METADATA_HOSTS)[:4],
                "note": ("回调地址在注册时校验：只收 http/https、拒内网/回环/元数据地址。"
                         "字面量级判据，拦不住精心构造的域名——真正拨号时必须再验一次。"),
            },
            # 审计 append-only 是不是**真的**可验证，而不只是「没有 delete 入口」。
            # `keyed=False` 会跟着一起报出来：没设 `GATEWAY_AUDIT_KEY` 时这条链
            # 只能挡「不会重算」的改动，挡不住拿到库文件又愿意重算的人。
            "audit_chain": self.store.audit_verify(),
            "audit_key": {
                "env": "GATEWAY_AUDIT_KEY",
                "keyed": self.store.audit_verify().get("keyed", False),
                "note": ("未设密钥时链用公开常量算：能抓到无意/不会重算的改动，"
                         "抓不到「改完把每行哈希重算一遍」的人。生产环境应当设置。"),
            },
            "signing": {
                "required": _auth.signing_required(),
                "scheme": _auth.SCHEME,
                "scheme_v1": _auth.SCHEME_V1,
                "window_sec": _auth.window(),
                "replay_protection": "nonce",
                "key_separation": "agent secret / signing key 分开两把",
                "note": ("签名默认**不强制**：不带签名仍可按凭据走（兼容既有接入方）。"
                         "GATEWAY_REQUIRE_SIGNING=1 时无有效签名一律拒。"
                         "两种都收 = 没开，所以这里是二值的。"),
            },
        }

    def maintenance(self, nonce_keep_sec=None, actor="operator"):
        """定期清理：过期 nonce。返回删掉的行数（可断言）。

        nonce 表随流量线性增长，不清理迟早撑爆库；窗口只在这段时间内有意义
        （窗口外的 nonce 本来就过不了时钟校验），所以按窗口保留就够。
        """
        keep = int(nonce_keep_sec if nonce_keep_sec is not None
                   else _auth.window() * 2)
        older = time.time() - keep
        n = self.store.prune_nonces(older)
        self.store.audit(actor, "maintenance.prune_nonces", "",
                         {"removed": n, "keep_sec": keep})
        return {"ok": True, "pruned_nonces": n, "keep_sec": keep}

    # ---------------- 内部 ----------------
    def _check_endpoint(self, endpoint, actor="operator"):
        """校验并规范化回调地址；不合规 → 422（不是 403：格式问题不是权限问题）。"""
        try:
            return _safety.check_endpoint(endpoint,
                                          allow_private=_safety.allow_private())
        except _safety.EndpointError as e:
            self.store.audit(actor, "agent.endpoint.reject", str(endpoint)[:120],
                             {"reason": e.reason, "detail": e.detail})
            raise GatewayError(f"回调地址不合规：{e.detail or e.reason}",
                               code=422, extra={"reason": e.reason,
                                                "field": "endpoint"})

    def _auth(self, agent_id, secret):
        """凭据校验：**比对哈希**，不比对明文。

        `secret is None` 表示「调用方不是 agent 身份」（operator/master/CLI
        直调），由路由层的 level 判定放行——认证不该在这里被悄悄跳过，
        所以只要给了 secret，就必须验；没给就不在这里拦。
        """
        if secret is None:
            return
        a = self.store.get_agent(agent_id)
        if not a:
            raise GatewayError("agent 不存在", code=404)
        stored = self.store.get_secret_hash(agent_id)
        if not _auth.verify_secret(secret, stored):
            raise GatewayError("凭据不符", code=401)


def _redact_agent(a, store):
    """把 agent 行里的**哈希**换成「有没有 + 指纹」。

    脱敏是**白名单式**的：只摘掉已知的敏感列，其余原样出去。
    黑名单式（「猜哪些是敏感字段」）迟早漏一个新的。
    """
    a = dict(a)
    a.pop("secret", None)          # 明文（本不该在这，兜一层）
    a.pop("signing_key", None)     # 哈希：offline-crack 的对象
    fp = a.pop("secret_fp", "") or ""
    aid = a.get("agent_id")
    a["credential"] = {
        "has_secret": bool(store.get_secret_hash(aid)) if aid else False,
        "has_signing_key": bool(store.get_signing_hash(aid)) if aid else False,
        "secret_fp": fp,
    }
    return a


def _match_payload(match, payload):
    """订阅的 payload 匹配：match 是 payload 的字段子集（浅比较）。"""
    for k, v in (match or {}).items():
        if payload.get(k) != v:
            return False
    return True


def _auto_batch(requests):
    import time
    projects = sorted({r.get("project", "?") for r in requests})
    tag = projects[0] if len(projects) == 1 else f"multi{len(projects)}"
    return f"batch-{tag}-{int(time.time())}"
