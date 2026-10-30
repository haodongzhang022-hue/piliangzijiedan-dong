# -*- coding: utf-8 -*-
"""Agent 网关 · 密钥分级与统一脱敏出口。

Issue #37 那句「虽然是模拟的钥匙，但仍不能到处传播」——问题不在「这把钥匙
能不能被猜」，而在**一把钥匙会被几个地方同时用到、能被几种角色读到**。
散在各处各摘一次字段，迟早漏一条（漏过一次，就在幂等注册分支上）。

所以这里做两件事，都是「收口」而不是「加校验」：

## 一、密钥分级（`TIERS`）

| 级 | 名字 | 谁能读 | 为什么要分级 |
|---|---|---|---|
| 0 | `public`   | 匿名 | 本来就该公开（接口清单、规模） |
| 1 | `internal` | agent 本人 | 自己那把钥匙的指纹 —— 对账要用，但不能给别人 |
| 2 | `secret`   | 只在签发那一次的响应里 | 明文 `ak_` / `gk_`，落地即不可再读 |

判据分两段（见 `tier_of`）：**登记过的按登记，没登记的看值**。
第一版写成「没登记 = secret」，结果 `ok` / `verdict` / `note` 全被抹成 `***` ——
输出连「成功没有」都读不出来。白名单要防的是**值**，不是**名字**。

## 二、一个出口（`scrub()`）

    scrub(obj, allow=("public", "internal")) → 新对象

`allow` 是**这一次出口允许到哪一级**，不是「要摘掉哪些字段」。
加一条返回路径时默认就是最严的那档，想放宽必须显式写出来 ——
这样「漏摘」在代码里是一处显眼的 `allow=`，而不是一个没人注意的缺行。

第三件是 `tripwire()`：把明文密钥的形状（`ak_` + 32 hex、`gk_` + 32 hex）
在**出口处**再扫一遍。它是最后一道，不是第一道：正常路径都不该需要它，
留着是因为「正常路径」这个假设曾经错过一次。
"""
import os
import re

#: 级 → 数字。数字只用于比较「够不够」，不对外暴露。
TIERS = {"public": 0, "internal": 1, "secret": 2}

#: 已登记字段的级别。**没登记的按「看值定」处理**（见 `tier_of`）。
#:
#: 为什么不是「没登记 = secret」：那样 `ok` / `verdict` / `note` 会被抹成
#: `***`，输出连「成功没有」都读不出来。白名单要防的是**值**，不是**名字**。
FIELD_TIER = {
    "ok":                 "public",
    "error":              "public",
    "note":               "public",
    "hint":               "public",
    "reason":             "public",
    "summary":            "public",
    "verdict":            "public",
    "detail":             "public",
    "planned":            "public",
    "batch":              "public",
    "count":              "public",
    "total":              "public",
    "messages":           "public",
    "overview":           "public",
    "field":              "public",
    "usage":              "public",
    "rules":              "public",
    "plan":               "public",
    "results":            "public",
    "request":            "public",
    "mode":               "public",
    "security":           "public",
    "audit_chain":        "public",
    "audit":              "public",
    "signing":            "public",
    "ssrf":               "public",
    "notify":             "public",
    "probe":              "public",
    "time":               "public",
    "gateway":            "public",
    "version":            "public",
    "api_prefix":         "public",
    "endpoints":          "public",
    "method":             "public",
    "path":               "public",
    "desc":               "public",
    "auth":               "public",
    "level":              "public",
    "limit_range":        "public",
    "modes":              "public",
    "rate":               "public",
    "principal":          "public",
    "cred_kind":          "public",
    "actor":              "public",
    "via":                "public",
    "signed":             "public",
    "signature":          "public",
    "present":            "public",
    "key_id":             "public",
    "blocked":            "public",
    "dispatched":         "public",
    "skipped_inactive":   "public",
    "removed":            "public",
    "created":            "public",
    "rejected":           "public",
    "idempotent":         "public",
    "dry_run":            "public",
    "pruned_nonces":      "public",
    "keep_sec":           "public",
    "rule":               "public",
    "state":              "public",
    "state_normalized":   "public",
    "degraded":           "public",
    "stages":             "public",
    "limits":             "public",
    "admit":              "public",
    "hit":                "public",
    "endpoint_error":     "public",
    "seq":                "public",
    "at":                 "public",
    "action":             "public",
    "subject":            "public",
    "prev_hash":          "public",
    "hash":               "public",
    "chain_anchor":       "public",
    "unchained_count":    "public",
    "checked":            "public",
    "broken_at":          "public",
    "keyed":              "public",
    "head":               "public",
    "configured":         "public",
    "channel":            "public",
    "enabled_env":        "public",
    "last":               "public",
    "event":              "public",
    "agent_id":           "public",
    "name":               "public",
    "project":            "public",
    "tenant":             "public",
    "endpoint":           "public",
    "caps":               "public",
    "meta":               "public",
    "created_at":         "public",
    "updated_at":         "public",
    "rotated_at":         "public",
    "msg_id":             "public",
    "event_type":         "public",
    "payload":            "public",
    "status":             "public",
    "attempt":            "public",
    "agents":             "public",
    "target":             "public",
    "need":               "public",
    "have":               "public",
    "secret_fp":          "internal",
    "signing_key_fp":     "internal",
    "has_secret":         "internal",
    "has_signing_key":    "internal",
    "credential":         "internal",
    "subscriptions":      "internal",
    "sub_id":             "internal",
    "match":              "internal",
    "credentials":        "secret",
    "secret":             "secret",
    "signing_key":        "secret",
    "_signing_key_salt":  "secret",
}

#: 明文密钥形状。**只用于出口兜底扫描**，认证不依赖它（认证走哈希比对）。
PLAIN_SECRET_RE = re.compile(r"\b(?:ak|gk)_[0-9a-f]{32}\b")

#: 脱敏后的占位。保留「有这么个字段」，去掉「值是什么」——
#: 直接从响应里删掉字段会让调用方以为「网关没这个概念」。
MASK = "***redacted***"


def tier_of(field, value=None):
    """这个字段属于哪一级。

    **登记的按登记，没登记的按值定** —— 这条是刻意的，而且是踩过一次才改的：

    一开始「没登记 = secret」，结果 `ok` / `verdict` / `note` 这些措辞字段
    全被抹成 `***`，输出连「成功没有」都读不出来。白名单该防的是**值**，
    不是**名字**：如果这个值是明文密钥的形状，它就该被抹；不是，就不该。

    于是先看名字（登记过的按登记），再看值（`PLAIN_SECRET_RE` +
    `_SECRETISH_FIELD`）。两条都不命中 → `public`。这与 `tripwire()` 是同一个判据，
    不会出现「这里认、那里不认」。
    """
    if field in FIELD_TIER:
        return FIELD_TIER[field]
    if isinstance(value, str):
        if PLAIN_SECRET_RE.search(value):
            return "secret"
        # 哈希/盐的形态：`salt$digest`，或一眼是摘要串。这类值不能出接口，
        # 但**不需要登记字段名** —— 否则每加一个带哈希的字段就要改一次白名单。
        if "$" in value and len(value) >= 32:
            return "secret"
    if isinstance(field, str) and _SECRETISH_FIELD.search(field):
        return "secret"
    return "public"


#: 「名字一看就是密钥」的那类字段（没登记时的兜底）。
#: 前缀匹配而不是全名单：`signing_key` / `signing_key_hash` / `own_signing_key_v2`
#: 都该被它抓住 —— 全名单只能抓住写下来的那几个。
_SECRETISH_FIELD = re.compile(
    r"(^|_)(secret|secrets|key|keys|token|password|passwd|salt|sig|signature)($|_)",
    re.IGNORECASE)


def allowed(field, allow=("public",), value=None):
    """这个字段能不能出现在 `allow` 这档出口里。"""
    top = max((TIERS.get(a, 0) for a in allow), default=0)
    return TIERS[tier_of(field, value)] <= top


def scrub(obj, allow=("public",)):
    """按出口档位脱敏。**白名单生效**：

    - 级内字段原样保留；
    - 级外字段**留名字、换值**为 `MASK`（不删键：调用方要能看出「有这回事」）；
    - 递归进 dict/list。

    `allow` 默认最严（只 public）：新加一条返回路径时，写不出 `allow=`
    就等于自动最严 —— 「忘了脱敏」在代码里表现为「少给了个字段」，看得见。
    """
    top = max((TIERS.get(a, 0) for a in allow), default=0)
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if TIERS[tier_of(k, v)] <= top:
                out[k] = scrub(v, allow)
            else:
                out[k] = MASK
        return out
    if isinstance(obj, (list, tuple)):
        return [scrub(v, allow) for v in obj]
    return obj


def strict():
    """严格脱敏模式（`GATEWAY_STRICT_SCRUB=1`）。

    开会让每个响应在出口处被 `tripwire()` 扫一遍 —— 判据存在但平时不跑，
    等于「有条断言，只是没人执行它」。默认关：这是一份自检的开销，
    不该让所有部署替它付；但信号灯与「上线前自查」应当打开。
    """
    return str(os.environ.get("GATEWAY_STRICT_SCRUB") or "").strip().lower() in (
        "1", "true", "yes", "on")


def tripwire(obj):
    """出口兜底扫描：还有没有明文密钥的形状漏出来。返回命中的字段路径列表。

    由 `strict()`（`GATEWAY_STRICT_SCRUB=1`）在出口中间件里决定扫不扫 ——
    它要遍历整个响应体，常态下不该付这份钱；但判据必须存在，
    否则「我们把明文都摘干净了」就只是一句自述。
    但**判据必须存在**：一份「我们把明文都摘干净了」的自述，和一条扫得出来的断言，
    差别是前者会随着代码演进悄悄变假。
    """
    hits = []

    def walk(node, path):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(node, (list, tuple)):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")
        elif isinstance(node, str) and PLAIN_SECRET_RE.search(node):
            hits.append(path)

    walk(obj, "")
    return hits
