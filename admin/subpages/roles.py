# -*- coding: utf-8 -*-
"""子页面 · 团队名册。

角色清单的唯一事实源是上游 `local-agent/team.yaml`（无依赖、可离线读）。
本页展示名册 + 触发词——顺带回答一个高频问题：**一句话为什么会被路由到它。**
"""
from ..render import note, section, table
from ..subpages import SubPage


def build(ctx):
    r = ctx.get("roles") or {}
    if not r.get("ok"):
        return [section("团队名册", [
            note(f"无源：{r.get('note', '读不到 team.yaml')}", level="warn")])]
    roles = r.get("roles") or []
    rows = []
    for x in roles:
        if isinstance(x, dict):
            tw = x.get("trigger_words") or []
            rows.append([x.get("name", ""), x.get("module", ""),
                         "、".join(tw) if isinstance(tw, list) else str(tw),
                         x.get("step", "")])
        else:
            rows.append([str(x), "", "", ""])
    return [
        section(f"名册（{len(rows)} 个角色 · 源：{r.get('from', '?')}）", [
            table(["角色", "模块", "触发词", "职责"], rows, title="名册")]),
        section("口径", [
            note("触发词不是「关键词命中」那么简单——上游秘书会做语义路由（"
                 "`roles.secretary_sense`），本表只是可读的入口提示。"),
        ]),
    ]


PAGE = SubPage(
    key="roles", title="团队名册", module="team.yaml", builder=build, order=40,
    desc="角色 / 模块 / 触发词 / 职责",
)
