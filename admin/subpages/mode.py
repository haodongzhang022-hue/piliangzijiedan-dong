# -*- coding: utf-8 -*-
"""子页面 · 模式开关（Issue #37）。

这一页的数据**全部来自本仓自持**（网关 sqlite 的 meta 表），不探测上游。
这是刻意的：这一页要回答的正是「上游不能用的时候，这里还看不看得见」——
如果它也依赖上游，那上游一挂，连「现在是什么模式」都查不到。

页面上三件事必须一眼可见（三者的修法完全不同）：

    mode      现在是什么（auto / manual / off）
    degraded  是不是「掉下来的」（自动降级）而不是人主动切的
    standing  这个模式能不能自己站着（auto 依赖执行臂，manual/off 自持）
"""
from ..render import note, section, table, toolbars
from ..subpages import SubPage


def _read():
    """直接读网关库。读不到不是异常，是「网关还没起过」——如实报。"""
    try:
        from ..gateway.store import Store
        from ..gateway.mode import ModeRuntime
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "note": f"网关模块不可用：{type(e).__name__}: {e}"}
    try:
        st = Store()
        try:
            return {"ok": True, "mode": ModeRuntime(st).status(), "db": st.path}
        finally:
            st.close()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "note": f"读网关库失败：{type(e).__name__}: {e}"}


def build(ctx):
    d = ctx.get("mode") or _read()
    if not d.get("ok"):
        return [section("模式开关", [
            note("读不到网关库：" + d.get("note", ""), level="warn"),
            note("这不影响架构师干活——手动派单从不依赖本页。"
                 "起一次网关（`python3 -m admin.gateway --mode`）就会建库。"),
        ])]

    m = d["mode"]
    level = "warn" if m["degraded"] else "ok"
    head = [
        note(f"当前模式：**{m['mode']}**（切换者：{m['set_by']}）", level=level),
    ]
    if m["degraded"]:
        head.append(note("**这是自动降级下来的**，不是人切的。理由："
                         + (m["reason"] or "未记录"), level="error"))
        head.append(note("确认它（清失败计数）之后这行红字会消失，**但模式不变** ——"
                         "确认 ≠ 恢复，恢复要显式切 auto。"))
    elif m.get("set_by", "").startswith("auto-trip"):
        # 人已经确认过一次：不再红着喊，但事实照留（理由里有时间锚点）
        head.append(note("上一次是自动降级的，已人工确认过。理由："
                         + (m.get("reason") or "未记录"), level="warn"))
    elif m["mode"] == "manual":
        head.append(note("人工接管中：架构师自己派活，**不依赖任何上游**。"))

    up = m.get("last_probe") or {}
    stale = bool(m.get("probe_stale"))
    if m["mode"] in ("manual", "off") and not up.get("ok"):
        head.append(note("执行臂当前不通 —— 但本模式自持，工作照常。"
                         "要恢复自动派单，先把执行臂弄通再切 auto。"))
    # 探针结论过期：这是**唯一**一种「页面看着像绿的、其实什么都不知道」的情形。
    # 单列一条，因为它要人做的事和「通了」「不通」都不一样：去做一次体检。
    if stale:
        age = m.get("probe_age")
        when = ("从未探测过" if age is None
                else f"已过期 {int(age // 60)} 分钟")
        head.append(note(f"**探针结论过期**（{when}）—— 这行以下的「通/不通」"
                         "说的是过去，不是现在。auto 的「能否自持」也因此报「否」。"
                         "要做一次体检（`POST /api/v1/mode/probe` 或页面按钮）才算数。",
                         level="warn"))

    # 通知出口（Issue #37 §8 第三条）。**这一行存在的意义**：降级之后「有没有人
    # 知道」是个能看见的事实，不是文档里的一句话。没配就显「未配」——不装成没事。
    nt = m.get("notify") or {}
    if nt.get("configured"):
        last = nt.get("last") or {}
        nt_text = (f"已配（{nt.get('channel', 'webhook')}）；"
                   + (f"上次发出：{last.get('event')} → {last.get('mode')}，"
                      f"{'成功' if last.get('ok') else '失败：' + str(last.get('detail') or '')}"
                      if last else "尚未发出过"))
    else:
        nt_text = "未配（GATEWAY_NOTIFY_URL）—— 降级只会进审计和本页，不会自己告警"

    rows = [
        ["模式", m["mode"]],
        ["可选项", " / ".join(m["modes"])],
        ["是否降级", "是" if m["degraded"] else "否"],
        ["能否自持", "是" if m["standing"] else "否（依赖执行臂）"],
        ["连续失败", f"{m['fail_streak']} / 阈值 {m['trip_after']}"],
        ["降级理由", m["reason"] or "—"],
        ["理由时间", m.get("reason_at") or "—"],
        ["执行臂探针", (("通：" if up.get("ok") else "不通：") + (up.get("detail") or "未探测")
                        + ("　（⚠️ 结论已过期，见上）" if stale else ""))],
        ["自动探针间隔", (f"{m.get('tick_after')} 秒（请求驱动；0=关）"
                          if m.get("tick_after") else "关（只靠手动体检 / cron）")],
        ["降级通知", nt_text],
    ]
    return [
        section("模式开关 · 自动派单的旋钮", head + [
            table(["项", "值"], rows, title="模式状态"),
            note("口径：**连续**失败到阈值才降级（单次抖动不停机）；"
                 "成功一次就清零。降级**只降不升** —— 恢复要人点头，"
                 "因为「自己好了」和「还在抖」机器分不清。"),
            note("降级回路**不是等你看页面才转**：每个请求都会按间隔（默认 60 秒）"
                 "顺手体检一次，auto 下跌到阈值就降 —— 否则执行臂半夜挂了会挂到早上。"
                 "但它仍不是定时器：没有请求就没有体检，真无人值守请配 cron 打 "
                 "`POST /api/v1/mode/probe`。"),
            note("降级**要有人听见**才有用：配 `GATEWAY_NOTIFY_URL` 后，"
                 "自动降级 / 切回 auto 会各发一条 webhook（地址里的 token 不会落库）。"
                 "通知失败不影响降级本身，也不会重试。"),
            note("架构师用法：`python3 -m admin.gateway --mode manual` 切人工，"
                 "`--mode auto` 恢复自动，`--mode` 只看。"
                 "执行臂缺席时 manual 是**完整可用闭环**，不是残废状态。"),
            toolbars([
                {"label": "体检一次", "action": "mode.probe"},
                {"label": "清失败计数", "action": "mode.reset"},
            ]),
        ])
    ]


PAGE = SubPage(
    key="mode", title="模式开关", module="admin.gateway.mode", builder=build,
    order=15, desc="自动派单开关 / 自动降级 / 执行臂探针（本仓自持）",
    source="self", needs=("mode",),
)
