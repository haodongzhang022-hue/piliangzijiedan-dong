# -*- coding: utf-8 -*-
"""管理台 · 渲染原语。

页面数据是**结构化区块**（Block），不是拼好的 HTML——这样同一份数据既能
给 HTML 用，也能给 JSON 用，还能被测试断言，还能被 `admin.contract`
投影成给 agent 读的信息层（wire v1）。HTML 只在 console 里生成一次。

## 区块类型

    section(title, blocks)          一节
    table(headers, rows, title=)    表格（title 会进 wire 的 `@@table` 行）
    kv(pairs)                       键值对（进 wire 的 `@kv 键：值`）
    note(text, level)               提示：info / ok / warn / error
    toolbar(items)                  可点动作
    link(label, href)               外部链接
    handoff(what, where, why)       「本仓没这个能力」时指向该去哪补

`status` 是**语义**不是样式：见 `admin.contract.STATUS_ORDER`。
页面上的颜色由渲染层决定，别把颜色写进数据里——agent 读不懂颜色。
"""


def block(kind, **kw):
    """一个区块：kind 决定渲染方式，其余键是区块内容。"""
    d = {"kind": kind}
    d.update({k: v for k, v in kw.items() if v is not None})
    return d


def table(headers, rows, title=None, **kw):
    """表格。`title` 会被 wire 用作区块标签（`@@table <title>`）。

    给了 title 的信息层更好读（`gateway.注册表.rows = 0` 比 `gateway.table3.rows`
    有意义得多），所以调用方该给就给。
    """
    return block("table", title=title, headers=list(headers),
                 rows=[list(r) for r in rows], **kw)


def section(title, blocks, **kw):
    return block("section", title=title, blocks=list(blocks), **kw)


def note(text, level="info"):
    """提示。`level` 与 wire 的 status 一一对应（info→ok, warn→warn, error→error）。"""
    return block("note", text=text, level=level)


def handoff(what, where, why=""):
    """「缺口」区块：本仓没这个能力时，明确指向该去哪个仓/哪个模块补。"""
    return block("handoff", what=what, where=where, why=why)


def kv(pairs, **kw):
    return block("kv", pairs=[list(p) for p in pairs], **kw)


def toolbars(items, **kw):
    """可点动作（管理台不是只读看板）。item: {label, action, method, desc}"""
    return block("toolbar", items=list(items), **kw)


def link(label, href, **kw):
    """外部链接（wire 里出 `@@link 标签 地址`，正文是 URL，不用正则拆）。"""
    return block("link", label=label, href=href, **kw)


# ---------------------------------------------------------------------------
# 状态徽标 / 文案
# ---------------------------------------------------------------------------
#: 页面状态 → 人看的词。与 contract 的 STATUS_ORDER 同一套语义。
STATUS_LABEL = {
    "ok": "正常",
    "warn": "有缺口",
    "error": "异常",
    "off": "未启用",
}

STATUS_BADGE = {
    "ok": ("ok", "●"),
    "warn": ("warn", "▲"),
    "error": ("err", "✖"),
    "off": ("off", "○"),
}

SOURCE_LABEL = {
    "self": "本仓自持",
    "upstream": "上游 dongjiagoushi",
    "none": "无源",
}
