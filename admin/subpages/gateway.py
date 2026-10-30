# -*- coding: utf-8 -*-
"""子页面 · 接入网关（agent gateway）。

与其它子页面不同，**这一页不依赖上游 local-agent**——
它看的是本仓自持的网关库（`.gateway/gateway.sqlite3`）。
这正是 Issue #32 要的方向：本仓自己就是控制面，不耦合 dongjiagoushi。

一页包含四块：
  1. 注册表：谁接进来了、什么状态、哪个批次
  2. 准入规则：现在生效的规则模板（可被接口读改的数据）
  3. 生命周期与消息：状态分布、消息队列吞吐、审计尾部
  4. 安全态势（Issue #34）：凭据怎么存、令牌是否还是默认、限流额度
"""
import os

from ..render import kv, note, section, table
from ..subpages import SubPage


def _gw():
    """懒加载网关，避免无网关库时（老环境）整台崩。"""
    try:
        from ..gateway.handlers import Gateway
        from ..gateway.store import Store
        gw = Gateway(Store(os.environ.get("GATEWAY_DB") or None))
        return gw, None
    except Exception as e:  # noqa: BLE001
        return None, f"{type(e).__name__}: {e}"


def build(ctx):
    gw, err = _gw()
    if gw is None:
        return [section("接入网关", [
            note(f"网关库不可用：{err}", level="error"),
            note("跑 `python3 -m admin.gateway --overview` 初始化后刷新本页。"),
        ])]

    ov = gw.store.overview()
    agents = gw.store.list_agents(limit=100000)
    subs = gw.store.list_subscriptions()
    msgs = gw.store.list_messages(limit=100000)
    rules = __import__("admin.gateway.rules", fromlist=["x"]).load_rules()
    audit = gw.store.audit_tail(20)

    # ---- 注册表 ----
    arows = [[a["agent_id"][:18], a["name"], a["project"], a["state"],
              ", ".join(a.get("caps") or []) or "—", a["batch"] or "—"]
             for a in agents[:50]]
    blocks_reg = [
        kv([
            ["agent 总数", ov["agents"]["total"]],
            ["订阅总数", ov["subscriptions"]],
            ["消息总数", ov["messages"]["total"]],
            ["网关库", ov["db"]],
        ]),
    ]
    if arows:
        blocks_reg.append(table(["agent_id", "名称", "来源项目", "状态",
                                 "能力", "批次"], arows, title="注册表"))
        if len(agents) > len(arows):
            blocks_reg.append(note(f"（显示前 {len(arows)} 条，共 {len(agents)} 个 agent）"))
    else:
        blocks_reg.append(note("注册表为空——还没有 agent 接进来。"
                               "对接方式见 `docs/AGENT-ONBOARDING.md`。", level="warn"))

    # ---- 规则 ----
    rrows = [[r.get("id"), r.get("desc", ""),
              str(r.get("then", {}).get("state", "")),
              "allow" if r.get("then", {}).get("admit") else "deny"]
             for r in rules]
    blocks_rules = [table(["规则 id", "说明", "准入状态", "裁决"], rrows,
                          title="准入规则")]

    # ---- 生命周期 + 消息 ----
    st = ov["agents"]["by_state"]
    by_state = [[k, st.get(k, 0)] for k in ("pending", "active", "suspended", "retired")]
    mstat = ov["messages"]["by_status"]
    by_msg = [[k, mstat.get(k, 0)] for k in ("queued", "delivered", "acked", "failed")]
    arows2 = [[a["at"] and __import__("time").strftime("%m-%d %H:%M", __import__("time").localtime(a["at"])),
               a["actor"], a["action"], a["subject"][:24],
               str(a["detail"])[:60]] for a in audit]

    sec = gw.security_posture()
    posture = [
        kv([
            # 密钥分级（Issue #37）：**先说「钥匙放在哪一级」**，
            # 再说「有没有换默认令牌」。顺序是有意的 —— 前者是结构，
            # 后者是一次性动作；结构错了，换十次令牌也没用。
            ["密钥分级",
             " · ".join(f"{t}={len(v)} 个字段"
                        for t, v in (sec.get("key_tiers") or {}).get("fields", {}).items())
             or "—"],
        ]),
        kv([
            ["凭据存储", sec["credential"]],
            ["operator 令牌仍是内置默认", "是（**必须换掉**）" if sec["operator_token_default"]
             else "否（已自定义）"],
            ["master key", "已设置" if sec["master_key_set"] else "未设置"],
            ["限流（operator 读/写）",
             f'{sec["rate_limit"]["operator"]["read"]}/{sec["rate_limit"]["operator"]["write"]} 每分钟'],
            ["限流（agent 读/写）",
             f'{sec["rate_limit"]["agent"]["read"]}/{sec["rate_limit"]["agent"]["write"]} 每分钟'],
        ]),
    ]
    if sec["operator_token_default"]:
        # 这一条是**告警不是说明**：默认令牌可预测，没换就等于没加固。
        # 它必须显眼，不然部署方会把「页面能打开」当成「已经安全了」。
        posture.append(note(
            "operator 令牌仍是内置默认值，任何读到本仓源码的人都能调治理面。"
            "对外部署前设 GATEWAY_OPERATOR_TOKEN=<随机串>。", level="warn"))
    posture.append(note(
        "密钥只存哈希（`salt$sha256`），明文只在注册/轮换时给一次；"
        "轮换或吊销后旧密钥当场失效。", level="info"))
    # 「明文会从哪些出口出去」——这句话是给人做判断用的：
    # 看到「CLI 默认不打印」才知道为什么 `--register` 的输出里没有 secret。
    posture.append(note(
        "明文出口只有两处：**签发响应**里的 `credential`，和 CLI 显式加 "
        "`--reveal-secrets`（会落一条审计）。其余接口、批量报告、审计流水都不带明文。",
        level="info"))

    return [
        section("接入总览", blocks_reg),
        section("安全态势（Issue #34）", posture),
        section("准入规则（批量放行靠这层）", blocks_rules),
        section("生命周期分布", [
            table(["状态", "数量"], by_state, title="生命周期分布"),
            note("pending=待验（等人工/流程激活）· active=激活（会收触发消息）"
                 "· suspended=暂停 · retired=退役（终态，订阅已清理）。"),
        ]),
        section("消息队列", [
            table(["消息状态", "数量"], by_msg, title="消息队列"),
            note("触发事件 → 按订阅扇出 → 只投给 active agent。"
                 "pending/suspended 收不到（不假投），会记入 skipped。"),
        ]),
        section("审计流水（append-only，最后 20 条）", [
            table(["时间", "发起方", "动作", "对象", "详情"], arows2,
                  title="审计流水") if arows2
            else note("暂无审计记录。"),
        ]),
    ]


PAGE = SubPage(
    key="gateway", title="接入网关", module="admin.gateway", builder=build, order=30,
    desc="谁接进来了、按什么规则、走到哪一步",
    source="self",   # 读本仓自持的 .gateway/ 库，不依赖上游
)
