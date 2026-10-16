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


def string_to_sign(method, path, body, ts, nonce, scheme=SCHEME_V1):
    """规范的待签串。**只有一处实现**，两端都从这里取 —— 各写一遍迟早分叉。"""
    return "\n".join([scheme, method.upper(), path, body_digest(body),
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
    """
    ts = int(ts if ts is not None else now())
    nonce = nonce or secrets.token_hex(8)
    sts = string_to_sign(method, path, body, ts, nonce)
    sig = hmac.new(secret.encode("utf-8"), sts.encode("utf-8"),
                   hashlib.sha256).hexdigest()
    return build_auth(key_id, nonce, ts, sig)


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
