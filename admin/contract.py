# -*- coding: utf-8 -*-
"""管理台 · Wire v1：给 agent 读的信息层。

## 这一层解决什么

管理台原本是**给人看的**：HTML 里一堆 `<table>` 和缩进。
但 Issue #32 后面要把这块接进自动化链路——**agent 来读**。
人能从版式里补全语义（哪列是状态、这个数是好是坏、这块是不是缺数据）；
agent 读 JSON 读不到这些，只能猜，而猜错就是一次错误决策。

所以每个页面在**人看的区块**之外，再投影出一份**机器读的信息层**：

    text  一行一条事实，"键：值" 形态，可直接 `grep` / 正则提取
    facts 结构化事实 `[{k, v, unit, status, note}]`
    regex 该页的正则模式抄本：想取哪个字段，照这条写
    cmds  本页可执行动作的正则模式（与 admin.order 同一事实源）

## 三条纪律

1. **单一事实源**。信息层由区块（Block）投影出来，不另写一份数据。
   谁改区块，信息层跟着变；不会出现「页面和接口说的不一样」。
2. **不许假绿**。事实的 `status` 只有 ok/warn/error/off 四态，
   空数据一律 warn，缺数据一律 error——不做「看起来正常」的默认值。
3. **切分只认自己的 marker**。文本用 `键：值`（全角冒号）而不是 markdown 表格，
   就是因为要能被 agent 用一条正则切干净，也不与人看的版式耦合。

## 文本块的形状（wire v1）

    # 管理台 · 契约 v1
    @@page gateway
    @title 接入网关
    @source self
    @avail yes
    @@section 接入总览
    @kv agent 总数：0
    @kv 订阅总数：0
    @@note warn 注册表为空——还没有 agent 接进来。
    @@table 状态分布 headers=状态|数量 rows=2
    @row pending|1
    @@cmd dispatch.scan POST /api/act "触发上游调度中枢扫一轮事件源"
    @@endpage

前缀固定两字符宽（`@@`），正文永远在**第一个全角冒号或竖线**处切开——
这样解包不需要懂我们的版式，只需要懂这五个标记。
"""
import json
import re

WIRE_SCHEMA = "admin.wire/v1"

# ---- 状态四态 -----------------------------------------------------------
# 刻意**不**叫「颜色」：这是语义，不是样式。渲染层自己决定怎么画。
STATUS_ORDER = {"error": 0, "warn": 1, "ok": 2, "off": 3}

MARKS = ("@@page", "@title", "@source", "@avail", "@@section", "@kv",
         "@@note", "@@table", "@row", "@@cmd", "@@link", "@@endpage")

# 页级状态：把「连不连得上上游」摊成一个可判断的词，而不是让人去猜布尔值。
SRC_SELF = "self"      # 本仓自持（网关/交付物页），不依赖上游
SRC_UPSTREAM = "upstream"
SRC_NONE = "none"      # 无源


def _s(v):
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, sort_keys=True, default=str)
    return str(v)


def _first_sentence(text):
    """取首句，最多 80 字。给事实表用的短摘要——长段落塞进 `key: value` 没人读。"""
    s = _s(text).replace("\n", " ").strip()
    for sep in ("。", "；", ". "):
        if sep in s:
            s = s.split(sep)[0] + (sep if sep == "。" else "")
            break
    return s[:80] + ("…" if len(s) > 80 else "")


def _cell(v):
    return _s(v).replace("|", "\\|").replace("\n", " ")


def _pat_for(label):
    """按标签猜一个能取到「值」的正则模式（取冒号后的部分，容忍全/半角空格）。"""
    return "^@kv %s\\s*[:：]\\s*(.*)$" % re.escape(label)


# ---------------------------------------------------------------------------
# Block → 信息层投影
# ---------------------------------------------------------------------------
def project(blocks, page=""):
    """把一页的区块投影成 facts / text / regex。

    返回 {"facts": [...], "text": "...", "regex": {...}}。
    """
    facts, text, regex = [], [], {}
    counters = {}

    def add(section, b, key, value, status="ok", note="", unit=""):  # noqa: ARG001
        # 键是「节.名」。节名与表名**指同一个东西**时不叠前缀 ——
        # `准入规则.rows` 比 `准入规则（批量放行靠这层）.准入规则.rows` 好用得多。
        # 「同名」的判据要**剥掉节名里的括注/空格**再比：
        # `准入规则（批量放行靠这层）` 与 `准入规则` 其实是同一个名字。
        bare = re.sub(r"[（(].*?[)）]", "", section or "").strip()
        k = key if (not section or key.startswith(section + ".")
                    or key.split(".", 1)[0] == bare) else f"{section}.{key}"
        f = {"k": k, "v": _s(value), "status": status, "note": note}
        if unit:
            f["unit"] = unit
        facts.append(f)
        # 值行**只放值**（外加一个状态标记），note 另起 `@note` 行。
        # 把 `# note` 塞在值后面，读起来像注释、解析起来是值的一部分——
        # 两边就会不一致（踩过，有 2.3 断言守着）。
        text.append(f"@kv {k}：{_s(value)}")
        # 值行**只放值**；note 另起 `@note` 行。把 `# note` 塞在值后面，
        # 读起来像注释、解析起来是值的一部分 —— 两边就不一致了（踩过，2.3 守着）。
        if note:
            text.append(f"@note {status} {k}：{note}")
        regex[k] = value if value is not None else ""

    def walk(bs, section=""):
        for b in bs:
            kind = b.get("kind")
            if kind == "section":
                text.append(f"@@section {b.get('title', '')}")
                walk(b.get("blocks") or [], b.get("title") or section)
            elif kind == "kv":
                for k, v in b.get("pairs") or []:
                    add(section, b, k, v)
            elif kind == "note":
                lvl = b.get("level", "info")
                st = {"info": "ok", "ok": "ok", "warn": "warn", "error": "error"}.get(lvl, "ok")
                text.append(f"@@note {lvl} {b.get('text', '')}")
                if lvl in ("warn", "error"):
                    # 提示也要能进事实表 —— 不然「这页有问题」只存在于人能看见的地方。
                    # 但正文不重复写进 `@kv`（上面 `@@note` 行已经有了，重复是噪音）；
                    # 事实表里只留一条可数的记录，值取首句，够 agent 判断和定位。
                    n = counters.setdefault(section or "_", 0) + 1
                    counters[section or "_"] = n
                    add(section, b, f"note{n}", _first_sentence(b.get("text", "")),
                        status=st, note=lvl)
            elif kind == "table":
                headers = [str(h) for h in b.get("headers") or []]
                rows = b.get("rows") or []
                # 表名本身就是键名的「名」；节名由 `add()` 前缀。
                # 但节名与表名**同名**时会叠成 `准入规则（…）.准入规则.rows`，
                # 那是个没人愿意写的正则。`add()` 里已经处理了「同名不叠」。
                label = b.get("title") or "table"
                text.append("@@table %s headers=%s rows=%d"
                            % (_s(label).replace(" ", "_"), "|".join(_cell(h) for h in headers),
                               len(rows)))
                for r in rows:
                    text.append("@row " + "|".join(_cell(c) for c in r))
                add(section, b, f"{label}.rows", len(rows),
                    status="ok" if rows else "warn",
                    note="" if rows else "空表")
            elif kind == "toolbar":
                for it in b.get("items") or []:
                    text.append('@@cmd %s %s "%s"' % (it.get("action"), it.get("method", ""),
                                                      _s(it.get("desc", it.get("label", "")))))
            elif kind == "link":
                text.append("@@link %s %s" % (b.get("label", ""), b.get("href", "")))
            elif kind == "handoff":
                add(section, b, "handoff", b.get("what", ""), status="warn",
                    note=b.get("where", ""))
                text.append("@@note warn 缺口：%s → %s" % (b.get("what", ""), b.get("where", "")))
            else:
                text.append("@@note warn 未知区块类型：%s" % kind)

    walk(blocks)

    return {"facts": facts, "text": "\n".join(text), "regex": regex}


# ---------------------------------------------------------------------------
# 信封
# ---------------------------------------------------------------------------
def envelope(page, status, blocks, source=SRC_NONE, page_desc="", order=0,
             page_regex=None, cmds=None, actions=None, available=True, **extra):
    """构造一页的 wire 信封。

    键名即契约。`ok` 与 `status` 并存是刻意的：
    自动化大多只想判 `ok`，但 `status` 才能区分「没源」和「源在但库没建表」。
    """
    proj = project(blocks, page)
    page_regex = dict(page_regex or {})
    page_regex.update(proj["regex"])
    title = extra.pop("title", None) or page
    env = {
        "wire": WIRE_SCHEMA,
        "page": page,
        "title": title,
        "desc": page_desc,
        "order": order,
        "status": status,
        "ok": status != "error",
        "available": bool(available),
        "source": source,
        "blocks": blocks,
        "facts": proj["facts"],
        "text": "\n\n@@page %s\n@title %s\n@source %s\n@avail %s\n%s\n@@endpage"
                % (page, title, source,
                   "yes" if available else "no", proj["text"]),
        "regex": page_regex,
        "cmds": list(cmds or []),
    }
    if actions is not None:
        env["actions"] = list(actions)
    env.update(extra)
    return env


def aggregate(pages, **extra):
    """把若干页信封合成管理台的 wire 文档（导航 + 全站事实索引）。"""
    facts = []
    for p in pages:
        for f in p.get("facts") or []:
            f = dict(f)
            f["page"] = p["page"]
            facts.append(f)
    # 顶层也要有 ok/status：自动化第一眼判的就是这个，不该逼它去翻 pages。
    # 口径：**只要有一页 error，整体就不是 ok** —— 「部分坏了」不该报绿。
    worst = "ok"
    for p in pages:
        if STATUS_ORDER.get(p["status"], 9) < STATUS_ORDER.get(worst, 9):
            worst = p["status"]
    out = {
        "wire": WIRE_SCHEMA,
        "console": "admin-console",
        "status": worst,
        "ok": worst != "error",
        "revision": {"v": 1, "note": "增字段不升版；删/改字段名才升 v2"},
        "nav": [{"page": p["page"], "title": p["title"], "status": p["status"],
                 "ok": p["ok"], "source": p["source"], "valid": p["available"]}
                for p in pages],
        "pages": pages,
        "facts": facts,
        "summary": {
            "pages": len(pages),
            "by_status": {st: sum(1 for p in pages if p["status"] == st)
                          for st in ("ok", "warn", "error", "off")},
            "facts": len(facts),
        },
    }
    out.update(extra)
    return out


def degraded(reason, wire_reason=None):
    """管理台自己坏掉时的降级文档。

    这条分支**必须存在**：不然自动化拿到 500 会去猜「是网络问题还是代码问题」。
    这里的规矩是——坏也要坏得有形状，`ok:false` + `reason` 给到，判就完了。
    """
    return {
        "wire": WIRE_SCHEMA,
        "console": "admin-console",
        "status": "error",
        "ok": False,
        "reason": wire_reason or "degraded",
        "message": reason,
        "nav": [],
        "pages": [],
        "facts": [],
        "summary": {"pages": 0, "by_status": {"ok": 0, "warn": 0, "error": 1, "off": 0},
                    "facts": 0},
    }


# ---------------------------------------------------------------------------
# 文本渲染（--wire-text / GET /api/state?format=text）
# ---------------------------------------------------------------------------
def to_wire_text(doc):
    if not doc.get("ok"):
        return "\n".join([
            "# 管理台 · 契约 v1",
            "@@console status=error reason=%s" % doc.get("reason", ""),
            "@message " + _s(doc.get("message", "")),
            "@@endconsole",
        ])
    out = ["# 管理台 · 契约 v1", "@@console"]
    for n in doc.get("nav") or []:
        out.append("@@page %s status=%s source=%s ok=%s valid=%s"
                   % (n["page"], n["status"], n["source"], str(n["ok"]).lower(),
                      str(n.get("valid", True)).lower()))
    out.append("@@endconsole")
    for p in doc.get("pages") or []:
        out.append(p["text"])
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 与「动作指令」层对接的辅助正则
# ---------------------------------------------------------------------------
#: 从 wire 文本里取某页某条事实的值：匹配 `^@kv 键：[空格]值`
#: 注意只用 `[ \t]` 与 `[^\n]`，**不用** `\s` / `.`：
#: 多行模式下 `\s` 会跨行吞，`@kv 键：`（空值）会把下一行吃成自己的值（踩过，有断言）。
FACT_LINE = r"^@kv[ \t]+(?P<key>[^:：\n]+?)[ \t]*[:：][ \t]*(?P<value>[^\n]*)$"
#: 从 wire 文本里取页头行
PAGE_LINE = r"^@@page[ \t]+(?P<page>\S+)[ \t]*(?P<attrs>[^\n]*)$"
#: 取 section 行
SECTION_LINE = r"^@@section[ \t]+(?P<title>[^\n]*)$"
#: 取表格行（值里若含 `\|` 需自行反转义）
ROW_LINE = r"^@row[ \t]+(?P<cells>[^\n]*)$"

FACT_RE = re.compile(FACT_LINE, re.M)
PAGE_RE = re.compile(PAGE_LINE, re.M)


def facts_from_text(text):
    """反向解析：从 wire 文本取回事实字典（给「读文本」的对接方用）。

    只看 `@kv` 行，所以 `@@console` 段的清单行不会干扰。
    """
    return {m.group("key"): m.group("value").strip() for m in FACT_RE.finditer(text or "")}


def page_blocks(text):
    """按页切出正文块：`{page: 该页正文}`。

    **别用 `split("@@page <key>")` 取单页** —— `@@console` 段的清单行也是
    `@@page <key>` 开头，一刀下去会切到清单里，拿到上一页的内容（踩过，
    第 4 组断言就是为这个留的）。

    正确切法：先砍掉 `@@endconsole` 之前的所有内容，再按行状态机走。
    """
    if not text:
        return {}
    body = text.split("@@endconsole", 1)[1] if "@@endconsole" in text else text
    out, cur, buf = {}, None, []
    for line in body.splitlines():
        if line.startswith("@@page "):
            if cur:
                out[cur] = "\n".join(buf)
            cur, buf = line.split()[1].strip(), []
        elif line.startswith("@@endpage"):
            if cur:
                out[cur] = "\n".join(buf)
            cur, buf = None, []
        elif cur:
            buf.append(line)
    if cur:
        out[cur] = "\n".join(buf)
    return out


def to_text(doc):
    """给**人和 rg 都能用**的极简形态：`<page>.<fact> = value`，一行一条。"""
    lines = []
    for p in doc.get("pages") or []:
        for f in p.get("facts") or []:
            lines.append("%s.%s = %s" % (p["page"], f["k"], f["v"]))
    return "\n".join(lines)
