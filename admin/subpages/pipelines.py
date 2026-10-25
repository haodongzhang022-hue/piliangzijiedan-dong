# -*- coding: utf-8 -*-
"""子页面 · 流水线。

上游 `.cnb.yml` 里的具名 job 与 anchor。本页不做 DAG 渲染（那是上游
`graph.py` 的活），只把「有哪些 job、定义在第几行」摊开，便于核对配置漂移。
"""
from ..render import note, section, table
from ..subpages import SubPage


def build(ctx):
    p = ctx.get("pipelines") or {}
    if not p.get("ok"):
        return [section("流水线", [
            note(f"无源：{p.get('note', '读不到 .cnb.yml')}", level="warn")])]
    blocks = [note(f"源：`{p.get('path', '')}`")]
    if p.get("anchors"):
        blocks.append(section("具名 anchor", [
            table(["行", "定义"], [[a["line"], a["def"]] for a in p["anchors"]],
                  title="anchor")]))
    if p.get("jobs"):
        blocks.append(section(f"job（{len(p['jobs'])} 个）", [
            table(["行", "名称"], [[j["line"], j["name"]] for j in p["jobs"]],
                  title="job")]))
    return [section("流水线 · job 与 anchor", blocks)]


PAGE = SubPage(
    key="pipelines", title="流水线", module=".cnb.yml", builder=build, order=60,
    desc="上游 CI 的 job 与 anchor 清单",
)
