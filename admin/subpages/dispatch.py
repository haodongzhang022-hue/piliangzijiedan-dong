# -*- coding: utf-8 -*-
"""子页面 · 调度中枢。

上游 `dongjiagoushi/local-agent/dispatcher/` 的事件流、Action 队列、人工闸门、
驳回迭代，收成一页。数据全部来自上游 `dispatcher.queue` / `dispatcher.reject`
的自报，本页不加解释性滤镜。
"""
from ..render import note, section, table, toolbars
from ..subpages import SubPage


def build(ctx):
    src = ctx["source"]
    d = ctx.get("dispatch") or {}
    if not d.get("ok"):
        return [section("调度中枢", [
            note("无源：上游 `dispatcher` 模块不可用。"
                 + "本仓不重新实现 dispatcher——它在上游 `dongjiagoushi/local-agent/dispatcher/`。",
                 level="warn"),
            note("修法：`GAPD_LOCAL_AGENT=/path/to/dongjiagoushi/local-agent` 后重启管理台。"),
        ])]

    # 模块在、但库还没建表 → 这是「没上电」，不是「没这个能力」
    if d.get("db_uninit") and d.get("queue") is None and d.get("rejections") is None:
        return [section("调度中枢", [
            note("模块在，但**运行态的库尚未初始化**（`no such table: dispatch / rejections`）。"
                 "这不是能力缺失，是本地这把钥匙还没开锁。", level="warn"),
            note("修法：先跑一次上游 `data.schema.init_schema()`，"
                 "或用 `python -m local-agent.dispatcher.cli overview` 建表后再看本页。"),
            note("明细：" + "；".join(d.get("notes") or []), level="info"),
        ])]

    blocks = []
    q = d.get("queue") or {}
    r = d.get("rejections") or {}
    pending = d.get("pending") or []
    if q:
        blocks.append(table(["Action 队列状态", "数量"],
                            [[k, v] for k, v in q.items()]))
    if r:
        blocks.append(table(["驳回迭代状态", "数量"],
                            [[k, v] for k, v in r.items()]))
    if pending:
        blocks.append(section("待处理驳回（驳回非终点，按 gid 回派）", [
            table(["任务 gid", "实体 gid", "负责 agent", "迭代", "级别", "原因"],
                  [[p.get("task_id", ""), p.get("gid", ""), p.get("agent_id", ""),
                    p.get("iteration", ""), p.get("level", ""), p.get("reason", "")]
                   for p in pending]),
        ]))
    else:
        blocks.append(note("当前无待处理驳回。", level="ok"))

    blocks.append(toolbars([
        {"label": "扫一轮", "action": "dispatch.scan"},
        {"label": "看上页面板", "action": "open.webui"},
    ]))
    return [section("调度中枢 · 队列与驳回", blocks)]


PAGE = SubPage(
    key="dispatch", title="调度中枢", module="dispatcher.engine", builder=build,
    order=20, desc="事件流 / Action 队列 / 人工闸门 / 驳回迭代",
    needs=("dispatcher.queue", "dispatcher.reject"),
)
