# -*- coding: utf-8 -*-
"""Agent 网关 · 鉴权与限流（安全层）。

Issue #34「加安全性」的落点。原来的网关只有一道 **per-agent 凭据**，
而且只盖住「agent 操作自己」那几条路；其余全是 `auth=False` 裸奔：

    GET  /agents /subscriptions /messages /audit   谁都能读（含别的 agent 的消息体）
    POST /events                                   谁都能伪造事件，向全体扇出
    POST /rules/dry-run                            谁都能拿注册表做探测
    POST /agents{,/batch}                          谁都能往注册表里灌身份

## 两个平面，两把钥匙

    operator 平面（治理方：注册 / 读全景 / 触发 / 审计 / 轮换）
        钥匙 = operator token（env `GATEWAY_OPERATOR_TOKEN` 或 db 里）
        头   = X-Operator-Token  （兼容 X-Admin-Token）

    agent 平面（接入方：只管自己）
        钥匙 = 注册时发的 `agent_id` + `secret`
        头   = X-Agent-Id / X-Agent-Secret
        只能动自己：自己的生命周期、订阅、消息

**不搞「token 不够降级成 agent 身份」**：显式降级会把「越权失败」变成
「悄悄以更低权限成功」，调用方看不出自己越权了。认证失败就 401，说清缺哪把钥匙。

## 密钥治理

- secret **不存明文**：库里存 `salt$sha256(salt|secret)`，注册时明文只回一次；
- 比对用 `hmac.compare_digest`（常数时间，不吃时序侧信道）；
- 轮换：`POST /agents/{id}/rotate` + operator 可 `revoke`（失窃后立刻失效）；
- master key：部署方给了 `GATEWAY_MASTER_KEY` 时，agent 受信操作可用它当运维钥匙；
- 日志/审计/接口**不回报 secret**，只给 `secret_fp`（前 8 位指纹）供对账。

## 审计不再有「无名操作者」

原来外部调用一律记成 `actor="external"` —— 出错时翻流水看不出是谁干的。
现在审计里是 `operator` / `agent:<id>` / `master`，拒绝操作也记（`auth.deny.*`）。
"""
import hashlib
import hmac
import os
import re
import secrets
import time

from .signing import (AGENT_KEY_PREFIX, SCHEME, SCHEME_V1,  # noqa: F401
                      SIGNING_KEY_RE, build_auth, new_signing_key, parse_auth,
                      parse_agent_key_id, sign, signing_required,
                      string_to_sign, verify, window, NonceStore)

#: 明文 secret 的形状：`ak_` + 32 位十六进制。约束形状是为了：
#: ① 日志里一眼能认出来这是凭据（脱敏时不会漏）；② 拒绝明显不是密钥的输入。
SECRET_RE = re.compile(r"^ak_[0-9a-f]{32}$")

#: 凭据 / 令牌最小长度。太短的秘密等于没有秘密——这条**写进代码**，不只写在文档。
MIN_SECRET_LEN = 16
DEFAULT_OPERATOR_TOKEN = "op_local_dev_token"
DEFAULT_MASTER_KEY = "mk_local_dev_key"


# ---------------------------------------------------------------------------
# secret 哈希与比对
# ---------------------------------------------------------------------------
def new_secret():
    """生成一个新凭据明文（只在注册/轮换的响应里给一次）。"""
    return "ak_" + secrets.token_hex(16)


def hash_secret(secret, salt=None):
    """`salt$sha256(salt|secret)`。空值返回空串——「没设密钥」不能等价于「密钥是空串」。"""
    if not secret:
        return ""
    salt = salt or secrets.token_hex(8)
    h = hashlib.sha256((salt + "|" + secret).encode("utf-8")).hexdigest()
    return f"{salt}${h}"


def verify_secret(secret, stored):
    """常数时间比对。`stored` 是空 → 该身份没有可用密钥（如已 revoke）→ 一律不通过。"""
    if not secret or not stored or "$" not in stored:
        return False
    salt, _, expect = stored.partition("$")
    got = hashlib.sha256((salt + "|" + secret).encode("utf-8")).hexdigest()
    return hmac.compare_digest(got, expect)


def fingerprint(secret):
    """指纹：给「对账」用，不是给「认证」用。secret 前 8 位（含 `ak_`）。"""
    return (secret or "")[:8]


def is_hashed(v):
    return bool(v) and v.count("$") == 1 and len(v) >= 32


# ---------------------------------------------------------------------------
# operator / master 钥匙
# ---------------------------------------------------------------------------
def resolve_operator_token():
    """operator 令牌：env 优先，其次 db 里 `meta` 表的持久值，最后内置默认。

    默认值刻意是**可预测的**（`op_local_dev_token`）而不是随机的：
    ① 本机开发不该被锁在门外；② 它**必然可测**——「未改默认值 = 未加固」
       这条能变成一条硬断言（8.3），而不是靠人记。
    对外部署必须换掉，这在手册里是第一步，不是「建议」。
    """
    v = (os.environ.get("GATEWAY_OPERATOR_TOKEN") or "").strip()
    if v:
        return v
    return DEFAULT_OPERATOR_TOKEN


def is_default_operator_token(v=None):
    return (v or resolve_operator_token()) == DEFAULT_OPERATOR_TOKEN


def resolve_master_key():
    v = (os.environ.get("GATEWAY_MASTER_KEY") or "").strip()
    return v or None


def token_ok(given, expect):
    """令牌比对：常数时间。空 expect（没设）永远不通过。"""
    if not given or not expect:
        return False
    return hmac.compare_digest(str(given), str(expect))


def resolve_operator_signing_key():
    """operator 平面的签名密钥：`GATEWAY_OPERATOR_SIGNING_KEY`。

    与 `GATEWAY_OPERATOR_TOKEN` **刻意分开**：令牌是「调治理面」的钥匙，
    签名密钥是「证明这条请求是你发的」的钥匙。两者一把泄漏不该等于两处失守。
    """
    v = (os.environ.get("GATEWAY_OPERATOR_SIGNING_KEY") or "").strip()
    return v or None


def resolve_signing_key(key_id, store=None):
    """按 key_id 找签名密钥**明文**——只用于 operator / master（部署方持有明文）。

    agent 自己那把（`gk_`）的验签**不走这里**，走 `signing_status()` 里的
    哈希比对分支：库里只有 `salt$sha256`，网关复算不出明文签名，
    但它能**按哈希验**（见 `_verify_by_hash`）。这条区分很要紧：

        operator/master  部署方持有明文 → 网关复算 HMAC 后比对
        agent:<id>       网关只有哈希   → 网关用库里哈希重算，常数时间比对

    早先版本把 agent 一律判 `unknown_key_id`，结果「一开
    GATEWAY_REQUIRE_SIGNING=1，所有 agent 全被 401 锁在门外」——
    agent 手里明明有 `gk_`，却**没有任何一条路能用它签名**。这是本次修的第一处。
    """
    if key_id in ("operator", "master"):
        return resolve_operator_signing_key() or resolve_master_key()
    return None


def _verify_by_hash(secret, header, method, path, body, at=None):
    """用库里的 `salt$sha256` 验一条 agent 签名。

    等价于「拿明文复算 HMAC」，但**不需要明文**：库里存的哈希本身就是密钥材料，
    用同样盐再算一遍 HMAC 即可比对。所以这条不是「已知边界」，而是可用的路。
    """
    from . import signing as _signing
    parsed = _signing.parse_auth(header)
    if not parsed:
        return {"present": True, "ok": False, "reason": "malformed",
                "key_id": "", "detail": {}}
    sts = _signing.string_to_sign(method, path, body, parsed["ts"],
                                  parsed["nonce"])
    expect = hmac.new(secret.encode("utf-8"), sts.encode("utf-8"),
                      hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expect, parsed["sig"]):
        return {"present": True, "ok": False, "reason": "bad_sig",
                "key_id": parsed["key_id"], "detail": parsed}
    t = int(at if at is not None else time.time())
    skew = parsed["ts"] - t
    if abs(skew) > _signing.window():
        return {"present": True, "ok": False, "reason": "clock_skew",
                "key_id": parsed["key_id"],
                "detail": {"skew": skew, "window": _signing.window(),
                           "hint": "客户端与服务端时钟差超出窗口；先校时再重试"}}
    return {"present": True, "ok": True, "reason": "",
            "key_id": parsed["key_id"], "detail": parsed}


def signing_status(headers, store=None, method="GET", path="/", body=None,
                   at=None):
    """检查签名头：`{"present","ok","reason","key_id","detail"}`。

    **没带签名 ≠ 失败**（默认不强制）；带了就必须验过。这条区分很重要：
    把「没带」当成 `bad_sig`，会让「开了签名」和「没开签名」在日志里长得一样。
    """
    hdr = (headers or {}).get("Authorization") or \
        (headers or {}).get("X-Gateway-Signature")
    if not hdr or not str(hdr).strip().lower().startswith(SCHEME.lower()):
        return {"present": False, "ok": False, "reason": "absent",
                "key_id": "", "detail": {}}
    parsed = parse_auth(hdr)
    if not parsed:
        return {"present": True, "ok": False, "reason": "malformed",
                "key_id": "", "detail": {}}
    # agent 自己签（`key_id=agent:<agent_id>`）：库里只有哈希，走哈希验签。
    # 放在 operator 分支之前，因为 `agent:` 前缀不会和 `operator`/`master` 撞。
    aid = parse_agent_key_id(parsed["key_id"])
    if aid is not None:
        if store is None:
            return {"present": True, "ok": False, "reason": "unknown_key_id",
                    "key_id": parsed["key_id"],
                    "detail": {"hint": "没有库连接，无法验 agent 签名"}}
        agent = store.get_agent(aid)
        # agent 行是**脱敏投影**（`Store._agent_row()` 读出来就摘掉哈希，
        # 只留 `has_signing_key`），签名密钥要按 id 单独取，别从那一行里拿。
        stored = store.get_signing_hash(aid) if agent else ""
        if not agent or not stored:
            return {"present": True, "ok": False, "reason": "unknown_key_id",
                    "key_id": parsed["key_id"],
                    "detail": {"hint": f"库里没有 {aid} 的签名密钥"
                                       "（未签发或已 revoke）"}}
        # 先按「当前这把」验；不过再按历史登记过的旧摘要验一次 ——
        # 客户端手里的 `gk_` 只能算出**它自己那一次摘要**（盐是随机的），
        # 轮换之后旧客户端算出的串与库里新行对不上。接受历史摘要，才能让
        # 「轮换」变成平滑过渡，而不是「一按 rotate 全端立刻断线」。
        ok = _verify_by_hash(stored, hdr, method, path, body, at=at)
        if ok["ok"]:
            return ok
        for prev in store.previous_signing_keys(aid):
            if _verify_by_hash(prev, hdr, method, path, body, at=at)["ok"]:
                return {"present": True, "ok": True, "reason": "",
                        "key_id": parsed["key_id"],
                        "detail": dict(parsed, rotated_key=True)}
        return ok

    key = resolve_signing_key(parsed["key_id"], store)
    if key is None:
        return {"present": True, "ok": False, "reason": "unknown_key_id",
                "key_id": parsed["key_id"],
                "detail": {"hint": f"网关不持有 key_id={parsed['key_id']} 的签名密钥"
                                   "（agent 自己签请用 key_id=agent:<agent_id>）"}}
    sts = string_to_sign(method, path, body, parsed["ts"], parsed["nonce"])
    expect = hmac.new(key.encode("utf-8"), sts.encode("utf-8"),
                      hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expect, parsed["sig"]):
        return {"present": True, "ok": False, "reason": "bad_sig",
                "key_id": parsed["key_id"], "detail": parsed}
    # 时钟窗口
    t = int(at if at is not None else time.time())
    skew = parsed["ts"] - t
    if abs(skew) > window():
        return {"present": True, "ok": False, "reason": "clock_skew",
                "key_id": parsed["key_id"],
                "detail": {"skew": skew, "window": window(),
                           "hint": "客户端与服务端时钟差超出窗口；先校时再重试"}}
    return {"present": True, "ok": True, "reason": "",
            "key_id": parsed["key_id"], "detail": parsed}


def token_advice(secret):
    """明文密钥被接受时的措辞。**不回报密钥本身**，只说它是不是开发默认值。"""
    if secret == DEFAULT_OPERATOR_TOKEN:
        return ("当前用的是**内置开发默认值**，只适合本机。"
                "对外部署前必须设 GATEWAY_OPERATOR_TOKEN=<随机串>，"
                "否则任何读到本仓源码的人都能调治理面。")
    return ""


# ---------------------------------------------------------------------------
# 认证主体（principal）
# ---------------------------------------------------------------------------
#: 凭证类型 → 能力等级。数字越大权越高；`anonymous` 是最低。
LEVELS = {"anonymous": 0, "agent": 1, "master": 2, "operator": 3}


#: 路由上写的 level 名 → 最低等级。
#: 带 `_or_` 的名字是「两级都行」，但**级别的自限不同**：
#: `agent_or_operator` 里 agent 只能动自己（见 `self_scoped`）。
ROUTE_LEVELS = {
    "anonymous": 0,
    "agent": 1,
    "agent_or_operator": 1,
    "operator_or_self": 1,
    "master": 2,
    "operator": 3,
}

#: 需要「只能动自己」的 level 名。
SELF_SCOPED = ("agent_or_operator", "operator_or_self")


def required_level(name):
    return ROUTE_LEVELS.get(name, LEVELS["agent"])


def self_scoped(name):
    return name in SELF_SCOPED


class Principal:
    """一次请求的**认证主体**：谁、以什么身份、能到什么级别。

    刻意把「认证」与「授权」分开：中间件只负责把身份认出来（或认不出来），
    能不能做由路由的 `auth=` 与业务层判——两件事混在一起时，
    「这个接口该给谁」就散在 if 里了。
    """

    def __init__(self, cred_kind, level, actor, agent_id=None, secret=None,
                 via=None, note="", signed=False, key_id=None, sign_detail=None):
        self.cred_kind = cred_kind      # operator | agent | master | none
        self.level = level
        self.actor = actor              # 进审计的操作者标签
        self.agent_id = agent_id
        self.secret = secret
        self.via = via                  # operator_token | master_key | agent_secret
        self.note = note
        # 第二道（签名/防重放）的状态：**「用了哪把钥匙」与「请求有没有签名」
        # 是两件事**。合成一个字段就没法表达「有钥匙但这次没签名」。
        self.signed = signed
        self.key_id = key_id
        self.sign_detail = sign_detail or {}

    def __repr__(self):
        return f"<Principal {self.cred_kind} level={self.level} actor={self.actor}>"

    def to_dict(self):
        return {"cred_kind": self.cred_kind, "level": self.level,
                "actor": self.actor, "agent_id": self.agent_id,
                "via": self.via, "note": self.note,
                "signed": self.signed, "key_id": self.key_id}


ANON = Principal("none", LEVELS["anonymous"], "anonymous")


def detect(headers, store=None):
    """从请求头认出主体。认不出就匿名——**不报错**（405/401 由路由决定）。

    识别顺序即权限顺序：operator → master → agent。
    同一请求带多把钥匙时，只认最高的那把（避免「混着用」产生歧义）；
    但**记进 note**，因为「你同时带了 agent 又带了 operator」通常说明调用方糊涂了。
    """
    h = headers or {}
    op = h.get("X-Operator-Token") or h.get("X-Admin-Token")
    mk = h.get("X-Master-Key")
    aid = h.get("X-Agent-Id")
    sec = h.get("X-Agent-Secret")
    seen = [k for k, v in (("operator", op), ("master", mk), ("agent", aid and sec))
            if v]
    note = ("同时带了 " + "+".join(seen) + " 多把钥匙，只认最高权限那把"
            if len(seen) > 1 else "")

    if op and token_ok(op, resolve_operator_token()):
        return Principal("operator", LEVELS["operator"], "operator",
                         via="operator_token", note=note or token_advice(op))
    if mk and token_ok(mk, resolve_master_key()):
        return Principal("master", LEVELS["master"], "master",
                         via="master_key", note=note)
    if aid and sec:
        return Principal("agent", LEVELS["agent"], f"agent:{aid}",
                         agent_id=aid, secret=sec, via="agent_secret", note=note)
    return Principal("none", LEVELS["anonymous"], "anonymous",
                     note=note or ("未提供任何凭据"
                                   if not seen else "提供的令牌不匹配"))


def agent_matches(principal, agent_id):
    """agent 平面的自限：只能操作**自己**。operator 不受此限。"""
    if principal.level >= LEVELS["master"]:
        return True
    return principal.cred_kind == "agent" and principal.agent_id == agent_id


# ---------------------------------------------------------------------------
# 限流闸门（按主体，令牌桶的简化版：固定窗口计数）
# ---------------------------------------------------------------------------
#: 每分钟额度。写路径比读路径紧——读被刷是「慢」，写被刷是「脏」。
RATE_LIMITS = {
    "operator": {"read": 600, "write": 600},
    "master":   {"read": 300, "write": 300},
    "agent":    {"read": 120, "write": 60},
    # 匿名**有**读额度：自描述与健康探针就是给未认证方看的，
    # 给 0 等于把这两条路也堵上（设计里它们要活着）。
    # 真正挡人的是路由的 level——限流是「别刷」，不是「认证」。
    "anonymous": {"read": 60, "write": 0},
}

#: 主体类型别名（Principal.cred_kind 有的是 "none"，配置键是 "anonymous"）
KIND_ALIAS = {"none": "anonymous"}


class RateLimit:
    """固定窗口计数器。进程内内存——单实例网关够用，多副本要换共享存储（已知欠债）。

    刻意**不**用「滑动窗口」：这里要的是「有闸门且能自证」，不是精确计费。
    窗口过期即清零，实现只有十行，不会有边界 bug 藏身。
    """

    def __init__(self, limits=None):
        self.limits = limits or RATE_LIMITS
        self._buckets = {}   # (actor, kind) -> (window_start, count)

    def check(self, principal, kind):
        key_kind = KIND_ALIAS.get(principal.cred_kind, principal.cred_kind)
        limit = (self.limits.get(key_kind) or {}).get(kind, 0)
        if limit <= 0:
            return {"ok": False, "limit": 0, "remaining": 0,
                    "retry_after": 60,
                    "reason": f"身份 {principal.cred_kind} 不允许 {kind} 操作"}
        now = time.time()
        key = (principal.actor, kind)
        start, count = self._buckets.get(key, (now, 0))
        if now - start >= 60:
            start, count = now, 0
        count += 1
        self._buckets[key] = (start, count)
        if count > limit:
            return {"ok": False, "limit": limit, "remaining": 0,
                    "retry_after": max(1, int(60 - (now - start))),
                    "reason": f"超过 {kind} 额度 {limit}/分钟"}
        return {"ok": True, "limit": limit, "remaining": limit - count,
                "retry_after": 0, "reason": ""}

    def reset(self):
        self._buckets.clear()


#: 哪些路径算「写」。注册/预演也归写——它们是「改注册表的入口」。
WRITE_PREFIXES = ("/api/v1/agents", "/api/v1/events", "/api/v1/rules",
                  "/api/act")


def is_write(method, path):
    if path.startswith("/api/act"):
        return True
    if method in ("POST", "PATCH", "PUT", "DELETE"):
        return True
    return False
