# -*- coding: utf-8 -*-
"""子页面 · 协作引擎。

`collab/engine` 的实体（`loc://` 寻址）、层级空间、版本整合，收成一页。
注意：M1-M6 的写路径修法是 **patch 形态**（交上游 apply），本仓只存 patch，
所以这里看到的是**上游当前已 apply 到哪一步的实况**，不是 patch 的描述。
"""
from ..render import note, section, table
from ..subpages import SubPage


def build(ctx):
    c = ctx.get("collab") or {}
    if not c.get("ok"):
        return [section("协作引擎", [
            note("无源：上游 `collab` 模块不可用。"
                 "实体/空间/版本来自上游 `collab.store`；本仓的 M1-M6 patch 是"
                 "**给它打的补丁**，不是它的替代。", level="warn"),
        ])]
    if c.get("db_uninit") and not c.get("entities") and not c.get("spaces"):
        return [section("协作引擎", [
            note("模块在，但**库尚未初始化**（`no such table: entities / spaces`）。"
                 "先跑上游 `data.schema.init_schema()` 再看本页。", level="warn"),
            note("明细：" + "；".join(c.get("notes") or []), level="info"),
        ])]

    blocks = []
    ents = c.get("entities") or []
    if ents:
        rows = []
        for e in ents[:200]:
            rows.append([e.get("loc", ""), e.get("etype", ""), e.get("owner", ""),
                         e.get("version", ""), e.get("updated_at", "")])
        blocks.append(section(f"实体（{len(ents)}）", [
            table(["loc://", "类型", "持有者", "版本", "更新时间"], rows,
                  title="实体")]))
    else:
        blocks.append(note("实体表为空（表存在但无数据）——不是无源。", level="info"))

    tree = c.get("spaces")
    if tree:
        blocks.append(section("空间树", [table(["空间", "子空间数"],
                                              [[tree.get("space_id", ""),
                                                len(tree.get("children", []))]])]))
    return [section("协作引擎 · 实体 / 空间 / 版本", blocks)]


PAGE = SubPage(
    key="collab", title="协作引擎", module="collab.engine", builder=build,
    order=30, desc="loc:// 实体寻址 / 层级空间 / 版本整合",
    needs=("collab.engine.list_entities", "collab.engine.space_tree"),
)
