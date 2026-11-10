# -*- coding: utf-8 -*-
"""Agent 网关 · 业务处理层。

把「一次调用」翻译成「存储 + 规则 + 审计」的具体动作。路由层只负责把 HTTP
请求喂进来，业务语义全在这里。这样同一套业务既能走 HTTP，也能被管理台/CLI
直接调用（测试就不必起端口）。
"""
import time

from . import auth as _auth  # noqa: E402
from . import mode as _mode  # noqa: E402
from . import rules as _rules  # noqa: E402
from . import redact as _redact  # noqa: E402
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


def _mode_posture(rt, store):
    """态势里的 `mode` 段。**读一次快照、派生其余字段**：

    `now` / `degraded` / `standing` 是同一份状态的三面，分开读三次会出现
    「now=auto 但 standing=False」这种自己跟自己打架的态势。
    """
    st = rt.status()
    return {
        "now": st["mode"],
        "degraded": st["degraded"],
        "standing": st["standing"],
        "trip_after": _mode.trip_after(store),
        "note": ("auto 依赖外部执行臂；连续失败到阈值会自动降 manual。"
                 "manual/off 不依赖任何上游，执行臂缺席照常可用。"),
    }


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


def _int_field(body, name, default=None, lo=None, hi=None):
    """把请求里的数字字段解析成 int，解析不了就是 4xx 而不是 500。

    `int("abc")` 抛 `ValueError`，落到最外层会被包成「网关内部错误 + error_id」——
    调用方拿到的是一个 bug 报告编号，而不是「你这个参数写错了」。
    """
    raw = (body or {}).get(name)
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        raise GatewayError(f"{name} 必须是整数，收到 {raw!r}", code=422,
                           extra={"field": name})
    try:
        val = int(raw)
    except (TypeError, ValueError):
        raise GatewayError(f"{name} 必须是整数，收到 {raw!r}", code=422,
                           extra={"field": name})
    if lo is not None and val < lo:
        raise GatewayError(f"{name} 不能小于 {lo}，收到 {val}", code=422,
                           extra={"field": name})
    if hi is not None and val > hi:
        raise GatewayError(f"{name} 不能大于 {hi}，收到 {val}", code=422,
                           extra={"field": name})
    return val


class Gateway:
    """网关业务门面。一个进程一个实例（持 Store）。"""

    def __init__(self, store=None, ruleset=None, limiter=None, nonces=None,
                 probe=None):
        self.store = store or Store()
        self.ruleset = ruleset  # None = 用 rules.load_rules()
        # 限流器挂在门面上而不是路由上：同一个网关被 HTTP 和 CLI 两条路
        # 共用时，额度该是同一份——不然「绕过 HTTP 直调」就等于没有限流。
        self.limiter = limiter or _auth.RateLimit()
        # 防重放的 nonce 窗口：同样挂门面（CLI 与 HTTP 共用一份）。
        # 传了 store 就能落库（进程重启不丢）；只给内存时是单实例够用形态。
        self.nonces = nonces or _auth.NonceStore(store=self.store)
        self.nonces.hydrate()
        # 模式运行时（Issue #37）：开关 + 降级回路的**机制在本仓**，
        # 执行臂（上游 dispatcher / NPC）只是可插拔的外部依赖。
        # `probe` 留成注入点：测试要塞假探针，才能验「降级」这件事本身。
        # **参数不能叫 `mode_probe`**：会把下面那个同名业务方法覆盖掉
        # （构造函数里给 `self.mode_probe` 赋值 = 方法变函数/字符串，
        #  调用时静默变成别的东西。实跑被信号灯 6.3 抓到）。
        self.mode = _mode.ModeRuntime(self.store, probe=probe)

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
            # 返回前必须**脱敏**：`a` 是 `find_agent_by_name()` 直接读出来的库行，
            # 里面是 `salt$sha256(...)` 的凭据/签名密钥哈希。不脱敏就成了
            # 「重复注册一次，白拿一份离线爆破对象」—— 和列表接口漏哈希是同一个洞。
            return {"ok": True, "idempotent": True, "agent": _redact_agent(a, self.store),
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
        # `agent` 这一栏是**注册结果**（进日志/进看板/被贴进 issue 的那一份），
        # 所以它不带明文；明文只在并行的 `credential` 里出现一次。
        # 早先两栏共用同一份行，于是「一张注册报告」= 一把钥匙 —— 见 §6。
        return {"ok": True, "agent": _redact_agent(agent), "verdict": verdict,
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
        created, rejected, credentials = [], [], []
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
            # `created` 里**不留明文**：批量报告会进日志、进看板、被贴进 issue。
            # `register()` 返回的 `agent` 带 `secret` / `signing_key` 明文
            # （那是「只此一次」的交付形态，单条注册必须带），但批量这份
            # 是**报告**，不是交付 —— 凭据走 `credentials` 单独一栏，
            # 要落盘的人自己决定落哪儿。
            _created_agent = dict(out["agent"])
            _cred = out.get("credential") or {}
            for _k in ("secret", "signing_key", "_signing_key_salt", "secret_fp"):
                _created_agent.pop(_k, None)
            created.append(_created_agent)
            if _cred.get("secret"):
                credentials.append({
                    "agent_id": _cred["agent_id"],
                    "secret": _cred["secret"],
                    "signing_key": _cred["signing_key"],
                    "key_id": _cred["key_id"],
                    "note": _cred["note"]})
        self.store.audit(actor, "agent.register.batch", batch,
                         {"created": len(created), "rejected": len(rejected),
                          "summary": plan["summary"]})
        return {"ok": True, "batch": batch, "created": created,
                "credentials": credentials,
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

        **`off` 模式下扇出为 0**：文档里 `off` 的定义是「派单整体停摆」，
        那就得真的停 —— 否则文档和机器行为两个口径，出事时没人知道该信哪个。
        停摆不等于静默：照样落一条审计（`event.trigger.blocked`），
        否则「触发了但没人收到」会变成最难查的一类现象。
        `manual` **不拦** —— 人工接管是照常干活，只是不自动派单。
        """
        payload = payload or {}
        mode = self.mode.get()
        if mode == "off":
            self.store.audit(actor, "event.trigger.blocked", event_type,
                             {"payload": payload, "mode": mode,
                              "reason": "模式为 off：派单整体停摆（含人工扇出）"})
            return {"ok": True, "event_type": event_type, "dispatched": 0,
                    "messages": [], "blocked": True, "mode": mode,
                    "note": ("当前模式 off：派单整体停摆，事件没有扇出；"
                             "存量消息也不再投（pull 拦，ack 照收）。"
                             "要恢复人工派单切 manual，要恢复自动切 auto。")}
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

    def _pull_blocked(self, agent_id):
        """`off` 的语义是「**先别动**」，那存量消息也不该还能被拉走。

        文档 §2 只写「派单整体停摆」时，机器把它实现成「不再新增扇出」——
        于是队列里已有的活照旧被 `pull` 走、照旧被 `ack` 掉，人以为停了、
        实际还在流水。两件事必须以同一个口径为准，这里挑的是后者：

            off = 现在别动：不新增扇出，也不放存量出去。

        与之相对的是「把闸门关掉、存量走完」——那是 drain，不是 off；
        真要排空，切回 `manual` 让它跑完再切 `off`（或者直接清队列）。

        拦也要留痕：`pull` 被挡是「有人想干活但被关着」，这跟「没活可干」
        长得一模一样，不记账就查不出来。
        """
        self.store.audit(f"agent:{agent_id}", "message.pull.blocked", agent_id,
                         {"mode": self.mode.get(),
                          "reason": "模式为 off：派单停摆（含存量投递）"})

    def _assert_message_owner(self, principal, agent_id):
        """业务层的自限兜底：**消息属于谁，只有本人能动**。

        路由层已经用 `agent_or_operator` + `self_scoped` 挡过一次（agent 只能动
        自己那条路径），但那只挡「路径里的 agent_id」。`ack` 的第二问是
        「这条 **msg_id** 归不归你」—— 那件事路由层看不见，因为它不读消息表。

        所以这里补一层，判据用**认证主体**而不是调用参数：
        传 `principal=None` 时（CLI 直调 / 老调用方）放行，保持既有语义 ——
        认证不该在业务层被悄悄发明出来，但**已经有身份时**必须用上。

        为什么 operator 也判：`operator` 能读全部消息（治理面），但
        「替别的 agent 确认它那句活干完了」是**写别人的账**。能做不等于该做，
        而且做错了没有任何痕迹能区分「agent 自己确认的」和「operator 代确认的」
        —— 除非这里就挡掉。要代确认请走 operator 的显式入口（本轮没加，
        因为还没有真实的用法；加之前先把「代确认」这件事本身设计清楚）。
        """
        if principal is None:
            return
        aid = getattr(principal, "agent_id", None)
        if not aid:
            return          # operator / master / anonymous：不是 agent 平面，不在此判
        if aid != agent_id:
            raise GatewayError(
                f"只能操作自己的消息：路径 agent={agent_id}，当前身份 agent={aid}",
                code=403, extra={"target": agent_id, "self": aid})

    def pull(self, agent_id, limit=50, secret=None, principal=None):
        """agent 主动拉自己的待投消息（pull 模式，长轮询的简化版）。

        `off` 下不投：返回 0 条 + `blocked: true`，不是 404 也不是 423 ——
        消息本来就在那儿，只是现在不许动。用状态码表达「政策」会让 agent
        以为是它自己出错了。
        """
        self._auth(agent_id, secret)
        self._assert_message_owner(principal, agent_id)
        mode = self.mode.get()
        if mode == "off":
            # 恢复指令按**当前模式**生成：off 下说「切 manual」是对的，
            # 但从 off 掉下来的原因是别的时候，别硬塞一句「切 auto」。
            self._pull_blocked(agent_id)
            return {"ok": True, "messages": [], "count": 0, "blocked": True,
                    "mode": mode,
                    "note": ("当前模式 off：派单整体停摆，存量消息也不投。"
                             "要干活先切 manual（人开车），要自动再切 auto。")}
        queued = [m for m in self.store.list_messages(agent_id, status="queued",
                                                       limit=limit)]
        for m in queued:
            self.store.set_message_status(m["msg_id"], "delivered", bump_attempt=True)
        return {"ok": True, "messages": queued, "count": len(queued)}

    def ack(self, agent_id, msg_id, ok=True, note="", secret=None,
            actor="agent", principal=None):
        """确认消息。**`off` 下不拦**，这是刻意的：

        消息是被 `off` 之前拉走的，那时它已经在 agent 手里干活了。
        连确认都不许的话，`off` 一开就会留下一堆「投出去没有下文」的消息，
        事后谁都说不清哪些做完了 —— 停摆要停的是**新的**活，不是把账搅浑。
        """
        self._auth(agent_id, secret)
        self._assert_message_owner(principal, agent_id)
        m = self.store.get_message(msg_id)
        if not m or m["agent_id"] != agent_id:
            raise GatewayError("消息不存在或不属于该 agent", code=404)
        st = "acked" if ok else "failed"
        m = self.store.set_message_status(msg_id, st)
        # 「谁确认的」要能一眼看出是否是本人。
        #
        # `on_behalf` 只在**不是消息主人**（operator 代确认）时出现：
        # 以后要查「这条活到底是谁说干完的」，两句话的修法完全不同 ——
        # 是 agent 自己确认错了，还是治理面替它按了确认键。
        # 不记这个字段的话，审计里两条记录长得一模一样（`actor` 分别是
        # `agent:agt_x` 和 `operator`，但得知道消息归谁才能读出差别）。
        on_behalf = bool(principal is not None
                         and getattr(principal, "agent_id", None) is None
                         and getattr(principal, "level", 0) >= _auth.LEVELS["master"])
        self.store.audit(actor, "message.ack", msg_id,
                         {"ok": ok, "note": note, "agent_id": agent_id,
                          **({"on_behalf_of": agent_id} if on_behalf else {})})
        return {"ok": True, "message": m,
                **({"on_behalf_of": agent_id} if on_behalf else {})}

    def messages(self, agent_id=None, status=None, limit=100):
        return {"ok": True, "messages": self.store.list_messages(agent_id, status, limit)}

    # ---------------- 审计 ----------------
    def audit_tail(self, limit=50, action=None):
        return {"ok": True, "audit": self.store.audit_tail(limit, action)}

    def overview(self):
        return {"ok": True, "overview": self.store.overview(),
                "rules": [r.get("id") for r in _rules.load_rules(self.ruleset)],
                "security": self.security_posture()}

    # ---------------- 模式开关（Issue #37） ----------------
    def mode_status(self):
        """看当前模式。**顺手跑一次探针**，但只是「记一笔」不改状态——
        看板上「现在模式是什么」和「上游现在通不通」必须能同时看到；
        只有 auto 模式下的失败才会攒成降级（`probe(note_only=False)`）。

        **探针结论不回填到外面的快照里**：`probe()` 返回的 `mode` 是它自己
        探之前的旧值。探针一旦当场降到 `manual`，拿它盖 `st["mode"]` 就会出现
        「degraded: true 而 mode: auto」这种自相矛盾的响应 —— 降级这条路上
        `status` 本来就有现成的答案，用 `tripped` 判一眼重取即可。
        """
        st = self.mode.status()
        p = self.mode.probe()
        if p.get("tripped"):
            st = self.mode.status()
            st["just_tripped"] = True
        st["probe"] = p
        return {"ok": True, "mode": st}

    def mode_switch(self, mode, actor="operator", reason=""):
        try:
            st = self.mode.switch(mode, actor=actor, reason=reason)
        except ValueError as e:
            raise GatewayError(str(e), code=422,
                               extra={"modes": list(_mode.MODES),
                                      "hint": "mode auto|manual|off"})
        # 这里**不跑探针**。原先跑了一次（`note_only=True`），本意是「顺手告诉你
        # 执行臂通不通」，代价却比那点方便大：切一次模式就会落一条「刚探过」的
        # 结论，于是 `standing` / `probe_stale` 被这次顺带动作刷新成「现在的」——
        # 而没人真的去验过执行臂。这正是 `freshness()` 要防的那种事
        # （「结论对 ≠ 结论还有效」），不能一边立判据一边自己造假结论。
        # 要体检有专门的入口：CLI `--mode-probe`、`POST /api/v1/mode/probe`、
        # 页面「体检一次」、以及请求路径上的 `tick()`。
        return {"ok": True, "mode": st}

    def mode_probe(self, actor="operator"):
        """主动体检一次。**auto 下跌到阈值会当场降级**（这里没有 note_only）。

        `off` 下**不拨上游**，如实回 `kind=off`：`off` 的语义是「现在别动」，
        探活也是动；而 cron 往往在没切模式时就配好了，`off` 若拦不住它，
        「停摆」就只停了一半（另一半在 `tick_async`，见 `_mode.may_tick`）。
        这里不假装探过 —— `ok: false` + `detail` 说清是「模式关着没探」，
        而不是「执行臂坏了」：两件事的修法完全不同。
        """
        if self.mode.get() == "off":
            st = self.mode.status()
            st["probe"] = {"ok": False, "kind": "off", "mode": "off",
                           "detail": "模式为 off（派单停摆，探活也停；切回 manual/auto 才会探）",
                           "tripped": False, "streak": st.get("fail_streak", 0)}
            return {"ok": False, "mode": st}
        p = self.mode.probe()
        st = self.mode.status()
        st["probe"] = p
        if p.get("tripped"):
            st["just_tripped"] = True
        return {"ok": True, "mode": st}

    def mode_reset(self, actor="operator"):
        """清失败计数（不清模式）——「恢复」要人点头，这正是那个点头的动作之一。
        切回 auto 也可以（`switch("auto")` 会顺手清零）。

        另外**消一次「降级警报」**：如果当前是机器降下来的（`set_by=auto-trip`），
        把它改成 `auto-trip-acked`。不清的话，人确认过之后页面还红着喊
        「这是自动降级下来的」，提示就变成噪音，下次真降级就没人看了。
        **模式本身不动**：只降不升，恢复仍要显式切 `auto`。
        """
        acked = False
        with self.mode._lock:  # noqa: SLF001 —— 与 switch/probe 共用同一把锁
            by = (self.store.meta_get(_mode.K_SET_BY, "") or "")
            if by == "auto-trip":
                self.store.meta_set(_mode.K_SET_BY, _mode.ACKED)
                self.store.meta_set(_mode.K_REASON, _mode._stamped(
                    "降级已由 " + str(actor) + " 确认（模式不变，恢复仍要显式切 auto）"))
                acked = True
        self.store.meta_set(_mode.K_STREAK, "0")
        self.store.audit(actor, "mode.reset", "", {"streak": 0, "acked": acked})
        st = self.mode.status()
        st["probe"] = self.mode.probe(note_only=True)
        return {"ok": True, "mode": st}

    # ---------------- 工单池（Issue #45：外部调度方领活） ----------------
    # 这一层的账目口径只有一句：**`claimed_by` 是"谁把这张单干了"的账，
    # 审计 actor 是"谁按的这个键"的账。** 两者**不是**同一个人就能合并的东西 ——
    # 上一版把 `actor` 直接当 scope 传下去（`agent_id=None` 就等于 force），
    # 于是 `X-Actor: operator` 一个请求头就能让 agent 结掉别人手上的单。
    # 所以这里每个方法都收两个参数：`scope_agent`（账记给谁）与 `auditor`（谁按的键）。

    def work_create(self, body, actor="operator", auditor=None):
        """建单。**建单是治理面动作**（operator）：往池子里放活等于派活。

        建单会发一条 `work.created` 事件 —— 订阅了它的执行方（游戏 / 中控 /
        NPC 调度器）能立刻知道「有活进来了」，不必轮询。事件是**旁路**：
        `trigger()` 自己兜住了模式与异常，发不出去不影响单子已经建成。

        `lease_sec` / `max_attempts` 在这张单上定：一张要干两小时的活
        不该用 5 分钟的租约（那会被回收 3 次然后判 failed —— 一条做不完的活
        看着像"有问题"）。见 `Store.create_work`。
        """
        body = dict(body or {})
        title = str(body.get("title") or "").strip()
        if not title:
            raise GatewayError("缺 title（工单得有个名字，否则审计里全是空串）",
                               code=422, extra={"field": "title"})
        pr = body.get("priority", 50)
        try:
            pr = int(pr)
        except (TypeError, ValueError):
            raise GatewayError(f"priority 必须是整数，收到 {pr!r}", code=422,
                               extra={"field": "priority"})
        lease_sec = body.get("lease_sec")
        max_attempts = body.get("max_attempts")
        for k, v in (("lease_sec", lease_sec), ("max_attempts", max_attempts)):
            if v is None:
                continue
            try:
                int(v)
            except (TypeError, ValueError):
                raise GatewayError(f"{k} 必须是整数，收到 {v!r}", code=422,
                                   extra={"field": k})
        item = self.store.create_work(
            title=title, payload=body.get("payload") or {}, priority=pr,
            project=body.get("project") or "", tags=body.get("tags") or [],
            handoff=bool(body.get("handoff")),
            lease_sec=lease_sec, max_attempts=max_attempts)
        self.store.audit(auditor or actor, "work.create", item["work_id"],
                         {"title": title, "priority": pr,
                          "handoff": item["handoff"],
                          "project": item["project"],
                          "lease_sec": (item.get("config") or {}).get("lease_sec"),
                          "max_attempts": (item.get("config") or {}).get("max_attempts")})
        ev = self._emit_work_event("work.created", item)
        return {"ok": True, "work": self.store._project_work(
                    item, allow=("payload",)), "event": ev}

    def _emit_work_event(self, event_type, item):
        """工单事件回流：**只发不含敏感字段的投影**。

        payload 里是任务内容，可能是「谁的料、什么参数」——把它原样扇给所有
        订阅方，等于让任何一个接入方读全量任务。所以这里只发 id/标题/优先级/
        状态这层「有活」的信号；要细节的人自己 `GET /work/{id}`（那要 operator
        或者自己领到）。这条边界与 §6「读别人的消息体=治理面」是同一个判据。
        """
        brief = {k: item.get(k) for k in
                 ("work_id", "title", "priority", "state", "project",
                  "handoff", "attempts")}
        try:
            return self.trigger(event_type, brief, actor="work")
        except Exception as e:  # noqa: BLE001
            # 事件是旁路：发不出去不该让「单子已经建成」这件事回滚。
            # 但也不静默 —— 记一笔，否则「订阅方没收到」会变成查不出的悬案。
            self.store.audit("work", "work.event.failed", item.get("work_id", ""),
                             {"event": event_type, "error": f"{type(e).__name__}: {e}"})
            return {"ok": False, "error": str(e), "event_type": event_type}

    def work_list(self, **kw):
        """队列目录：**不给 payload**。

        这是 Issue #45「目录不该顺手把每张单的内容一起发出去」在代码里的形态。
        原来这条路返回整行 —— 任何拿到 operator 钥匙的人（含游戏服务端）
        一次 `GET /work` 就能读到全部任务内容。目录和内容分开：
        要看某张单干什么，`GET /work/{id}`；要 payload，见那条的说明。
        """
        import os as _o
        if _o.environ.get("GW_DUMP"):
            with open(_o.environ["GW_DUMP"], "a") as _f:
                _f.write("KW %r\n" % (kw,))
        limit = kw.pop("limit", 200)
        kw = {k: v for k, v in kw.items() if v is not None}
        items = self.store.list_work(limit=limit, **kw)
        return {"ok": True,
                "work": [self.store._project_work(i) for i in items],
                "count": len(items), "stats": self.store.work_stats(),
                "note": ("列表不含 payload（目录 vs 内容）；"
                         "要任务内容看 GET /work/{id}。")}

    def work_get(self, work_id, allow=()):
        item = self.store.get_work_scoped(work_id, allow=allow)
        if item is None:
            raise GatewayError("工单不存在", code=404)
        out = {"ok": True, "work": item}
        if "payload" not in item:
            out["payload_withheld"] = {
                "why": "payload 是任务内容，不在目录里给",
                "how": ("① 领到这张单的人自己看返回的 work.payload；"
                        "② 治理面要看：GET /work/{id}?include=payload"
                        "（要 operator 钥匙，且每次会落一条审计）"),
            }
        return out

    def work_claim(self, agent_id, body=None, actor=None, secret=None):
        """**领取**：本仓库这一侧的核心动作。

        三条硬约束都在这一个方法里，且都写在代码里（不只是文档）：

        ① 原子性：交给 `store.claim_work()` 的带守卫 UPDATE，不做「先查后写」。
        ② 默认不抢人的单：`only_handoff=True`（默认），只碰**显式托管**过的单；
           要碰人的单必须显式传 `only_handoff=false`，那一下是人的决定。
        ③ 不瞬发：不做「一建就发」或「本方法内部连领 N 张」——一次调用最多一张，
           节拍由调用方拿（游戏主循环 / NPC 的 tick），网关不替它定速。

        **领到的这一条返回里带 payload** —— 这是唯一「内容」出口，
        因为干活的人必须知道要干什么。
        """
        body = dict(body or {})
        # 凭据要**真验**：路由层的 `authenticate` 只认「带了两把」，不验对不对；
        # 验密码这一步一直归业务层（见 `_auth()` 的注释）。漏了它，
        # 「拿错密钥也能领单」——而那正是「谁拿着这张单」的账要记的东西。
        self._auth(agent_id, secret)
        # `off` 与 trigger/pull 同一个口径：停摆就是**现在别动**。
        # 只拦 claim 不拦 finish —— 手上的活停下不结账，账就搅浑了
        # （和 `ack` 在 off 下照收是同一条理由）。
        if self.mode.get() == "off":
            self.store.audit(actor or f"agent:{agent_id}", "work.claim.blocked", "",
                             {"mode": "off", "reason": "模式为 off：派单整体停摆"})
            return {"ok": True, "work": None, "count": 0, "blocked": True,
                    "mode": "off",
                    "note": ("当前模式 off：派单停摆，不领新单。"
                             "要干活切 manual（人开车），要自动切 auto。"),
                    "stats": self.store.work_stats()}
        only_handoff = body.get("only_handoff", True)
        if isinstance(only_handoff, str):
            only_handoff = only_handoff.strip().lower() not in ("0", "false", "no", "off")
        out = self.store.claim_work(
            agent_id,
            lease_sec=_int_field(body, "lease_sec", 300, lo=30, hi=86400),
            project=body.get("project") or None,
            only_handoff=bool(only_handoff),
            priority_min=_int_field(body, "priority_min"))
        item = out.get("item")
        if item is None:
            return {"ok": True, "work": None, "count": 0,
                    "reason": out.get("reason", "empty"),
                    "note": ("队列空" if out.get("reason") == "empty"
                             else "并发争抢没抢到（别人先拿到了，不是出错）"),
                    "stats": self.store.work_stats()}
        ev = self._emit_work_event("work.claimed", item)
        return {"ok": True, "work": self.store._project_work(
                    item, allow=("payload",)), "count": 1, "event": ev,
                "lease": {"until": item["lease_until"],
                          "sec": max(0, round(item["lease_until"] - time.time()))}}

    def work_finish(self, work_id, body=None, scope_agent=None, auditor=None,
                    force=False, actor=None, secret=None):
        """回传结果。`scope_agent` = 这一笔记给谁；`force` = 治理面代结。

        **`scope_agent` 为空不等于 force**：上一版就是拿 `actor` 当 scope 判据，
        于是 `X-Actor: operator` 一个请求头就绕过了「只有持有人能结」。
        现在 force 由路由层显式算（它知道 principal），业务层只照做，
        且代结这条会落一条 `work.finish.behalf` 审计 —— 谁代谁，分得清。
        """
        body = dict(body or {})
        self._auth(scope_agent, secret)
        if scope_agent is None and not force:
            raise GatewayError(
                "结单要 agent 身份（注册时签发的那把 ak_）",
                code=403,
                extra={"hint": "治理面代结要 operator 钥匙；只有持有人能结自己的单"})
        item, err = self.store.finish_work(
            work_id, ok=bool(body.get("ok", True)),
            result=body.get("result") or "",
            fail_reason=body.get("fail_reason") or "",
            scope_agent=scope_agent, force=force, auditor=auditor or actor)
        if err:
            # 409：状态不对 / 不是持有人 —— 「冲突」而不是「参数错」。
            raise GatewayError(err, code=409,
                               extra={"work_id": work_id,
                                      "hint": "结单要持有人；治理面代结需 operator 钥匙"})
        if force and item.get("claimed_by"):
            self.store.audit(auditor or actor or "operator", "work.finish.behalf",
                             work_id, {"on_behalf_of": item["claimed_by"],
                                       "state": item["state"]})
        ev = self._emit_work_event(
            "work.done" if item["state"] == "done" else "work.failed", item)
        return {"ok": True, "work": self.store._project_work(
                    item, allow=("result",)), "event": ev}

    def work_renew(self, work_id, body=None, scope_agent=None, force=False,
                   auditor=None, actor=None, secret=None):
        body = dict(body or {})
        self._auth(scope_agent, secret)
        if scope_agent is None and not force:
            raise GatewayError("续租要 agent 身份", code=403,
                               extra={"hint": "只有持有人能续租；治理面用 operator 钥匙"})
        item, err = self.store.renew_work(
            work_id, scope_agent=scope_agent,
            lease_sec=_int_field(body, "lease_sec", None, lo=30, hi=86400),
            force=force, auditor=auditor or actor)
        if err:
            raise GatewayError(err, code=409, extra={"work_id": work_id})
        return {"ok": True, "work": self.store._project_work(item),
                "lease": {"until": item["lease_until"],
                          "sec": max(0, round(item["lease_until"] - time.time()))}}

    def work_handoff(self, work_id, on=True, actor="operator"):
        item, err = self.store.set_handoff(work_id, on=on, actor=actor)
        if err:
            raise GatewayError(err, code=409, extra={"work_id": work_id})
        return {"ok": True, "work": self.store._project_work(item)}

    def work_cancel(self, work_id, reason="", actor="operator"):
        item, err = self.store.cancel_work(work_id, reason=reason, actor=actor)
        if err:
            raise GatewayError(err, code=409, extra={"work_id": work_id})
        return {"ok": True, "work": self.store._project_work(item)}

    def work_reclaim(self, actor="operator"):
        out = self.store.reclaim_expired()
        return {"ok": True, "reclaimed": out, "count": len(out),
                "stats": self.store.work_stats()}

    def work_stats(self):
        return {"ok": True, "stats": self.store.work_stats(),
                "modes": ["queued", "claimed", "done", "failed", "cancelled"],
                "note": ("queued_handoff = 显式托管给 AI 的存量；"
                         "queued_human = 人的单（AI 默认不碰）。")}

    def security_posture(self):
        """安全态势：让「现在到底安不安全」可被机器判，而不是靠读文档。

        `operator_token_default=true` 是**唯一**一条「看着绿其实没加固」的信号——
        它必须显式出现在接口里，否则部署方会把「能跑」当「安全」。
        """
        rules = _rules.load_rules(self.ruleset)
        return {
            # 凭据形态取**库里的真值**，不写死一句 `hashed`：
            # 老库可能还留着明文行（升级代码不会自动改写历史行），
            # 这时照样宣称 `hashed`，就是「看着绿、其实没加固」。
            "credential": self.store.credential_form(),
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
            # 密钥分级（Issue #37）：**「钥匙现在放在哪一级」要能被读出来**。
            # 这一栏回答的是管理侧那一问：「模拟的钥匙也不能到处传播」——
            # 传播面不是靠一句纪律，是靠「哪些出口允许到哪一级」这张表。
            "key_tiers": {
                "tiers": dict(_redact.TIERS),
                "fields": {t: sorted(k for k, v in _redact.FIELD_TIER.items()
                                     if v == t)
                           for t in _redact.TIERS},
                "unregistered": "未登记字段按**值**判：值是明文密钥形状即抹；否则放行",
                "plaintext_shape": _redact.PLAIN_SECRET_RE.pattern,
                "exits": {
                    "http.agent": "public + internal（明文只在签发响应一次）",
                    "http.batch.created": "public + internal",
                    "http.batch.credentials": "secret（交付栏，不进日志）",
                    "cli.default": "public + internal",
                    "cli.--reveal-secrets": "secret（落一条 cli.secret.reveal 审计）",
                    "audit": "从不含明文（append-only，删不掉）",
                },
                "note": ("明文只存在于「签发的那一次响应」；轮换与吊销都会让上一把"
                         "当场失效。CLI 默认不打印明文，因为终端会进 shell 历史 / CI 日志。"),
            },
            # 模式开关的态势：**「开着」和「该开却没开」不能长得一样**。
            # `standing` 回答 Issue #37 那句「他不能用的时候也能正常用」：
            # manual/off 自持，auto 才依赖执行臂。
            "mode": _mode_posture(self.mode, self.store),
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


def _redact_agent(a, store=None, allow=("public", "internal")):
    """把 agent 行整理成**对外的形状**，再按出口档位过一遍 `redact.scrub()`。

    两道各自独立，因为防的不是同一件事：

    ① 形状：哈希/明文换成「有没有 + 指纹」（`credential` 子对象）。
       这一步在 `Store._agent_row()` 已经摘过一次，这里再摘是**兜底**——
       不是不信任它，而是「摘过一次」这件事曾经在幂等注册分支上失效过。
    ② 档位：`redact.scrub()` 是**白名单**（`FIELD_TIER` 没登记的字段按 secret 处理），
       默认 `public+internal`。想放明文出去必须显式写 `allow=(..., "secret")`，
       于是「放宽」在代码里是一处看得见的字样，而不是少了一行 `pop`。

    `store` 参数留着是为了不惊动既有调用方。
    """
    a = dict(a)
    a.pop("secret", None)          # 明文（本不该在这，兜一层）
    a.pop("signing_key", None)     # 哈希：offline-crack 的对象
    a.pop("_signing_key_salt", None)  # 盐：能拿去复算 HMAC，等于半个密钥
    fp = a.pop("secret_fp", "") or ""
    a["credential"] = {
        "has_secret": bool(a.pop("has_secret", False)),
        "has_signing_key": bool(a.pop("has_signing_key", False)),
        "secret_fp": fp,
    }
    return _redact.scrub(a, allow=allow)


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
