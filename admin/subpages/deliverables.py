# -*- coding: utf-8 -*-
"""子页面 · 交付物（本仓自己的东西）。

前面几页都在看上游；这一页看**本仓**：报告 / patch / 复现脚本的清单与规模。
这是管理台里唯一不依赖上游的一页——断网也能看。
"""
import os

from ..render import note, section, table, kv
from ..subpages import SubPage


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def build(ctx):
    root = _repo_root()
    docs = os.path.join(root, "docs", "research")
    scripts = os.path.join(root, "scripts")

    reports, patches = [], []
    if os.path.isdir(docs):
        for fn in sorted(os.listdir(docs)):
            full = os.path.join(docs, fn)
            if not os.path.isfile(full):
                continue
            size = os.path.getsize(full)
            if fn.endswith(".patch"):
                adds = dels = 0
                with open(full, "r", encoding="utf-8", errors="replace") as f:
                    for line in f:
                        if line.startswith("+") and not line.startswith("+++"):
                            adds += 1
                        elif line.startswith("-") and not line.startswith("---"):
                            dels += 1
                patches.append([fn, f"+{adds}", f"−{dels}", size])
            elif fn.endswith(".md"):
                reports.append([fn, size])

    script_rows = []
    if os.path.isdir(scripts):
        for fn in sorted(os.listdir(scripts)):
            full = os.path.join(scripts, fn)
            if os.path.isfile(full) and fn.endswith(".py"):
                script_rows.append([fn, os.path.getsize(full)])

    return [
        section("汇总", [kv([
            ["报告（docs/research/*.md）", len(reports)],
            ["patch（docs/research/*.patch）", len(patches)],
            ["复现脚本（scripts/*.py）", len(script_rows)],
            ["仓库根", root],
        ])]),
        section(f"报告（{len(reports)}）", [
            table(["文件", "字节"], reports, title="报告")]),
        section(f"patch（{len(patches)}）", [
            note("行数是按 patch 正文数出来的，不是从报告里抄的——"
                 "报告会过期，文件不会。"),
            table(["文件", "增", "删", "字节"], patches, title="patch")]),
        section(f"复现脚本（{len(script_rows)}）", [
            table(["文件", "字节"], script_rows, title="脚本")]),
    ]


PAGE = SubPage(
    key="deliverables", title="交付物", module="docs", builder=build, order=70,
    desc="本仓的报告 / patch / 复现脚本清单（不依赖上游）",
    source="self",
)
