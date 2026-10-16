# -*- coding: utf-8 -*-
"""子页面 · 总览。

回答一个问题：**这个台子此刻能连上什么、连不上什么。**
连不上不是错误，是本仓与上游的边界（piliang 只放交付物），页面上写清楚。
"""
from ..render import block, kv, note, section, table
from ..subpages import SubPage


def build(ctx):
    src = ctx["source"]
    blocks = []

    blocks.append(kv([
        ["上游 local-agent", src.root or "（未找到）"],
        ["上游仓库根", __import__("admin.source", fromlist=["x"]).upstream_repo(src) or "—"],
        ["本仓角色", "交付物仓（报告 / patch / 复现脚本），不含 local-agent 子树"],
        ["探测方式", "按 data/admin 能力名 import，失败即「无源」，不编数据"],
    ]))

    caps = ctx.get("capabilities_matrix") or []
    if caps:
        rows = [[c["name"], "✅ 可连" if c["available"] else "⛔ 无源",
                 c.get("module", ""), c.get("note", "")] for c in caps]
        blocks.append(table(["能力", "状态", "来源模块", "说明"], rows,
                            title="能力矩阵"))
    else:
        blocks.append(note("未采集到能力矩阵。", level="warn"))

    if not src.root:
        blocks.append(note(
            "当前**未连上上游 local-agent**，各子页面会显示为「无源」。"
            "设 `GAPD_LOCAL_AGENT=/path/to/dongjiagoushi/local-agent` 后重启即可出真数据。",
            level="warn"))
    else:
        n_roles = len(ctx.get("roles", {}).get("roles", []) or [])
        blocks.append(note(
            f"已连上上游：`{src.root}`；团队角色 {n_roles} 个。", level="ok"))

    return [
        section("连接态", blocks),
        section("怎么用", [
            note("侧边栏每一项 = 一个子页面；页面上的按钮走 `POST /api/act`，"
                 "写动作直接落到上游模块，不是假按钮。"),
        ]),
    ]


PAGE = SubPage(
    key="overview", title="总览", module="data", builder=build, order=10,
    desc="连上什么、连不上什么，一眼看清",
)
