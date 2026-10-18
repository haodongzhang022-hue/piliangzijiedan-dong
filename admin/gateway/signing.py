# -*- coding: utf-8 -*-
"""Agent 网关 · 请求签名与防重放（安全层第二道）。

Issue #34 第一轮做完的是「**有没有钥匙**」（认证）与「**钥匙能不能开这扇门**」
（授权）。但钥匙本身是**共享密钥直接放头里**——三个后果：

1. **中间人拿到一次请求就能重放**：把同样的头再发一遍，网关分不出是谁发的，
   也分不出是不是刚才那条。`POST /events` 尤其致命：重放一次 = 再扇出 500 条；
2. **密钥会随手漏进日志**：`X-Agent-Secret` 是明文头，任何一层访问日志、
   调试代理、浏览器插件都能把它抄走 —— 抄走就等于拿到那把钥匙；
3. **库被读走 = 全部钥匙被读走**：库里存的是哈希没错，但网关必须能**验**
   客户端发来的明文，而明文在链路上是裸的。

所以这一层解决的是「**密钥不上链路 + 请求不可重放**」：

    Authorization: Gateway-HMAC  key_id=<kid>, nonce=<hex>, ts=<epoch>, sig=<hex>
    ( GET )  string_to_sign = "GW-HMAC-v1\nMETHOD\nPATH\nsha256(body)\nTS\nNONCE"
    ( POST ) 同一串再补一段 \nsha256(body)，body 不裸露给中间人改

- 线路里**没有密钥**（sig 是 HMAC-SHA256，`hmac.compare_digest` 常数时间比对）；
- `ts` 超窗（默认 ±300s）直接拒 —— 拦住「录下来改天再放」；
- `nonce` 用过即废（进程内 + 可落库），同一窗口内重放直接拒；
- 密钥**按用途分离**：签名用一把，调治理面还另有 operator 令牌，
  一把泄漏不等于全线失守（撤单把即可，不用换全线）。

## 为什么 POST 把 body 哈希**附在里面**，而不是只哈希头

    string_to_sign = 头五行 + "\n" + sha256(body)

这样 body **不裸露在签名串里**（不占签名头长度），但改一个字节签名就对不上。
写这条时的第一版把 body 原文拼进去，POST 一跑签名头长到几 KB —— 头部也有现实上限。

**幂等保证**：签名头只依赖 (非密钥) 的全部输入 + 密钥，所以用同一套
(method/path/body/ts/nonce) 重算**必然**得到同一串 —— 客户端可自证、
服务端可复算，测试才能锁住（signal lights 组 2/3 就靠这条）。

## 什么不做

- **不做 TLS**：签名解决「密钥/body 不裸露 + 不可重放」，解决不了「内容被读」。
  但两者正交：签了名再套 TLS 是叠加，不是替代。见 docs/SECURITY.md §6。
- **不做密钥分级存储**：签名密钥仍然是网关自持库里的哈希 + 明文只发一次。
  上 KMS 是部署方的事。
- **不强制**：默认仍是「裸共享密钥也能用」（否则线上所有既有客户端当场全废）。
  但「开了签名 = 拒绝无签名请求」是**部署方的开关**，不是「兼容两种」——
  两种都收等于没开（Issue #34 的教训：显式降级会把失败变成悄悄成功）。
"""
import hashlib
import hmac
import os
import re
import secrets
import time

SCHEME = "Gateway-HMAC"
#: agent 自己签名的 key_id 前缀（`agent:<agent_id>`）。与 `agent_id` 同形不加前缀的话，
#: 从一条签名头看不出「这是 agent 在签」还是「这是 operator 用了别名的 key_id」。
AGENT_KEY_PREFIX = "agent:"
SCHEME_V1 = "GW-HMAC-v1"

#: 可解析的签名头。七个捕获组就能把一条头切干净（对接方在别的语言里也能照抄）。
#: 顺序固定、逗号可有可无 —— 宽松解析、严格校验：形状不对直接拒，不做猜测。
AUTH_RE = re.compile(
    r"^\s*" + SCHEME + r"\s+"
    r"key_id=(?P<key_id>[^,\s]+)\s*,?\s*"
    r"nonce=(?P<nonce>[A-Za-z0-9_\-]{8,64})\s*,?\s*"
    r"ts=(?P<ts>\d{9,12})\s*,?\s*"
    r"sig=(?P<sig>[0-9a-fA-F]{64})\s*$")

#: 时钟窗口（秒）。太紧会让时钟漂移的机器全挂，太松等于没拦。
DEFAULT_WINDOW = 300

#: nonce 保留时长：窗口的两倍 + 一点余量。窗口内的 nonce 全部要记着。
NONCE_TTL_SLACK = 60


def now():
    return time.time()


# ---------------------------------------------------------------------------
# 头的解析与生成（两端共用同一份文法 —— 不各写一遍）
# ---------------------------------------------------------------------------
def parse_auth(header):
    """把签名头解析成字段。不合法返回 None（**不做宽容猜测**）。

    返回 `{"key_id", "nonce", "ts", "sig", "canonical"}`
    `canonical` 是把字段按规范顺序拼回来的字符串 —— 测试用它验
    「解析 → 重组」往返一致（否则客户端和网关可能在悄悄用两种文法）。
    """
    m = AUTH_RE.match(header or "")
    if not m:
        return None
    d = m.groupdict()
    d["ts"] = int(d["ts"])
    d["sig"] = d["sig"].lower()
    d["canonical"] = build_auth(d["key_id"], d["nonce"], d["ts"], d["sig"])
    return d


def build_auth(key_id, nonce, ts, sig):
    return (f"{SCHEME} key_id={key_id}, nonce={nonce}, ts={int(ts)}, sig={sig}")


# ---------------------------------------------------------------------------
# 待签串（string-to-sign）
# ---------------------------------------------------------------------------
def body_digest(body):
    """体的摘要。`None`（无体）与 `{}`（空 JSON 对象）**刻意不同** —— 都算同一个
    摘要的话，一个「删掉体」的中间人就能把空体请求变成另一条合法请求。"""
    if body is None:
        return sha256_hex(b"")
    if isinstance(body, (bytes, bytearray)):
        raw = bytes(body)
    elif isinstance(body, str):
        raw = body.encode("utf-8")
    else:
        import json
        raw = json.dumps(body, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8")
    return sha256_hex(raw)


def signed_path(path, query=None):
    """把「请求行里的路径」还原成**够签**的形状：路径 + 排序后的 query。

    这是个真 bug 修在这里：签 `GET /x?a=1&b=2` 时若只签路径 `/x`，
    那么「改 query 换参数」就等于改了一条已被签名认可的请求 ——
    而反过来（只签路径、网关也按路径验）看起来「能用」，实则保护不到 query；
    更糟的是两边口径不一致时**所有带参数的 GET 一律 bad_sig**（实跑踩过：
    `GET /agents/<id>/messages?limit=5` 永远 401，不带参数就通）。

    所以口径是：**路径 + 排序后的 query 一起签**，两端都只从这一个函数取。
    query 为空时签的就是裸路径（不带多余的 `?`）。
    """
    plain = str(path or "/").split("#")[0].split("?")[0] or "/"
    if query is None:
        raw = str(path or "")
        raw = raw.split("#")[0]
        pairs = []
        if "?" in raw:
            import urllib.parse as _u
            pairs = [(k, vs[0]) for k, vs in
                     _u.parse_qs(raw.split("?", 1)[1], keep_blank_values=True).items()]
    elif isinstance(query, dict):
        pairs = [(k, v[0] if isinstance(v, (list, tuple)) else v)
                 for k, v in query.items()]
    elif isinstance(query, str):
        import urllib.parse as _u
        pairs = [(k, vs[0]) for k, vs in
                 _u.parse_qs(query, keep_blank_values=True).items()]
    else:
        pairs = []
    pairs = [(str(k), "" if v is None else str(v)) for k, v in pairs]
    if not pairs:
        return plain
    import urllib.parse as _u
    return plain + "?" + _u.urlencode(sorted(pairs))


def string_to_sign(method, path, body, ts, nonce, scheme=SCHEME_V1):
    """规范的待签串。**只有一处实现**，两端都从这里取 —— 各写一遍迟早分叉。

    `path` 可以是裸路径，也可以带 query；带 query 时按 `signed_path` 规范化
    （排序 + 单个 `?`），保证「同一个请求」在客户端与服务端算出同一串。
    """
    return "\n".join([scheme, method.upper(), signed_path(path), body_digest(body),
                      str(int(ts)), nonce])


def sha256_hex(raw):
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# 密钥（按用途分离，与 agent 凭据共用一套哈希存储）
# ---------------------------------------------------------------------------
SIGNING_KEY_RE = re.compile(r"^gk_[0-9a-f]{32}$")


def new_signing_key():
    """签发一把签名密钥。形状与 agent 凭据刻意**不同前缀**：
    `ak_` 是 agent secret，`gk_` 是签名密钥 —— 日志里一眼能分清是哪把，
    脱敏时不会漏摘其中一把（形状不同才能分别命中）。"""
    return "gk_" + secrets.token_hex(16)


def signing_required():
    """部署方开关：`GATEWAY_REQUIRE_SIGNING=1` 时，**没有有效签名就拒**。

    「要求签名」和「兼容两种」是两回事：两种都收等于没开。
    所以这里是二值的，且**只由部署方决定**（不是客户端自己声明）。
    """
    return (os.environ.get("GATEWAY_REQUIRE_SIGNING") or "").strip() in (
        "1", "true", "True", "yes", "on")


def window():
    try:
        return int(os.environ.get("GATEWAY_SIGN_WINDOW") or DEFAULT_WINDOW)
    except ValueError:
        return DEFAULT_WINDOW


def sign(secret, method, path, body=None, ts=None, nonce=None, key_id="local"):
    """服务端/客户端通用的签名函数。返回可解析的规范化头字符串。

    刻意做成模块级函数（不是方法）：测试要能用**同一把密钥、同一批输入**
    分别走「客户端路径」和「服务端复算路径」比对，两条路径都只能调这里。

    **agent 自签在这里自动收口**：`key_id=agent:<id>@<salt>` 且 `secret` 是明文
    `gk_` 时，自动把密钥换成 `key_digest(gk_, salt)` —— 也就是服务端库里那一行。
    不让调用方各自算，是因为「摘要还是明文」这件事只能有一处口径：
    客户端算错一步就是 `bad_sig`，而 `bad_sig` 的提示又指不到「你少了盐」。
    """
    aid = parse_agent_key_id(key_id)
    salt = parse_agent_salt(key_id)
    if aid and salt and str(secret or "").startswith("gk_"):
        secret = key_digest(secret, salt)
    ts = int(ts if ts is not None else now())
    nonce = nonce or secrets.token_hex(8)
    sts = string_to_sign(method, path, body, ts, nonce)
    sig = hmac.new(secret.encode("utf-8"), sts.encode("utf-8"),
                   hashlib.sha256).hexdigest()
    return build_auth(key_id, nonce, ts, sig)


def parse_agent_key_id(key_id):
    """`agent:<agent_id>` 或 `agent:<agent_id>@<salt>` → `<agent_id>`。

    与 `auth` 侧同一口径——放在这里是为了让**客户端**
    （`docs/examples/agent_client.py`、终端脚本）不必 import 服务端模块。
    """
    kid = str(key_id or "")
    if not kid.startswith(AGENT_KEY_PREFIX):
        return None
    aid = kid[len(AGENT_KEY_PREFIX):].split("@", 1)[0].strip()
    return aid or None


def parse_agent_salt(key_id):
    """`agent:<agent_id>@<salt>` → `<salt>`；没带盐返回 ""。

    盐为什么要出现在 `key_id` 里（而不是客户端随便取一个）：
    服务端库里那一行是 `salt$sha256(salt|gk_)`，**盐只存在服务端**。
    客户端要算出「同一串 HMAC 密钥」，就必须用它被签发时的那个盐。
    于是协议规定：`key_id=agent:<agent_id>@<salt>`，服务端按这个盐复算；
    盐对不上就 `bad_sig`（这正好也是「旧密钥已轮换」的判据）。

    `key_id` 的字符集由 `AUTH_RE` 决定（`[^,\s]+`），`:` 和 `@` 都在里面。
    """
    kid = str(key_id or "")
    if not kid.startswith(AGENT_KEY_PREFIX) or "@" not in kid:
        return ""
    return kid.rsplit("@", 1)[1].strip()


def resolve_agent_key_id(signing_key):
    """从一把**明文** `gk_` 反算 key_id —— 靠试盐：

    盐是随机串，没法从 `gk_` 反推；但它是**签发时**随 `gk_` 一起给出去的。
    所以正规路径是「签发时就记下 key_id」，这里只作为兜底不做猜测 ——
    猜不出就返回 None，让调用方明说「请带上 key_id=agent:<id>@<salt>」。
    """
    return None


def key_digest(secret, salt=None):
    """签名用的**密钥材料**：`salt$sha256(salt|secret)`（缺盐时随机生成）。

    为什么 agent 自签要用摘要当密钥、而不是拿 `gk_` 明文直接算 HMAC：

        服务端库里**只有哈希**（不落明文是纪律）。若客户端拿明文算 HMAC，
        服务端拿哈希复算，**永远对不上** —— 实跑就是 `bad_sig`。
        所以口径统一成「HMAC 的密钥 = 密钥的摘要」：客户端现算一次摘要，
        服务端用库里存的那一行（本来就是摘要）复算，两边取的是**同一串**。

    operator 那条路不受影响：部署方与网关**都持有明文**（env），
    直接拿明文当 HMAC 密钥，不需要摘要。两条路的差别写在
    `docs/AGENT-ONBOARDING.md` §6.6 的「agent 自签」小节。
    """
    return hash_secret(secret, salt)


def hash_secret(secret, salt=None):
    """与 `auth.hash_secret` 同一算法的**本地副本**（避免 signing ↔ auth 循环 import）。"""
    if not secret:
        return ""
    salt = salt or secrets.token_hex(8)
    h = hashlib.sha256((salt + "|" + secret).encode("utf-8")).hexdigest()
    return f"{salt}${h}"


def signing_material(signing_key="", agent_id="", salt=""):
    """选「用哪把钥匙签」并返回 `(key_id, key)`。

    三条路，优先级是硬的：

        1. `gk_` + `agent_id` + `salt` → `key_id = agent:<id>@<salt>`，
           HMAC 密钥 = `key_digest(gk_, salt)`（服务端库里那行就是这个）
        2. 其它非空密钥              → 原样当 HMAC 密钥，key_id 由 `sign_key_id` 决定
        3. `ak_`（agent 凭据）        → `(None, None)`：网关不认它当签名密钥，
           硬签只会拿到 `unknown_key_id`，提示还会把人指去 operator 的密钥。
           **密钥用错地方，要在发请求之前就说清。**

    `salt` 从哪来：注册 / 轮换响应里 `credential.key_id` 直接给整串
    （`agent:<id>@<salt>`），对接方存下来即可，不用自己拼。
    """
    sk = (signing_key or "").strip()
    if not sk:
        return (None, None)
    aid = (agent_id or "").strip()
    salt = (salt or "").strip()
    if str(sk).startswith("gk_"):
        if not aid:
            # 明文 agent 密钥但不知道是谁 → 不发请求，先说清怎么给
            return (None, None)
        if not salt:
            # 没有盐就算不出服务端那串；由调用方把 key_id 里的 `@salt` 传进来
            return (None, None)
        return (f"{AGENT_KEY_PREFIX}{aid}@{salt}", key_digest(sk, salt))
    if str(sk).startswith("ak_"):
        return (None, None)
    if aid:
        return (AGENT_KEY_PREFIX + aid, sk)
    return (sk, sk)


def verify(secret, header, method, path, body=None, window_s=None, at=None):
    """验签。返回 `{"ok": bool, "reason": str, "detail": {...}}`。

    失败原因**分类**而不是笼统 false：对接方要靠它决定重试策略 ——
    `clock_skew` 去校时（客户端钟不对）、`replay` 换 nonce、
    `bad_sig` 去换密钥，三者的修法完全不同。混成一个 `False` 就得靠人猜。
    """
    parsed = parse_auth(header)
    if not parsed:
        return {"ok": False, "reason": "malformed",
                "detail": {"hint": f"签名头形状应为 `{build_auth('kid','nonce',0,'0'*64)}`"}}
    w = int(window_s if window_s is not None else window())
    t = int(at if at is not None else now())
    skew = parsed["ts"] - t
    if abs(skew) > w:
        return {"ok": False, "reason": "clock_skew",
                "detail": {"skew": skew, "window": w, "ts": parsed["ts"],
                           "server_ts": t,
                           "hint": "客户端与服务端时钟差超出窗口；先校时再重试"}}
    sts = string_to_sign(method, path, body, parsed["ts"], parsed["nonce"])
    expect = hmac.new(secret.encode("utf-8"), sts.encode("utf-8"),
                      hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expect, parsed["sig"]):
        return {"ok": False, "reason": "bad_sig",
                "detail": {"hint": "签名不匹配：确认用的是同一把密钥、"
                                   "同一串待签文本、同一份 body"}}
    return {"ok": True, "reason": "", "detail": parsed}


# ---------------------------------------------------------------------------
# 防重放：nonce 用过即废
# ---------------------------------------------------------------------------
class NonceStore:
    """已用 nonce 的窗口。口子有两条：判定「重复」与「记住」。

    刻意**不**用集合无脑堆：窗口内每次都剪掉过期的，内存有界。
    `_used` 也支持从库（`gw_signature_used` 表）重新装填 —— 多副本部署时
    单靠内存各算各的，等于没防（这条写进 docs/SECURITY.md §6）。
    """

    def __init__(self, ttl=None, store=None):
        self.ttl = int(ttl or (window() + NONCE_TTL_SLACK))
        self.store = store
        self._used = {}          # key_id -> {nonce: ts}

    def _prune(self, key_id, at):
        d = self._used.get(key_id) or {}
        dead = [n for n, ts in d.items() if at - ts > self.ttl]
        for n in dead:
            d.pop(n, None)
        self._used[key_id] = d
        return d

    def seen(self, key_id, nonce, at=None):
        at = at or now()
        return nonce in self._prune(key_id, at)

    def remember(self, key_id, nonce, ts=None):
        at = now()
        d = self._prune(key_id, at)
        d[nonce] = int(ts or now())
        if self.store is not None:
            try:
                self.store.remember_nonce(key_id, nonce, d[nonce])
            except Exception:      # 库不可用不该让请求挂掉——内存这层仍在挡
                pass

    def hydrate(self):
        """从库把窗口内的 nonce 装回来（进程重启不丢防重放）。"""
        if self.store is None:
            return 0
        try:
            rows = self.store.used_nonces(since=now() - self.ttl)
        except Exception:
            return 0
        for r in rows:
            self._used.setdefault(r["key_id"], {})[r["nonce"]] = r["used_at"]
        return len(rows)

    def reset(self):
        self._used.clear()
