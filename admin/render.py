# -*- coding: utf-8 -*-
"""管理台 · 渲染原语。

页面数据是**结构化区块**（Block），不是拼好的 HTML——这样同一份数据既能
给 HTML 用，也能给 JSON 接口用，还能被测试断言。HTML 只在 console 里生成一次。
"""


def block(kind, **kw):
    """一个区块：kind 决定渲染方式，其余键是区块内容。"""
    d = {"kind": kind}
    d.update(kw)
    return d


def table(headers, rows, **kw):
    return block("table", headers=list(headers), rows=[list(r) for r in rows], **kw)


def section(title, blocks, **kw):
    return block("section", title=title, blocks=list(blocks), **kw)


def note(text, level="info"):
    return block("note", text=text, level=level)


def handoff(what, where, why=""):
    """「缺口」区块：本仓没这个能力时，明确指向该去哪个仓/哪个模块补。"""
    return block("handoff", what=what, where=where, why=why)


def kv(pairs, **kw):
    return block("kv", pairs=[list(p) for p in pairs], **kw)


def toolbars(items, **kw):
    """可点动作（管理台不是只读看板）。item: {label, action, target}"""
    return block("toolbar", items=list(items), **kw)
