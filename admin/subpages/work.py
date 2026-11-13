# -*- coding: utf-8 -*-
"""子页面 · 接单池（work pool）。

与「接入网关」页同一个来源：本仓自持的 `.gateway/` 库，**不依赖上游**。
这一页回答的是 Issue #45 那几句里最要紧的一问：
「优先级真的决定谁先干吗？AI 会不会抢我的单？」

所以整页只有三块，各自对应一条断言：

  1. 池子现状   —— 积压/在做/做完分别是多少（合并计数会把「积压」当「在做」）
  2. 谁手上有什么 —— 每张单的持有人 + 租约还剩多久（占坑不干活要看得见）
  3. 托管开关   —— queued_handoff 与 queued_human 分列（AI 只碰前者）
"""
import time

from ..render import kv, note, section, table
from ..subpages import SubPage


def _gw():
    try:
        from ..gateway.handlers import Gateway
        from ..gateway.store import Store
        return Gateway(Store()), None
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"


def _ago(ts):
    if not ts:
        return "—"
    d = time.time() - ts
    if d < 60:
        return f"{int(d)} 秒前"
    if d < 3600:
        return f"{int(d / 60)} 分钟前"
    return f"{int(d / 3600)} 小时前"


def build(ctx):
    gw, err = _gw()
    if gw is None:
        return [section("接单池", [
            note(f"网关库不可用：{err}", level="error"),
            note("跑 `python3 -m admin.gateway --overview` 初始化后刷新本页。"),
        ])]

    st = gw.store.work_stats()
    items = gw.store.list_work(limit=200)

    blocks = [kv([
        ["工单总数", st["total"]],
        ["排队（托管给 AI）", st["queued_handoff"]],
        ["排队（人的单，AI 默认不碰）", st["queued_human"]],
        ["最久排队时长（秒）", st["oldest_queued_age"] if st["oldest_queued_age"]
         is not None else "—"],
    ])]

    by_state = st["by_state"]
    blocks.append(table(
        ["状态", "数量", "含义"],
        [[k, by_state.get(k, 0), d] for k, d in (
            ("queued", "在池子里等领"),
            ("claimed", "某人手上（看租约）"),
            ("done", "做完并回传"),
            ("failed", "失败 / 租约超次数放弃"),
            ("cancelled", "人取消（终态）"),
        )],
        title="按状态"))

    if items:
        rows = []
        for it in items[:100]:
            lease = ""
            if it["state"] == "claimed" and it["lease_until"]:
                left = round(it["lease_until"] - time.time())
                lease = f"{left}s" if left > 0 else "已过期（下次领单时回收）"
            rows.append([
                it["priority"], it["title"][:28], it["state"],
                "AI 托管" if it["handoff"] else "人的单",
                it["claimed_by"][:16] or "—", lease or "—",
                it["attempts"], _ago(it["created_at"]),
            ])
        blocks.append(section("队列（优先级降序、同优先级按创建序）", [
            table(["优先级", "标题", "状态", "归属", "持有人", "租约",
                   "被领次数", "建单"], rows,
                  title="工单队列表"),
            note("排序就是调度顺序：NPC 领单从**优先级降序**开始，"
                 "同一优先级按建单时间。所以你在优先级面板给的数，真的决定先干哪张。",
                 level="info"),
        ]))
    else:
        blocks.append(note("池子是空的——还没有人建单。"
                           "建单：`POST /api/v1/work`（要 operator 钥匙）。",
                           level="info"))

    if st["claimed_by"]:
        blocks.append(table(["持有人", "手上的单数"],
                            [[k, v] for k, v in st["claimed_by"].items()],
                            title="谁在干活"))
    else:
        blocks.append(note("当前没有人在做单（claimed 为 0）。", level="info"))

    return [section("接单池 · 谁先干、谁在干、谁能抢", [
        *blocks,
        note("双主防护：① 领单是一条带守卫的 UPDATE（结构性不可能两人拿到同一张）"
             "② AI 默认只碰显式托管单 ③ 一次调用只领一张，节拍由调用方定。",
             level="ok"),
    ])]


PAGE = SubPage(
    key="work", title="接单池", module="admin.gateway", builder=build, order=32,
    desc="工单优先级调度 / 原子领取 / 租约回收 / 托管开关",
    source="self",
)
