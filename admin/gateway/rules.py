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
        "when": {"missing_any": ["name", "project", "endpoint"]},
        "then": {"admit": False, "state": "retired"},
    },
    {
        "id": "deny-loopback-forgery",
        "desc": "回调地址必须显式给出，且不得是裸回调黑洞",
        "when": {"endpoint_empty": True},
        "then": {"admit": False, "state": "retired"},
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
            n = sum(1 for a in existing if a.get("project") == req.get("project"))
            if n >= limits["max_agents"]:
                return {
                    "admit": True, "state": "pending",
                    "rule": r.get("id"),
                    "reason": f"项目 {req.get('project')} 已达上限 "
                              f"{limits['max_agents']}，降级为待验",
                    "limits": limits, "degraded": True, "stages": stages,
                }
        return {
            "admit": bool(then.get("admit", False)),
            "state": then.get("state", "pending"),
            "rule": r.get("id"),
            "reason": r.get("desc", ""),
            "limits": limits,
            "stages": stages,
        }
    # 没有规则命中 = 默认拒绝（fail-closed，不 fail-open）
    return {"admit": False, "state": "retired", "rule": None,
            "reason": "无规则命中（默认拒绝）", "limits": {}, "stages": stages}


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
    summary = {"allow": 0, "review": 0, "deny": 0, "degraded": 0}
    for i in out:
        v = i["verdict"]
        if not v["admit"]:
            summary["deny"] += 1
        elif v["state"] == "active":
            summary["allow"] += 1
        else:
            summary["review"] += 1
        if v.get("degraded"):
            summary["degraded"] += 1
    return {"results": out, "summary": summary, "rules": [r.get("id") for r in rules]}
