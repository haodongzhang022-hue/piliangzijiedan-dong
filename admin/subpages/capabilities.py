# -*- coding: utf-8 -*-
"""子页面 · 能力索引。

直接读上游 `docs/CAPABILITY_INDEX.md`——那是它的能力清单（模块 → 载体文件 → Issue）。
本页只做转述 + 链接，不改判据，避免出现「两份互相打架的能力清单」。
"""
from ..render import note, section, table
from ..subpages import SubPage


def build(ctx):
    c = ctx.get("capabilities") or {}
    if not c.get("ok"):
        return [section("能力索引", [
            note(f"无源：{c.get('note', '读不到 CAPABILITY_INDEX.md')}", level="warn")])]
    rows = [[x["capability"], x.get("keywords", ""), x.get("carrier", ""),
             x.get("issue", "")] for x in c["rows"]]
    return [
        section(f"能力（{len(rows)} 项）", [
            note(f"唯一事实源：`{c.get('path', '')}`（上游仓库，不在本仓）。"),
            table(["能力", "关键词", "载体文件", "Issues"], rows,
                  title="能力索引")]),
    ]


PAGE = SubPage(
    key="capabilities", title="能力索引", module="docs/CAPABILITY_INDEX.md",
    builder=build, order=50, desc="上游能力清单：模块 → 载体文件 → Issue",
)
