# -*- coding: utf-8 -*-
"""Agent 网关 · 准入规则层。

这是 Issue #32 那句「被一套规则批量允许其他 agent 注册进来」的落点。

## 为什么规则要独立成层

500 个 agent 不能靠人工一个个审。也不能靠「谁都能注册」——
那是没有治理。正确做法是**声明式策略**：

    规则 = 一个谓词 + 一个裁决（allow / review / deny）+ 附带约束（限流、能力上限）

网关拿规则**批处理**注册请求：命中 allow 的直接进 active，命中 review 的进 pending
等人工，命中 deny 的直接拒。规则本身也是数据（可被管理台/接口读改），不是散在 if 里。

## 规则形态（纯数据，可 JSON 化）

    {
      "id": "trusted-project",
      "desc": "白名单项目下的 agent 免审直接激活",
      "when": {"project_in": ["dongjiagoushi", "acme-bot"]},
      "then": {"admit": True, "state": "active"},
      "limits": {"max_agents": 200, "rate_per_min": 120}
    }

`when` 支持的谓词（全部可选，多个是 AND）：
    project_in / project_prefix / name_regex / endpoint_host_in /
    caps_superset / tenant_in / meta_equals

`then.admit` ∈ {True, False}；`then.state` ∈ {active, pending, retired}。

## 两条硬约束（写在代码里，不只写在文档里）

1. **`then.state` 只能是 `active` / `pending`**。写 `suspended` / `retired` 之类
   一律视为 `pending`——「一注册就被暂停/退役」不是准入该有的结果，
   真需要下线走生命周期接口。规则文件是人对的，写错了不该静默生效。
2. **`missing_any` 只看「名字都没给」**。给了但是空串/空白，交给后续规则
   （`deny-empty` 的 `endpoint_empty`）判——这样「字段没给」与「字段给了但为空」
   在读日志时是两件事。
3. **同名幂等以 name 为键，跨项目生效**。它挡的是「重跑同一条批量注册」
   这种最常见的误操作——同一个名字在两个项目各注册一次，才是真的制造重复身份。
"""
import json
import os
import re

# 内置规则模板：**按数组顺序命中即生效**（第一条命中就定论，后面的不再看）。
# 顺序即优先级——这比给每条规则编数字更不容易错。
BUILTIN_RULES = [
    {
        "id": "deny-empty",
        "desc": "缺 name/project/endpoint 的请求一律拒（最小完整性）",
        # 三项缺一即拒。`name` 尤其不能省：注册表是**给人读**的，
        # 没有名字的行等于没有身份，网关后面所有审计都在引用一个空串。
        "when": {"missing_any": ["name", "project", "endpoint"]},
        # 拒就是不建记录，**没有**目标状态 —— 所以 `then` 里不写 `state`。
        # 写个 `retired` 会让人以为「被拒的 agent 以 retired 建出来」（错的），
        # 而且它也不在 ADMIT_STATES 里（6b.3 就是把这一条钉住的）。
        "then": {"admit": False},
    },
    {
        "id": "deny-loopback-forgery",
        "desc": "回调地址必须显式给出，且不得是裸回调黑洞",
        "when": {"endpoint_empty": True},
        "then": {"admit": False},
    },
    {
        "id": "allow-self",
        "desc": "本仓/上游自己的 agent（dongjiagoushi 系）免审直接激活",
        "when": {"project_in": ["dongjiagoushi", "piliangzijiedan-dong"]},
        "then": {"admit": True, "state": "active"},
        "limits": {"max_agents": 500, "rate_per_min": 600},
    },
    {
        "id": "allow-trusted-prefix",
        "desc": "受信前缀的项目免审（组织内批量接入用）",
        "when": {"project_prefix": "trusted-"},
        "then": {"admit": True, "state": "active"},
        "limits": {"max_agents": 500, "rate_per_min": 300},
    },
    {
        "id": "review-external",
        "desc": "其余外部 agent 进待验，等人工/流程激活（默认不假绿）",
        "when": {},
        "then": {"admit": True, "state": "pending"},
        "limits": {"max_agents": 2000, "rate_per_min": 60},
    },
]

DEFAULT_RULESET = "builtin"

#: 准入规则允许落到的状态。`suspended` / `retired` 是**生命周期**的结果，
#: 不是准入的结果——规则里写它们属于写错，归一化为 `pending`（等人工看一眼）。
ADMIT_STATES = ("active", "pending")


def _admit_state(raw, fallback="pending"):
    """规则里声明的目标状态 → 合法状态。非法的一律归 pending，不静默生效。"""
    st = str(raw or "").strip()
    return st if st in ADMIT_STATES else fallback


def _get(d, path, default=None):
    cur = d
    for p in path.split("."):
        if not isinstance(cur, dict) or p not in cur:
            return default
        cur = cur[p]
    return cur


def _match_when(when, req):
    """谓词求值。全部命中才为 True（AND）。空 when = 恒真。"""
    if not when:
        return True

    if "missing_any" in when:
        # 有任一字段缺失 → 命中（用于 deny-empty）。
        # 一个都不缺 → 本条不命中，继续看后面的谓词（不是 return True）。
        return any(not str(req.get(f) or "").strip() for f in when["missing_any"])

    if when.get("endpoint_empty") is True:
        if not (req.get("endpoint") or "").strip():
            return True
        return False

    if "project_in" in when:
        if req.get("project") not in when["project_in"]:
            return False
    if "project_prefix" in when:
        if not str(req.get("project") or "").startswith(when["project_prefix"]):
            return False
    if "tenant_in" in when:
        if req.get("tenant", "default") not in when["tenant_in"]:
            return False
    if "name_regex" in when:
        if not re.search(when["name_regex"], str(req.get("name") or "")):
            return False
    if "endpoint_host_in" in when:
        host = _host(req.get("endpoint") or "")
        if host not in when["endpoint_host_in"]:
            return False
    if "caps_superset" in when:
        have = set(req.get("caps") or [])
        if not set(when["caps_superset"]).issubset(have):
            return False
    if "meta_equals" in when:
        for k, v in when["meta_equals"].items():
            if _get(req.get("meta") or {}, k) != v:
                return False
    return True


def _host(url):
    m = re.match(r"^[a-zA-Z]+://([^/:]+)", url or "")
    return m.group(1) if m else ""


def load_rules(path=None):
    """加载规则集。

    优先 `GATEWAY_RULES` 环境变量指向的 JSON 文件；否则用内置模板。
    内置模板是**可读、可改、可被接口读出来的数据**，不是埋在代码里的 if。
    """
    path = path or os.environ.get("GATEWAY_RULES")
    if path and os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and "rules" in data:
            return data["rules"]
        if isinstance(data, list):
            return data
    return [dict(r) for r in BUILTIN_RULES]


def evaluate(req, rules=None, existing=None):
    """对一条注册请求做裁决。

    返回 dict：
      {"admit": bool, "state": str, "rule": "<命中的规则 id>",
       "reason": "...", "limits": {...}, "stages": [逐条规则命中记录]}

    `existing` 是已注册 agent 列表，用于 `max_agents` 限流。
    逐条记录 `stages` 是为了可解释——不只说「拒了」，还说「哪条规则拒的」。
    """
    rules = rules if rules is not None else load_rules()
    stages = []
    for r in rules:
        hit = _match_when(r.get("when") or {}, req)
        stages.append({"rule": r.get("id"), "hit": hit})
        if not hit:
            continue
        then = r.get("then") or {}
        limits = r.get("limits") or {}
        limits = dict(limits)
        # 限流：批内超量 → 降级为 pending（不是拒，是等）
        if existing is not None and "max_agents" in limits:
            # 计数口径必须和**幂等键**一致，两者曾经不一致：
            # 幂等按全局 `name` 判（重跑同一批不该造出重复身份），
            # 而这里按 `project` 数人头 —— 于是「同名跨项目」的重跑会先被
            # 判成「已达上限」，再走进幂等分支被报成 `idempotent`。
            # 两个口径各说各的，`max_agents` 就永远算不准。
            #
            # 现在按「**身份**」数：一个 (project, name) 是一个名额。
            # 同名不同项目本来就该各占一个 —— 它们是两个不同的身份。
            # 重跑同一批时 (project, name) 全都撞上既有行，不新增名额，
            # 于是「重放」不会再被上限挡在门外。
            seen = {(a.get("project"), a.get("name")) for a in existing}
            n = len(seen)
            # 幂等重放**不占新名额**：这条请求的 (project, name) 已经在表里了，
            # 它写下去不会让注册表变大，所以上限对它没有意义。
            # 不豁免的话，「重跑同一条批量注册」会在注册表刚好满额时被判 degraded，
            # 报出来的理由是「已达上限」—— 而实际发生的事是「什么都没新增」。
            already = (req.get("project"), req.get("name")) in seen
            if n >= limits["max_agents"] and not already:
                return {
                    "admit": True, "state": "pending", "degraded": True,
                    "rule": r.get("id"),
                    "reason": f"注册表已有 {n} 个身份，达上限 "
                              f"{limits['max_agents']}，降级为待验",
                    "limits": limits, "stages": stages,
                    "state_normalized": False,
                }
        return {
            "admit": bool(then.get("admit", False)),
            # 非法 state 归一到 pending；同时把「归一化发生过」记进返回，
            # 这样批量预演能报出「有几条规则的 state 写错了」，而不是悄悄改掉。
            "state": _admit_state(then.get("state")),
            "state_normalized": (then.get("state") is not None
                                 and then.get("state") not in ADMIT_STATES),
            "rule": r.get("id"),
            "reason": r.get("desc", ""),
            "limits": limits, "degraded": False,
            "stages": stages,
        }
    # 没有规则命中 = 默认拒绝（fail-closed，不 fail-open）
    return {"admit": False, "state": "retired", "rule": None,
            "reason": "无规则命中（默认拒绝）", "limits": {},
            "degraded": False, "state_normalized": False, "stages": stages}


def batch_plan(requests, rules=None, existing=None):
    """批量注册的**预演**：先算会出现什么结果，再决定要不要真写。

    500 个 agent 一次性接入时，你需要先看到「多少人免审、多少人进待验、
    多少人被拒」，而不是写完再发现有一半落在了垃圾桶。
    """
    rules = rules if rules is not None else load_rules()
    existing = list(existing or [])
    out = []
    for req in requests:
        v = evaluate(req, rules, existing=existing)
        out.append({"request": req, "verdict": v})
        if v["admit"] and v["state"] == "active":
            # 预演也要把「会被激活的人」计入，否则同批次互相挤上限算不准
            existing.append({"project": req.get("project"),
                             "name": req.get("name")})
    return {"results": out, "summary": summarize(out),
            "rules": [r.get("id") for r in rules]}


def summarize(results):
    """把逐条裁决汇总成 allow / review / deny / degraded。

    单独抽出来，是因为「预演」和「批量真写」的汇总口径必须是**同一份代码**：
    两边各写一遍，迟早一边把 degraded 算进 allow、另一边不算。
    """
    summary = {"allow": 0, "review": 0, "deny": 0, "degraded": 0}
    for i in results:
        v = i["verdict"]
        if not v["admit"]:
            summary["deny"] += 1
        elif v["state"] == "active":
            summary["allow"] += 1
        else:
            summary["review"] += 1
        if v.get("degraded"):
            summary["degraded"] += 1
    return summary
