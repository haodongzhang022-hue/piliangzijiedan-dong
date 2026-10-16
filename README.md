# piliangzijiedan-dong · 交付物 + 管理台 + Agent 接入网关

本仓有三样东西：

1. **交付物**：`docs/research/` 的报告与 patch、`scripts/` 的复现脚本。
   针对上游 `dongdongxiaozu/dongjiagoushi` 的 `local-agent/` 子树，
   落地方式见 [README-REPRO.md](README-REPRO.md)。
2. **管理台**：`admin/console.py` —— 一个页面，下面挂子页面，跨平台俯瞰协作运行态。
   每页两个视角：「面板」给人看，「契约」给 agent 读（wire v1 文本 + 事实表）。
   见 [docs/ADMIN-CONSOLE.md](docs/ADMIN-CONSOLE.md)。
3. **Agent 接入网关**：`admin/gateway/` —— **本仓自治**的注册 / 触发 / 消息控制面，
   供任意 agent 项目（不限 dongjiagoushi 系）按规则接入。见
   [docs/AGENT-ONBOARDING.md](docs/AGENT-ONBOARDING.md)（对接手册）。

4. **信息契约（wire v1）**：`admin/contract.py` + `admin/order.py` ——
   页面数据同时投影成 agent 能读的形态（一行一条 / 可正则切分），
   控制动作也能用**一行指令**驱动。见
   [docs/AGENT-CONTRACT.md](docs/AGENT-CONTRACT.md)（含全部正则与切分规则）。

## Agent 网关（解耦方向）

Issue #32 指的方向：本仓自己做管理面 + 一套规则批量放行其他 agent 注册进来，
形成触发/消息全生命周期，**不耦合 `dongjiagoushi`**。

```bash
python3 -m admin.gateway --serve --port 8091     # 起网关
curl -s http://localhost:8091/api/v1/meta        # 接口自描述（对接方先看这个）
python3 -m admin.gateway --overview              # 总览
python3 -m admin.gateway --rules-templates       # 准入规则
```

对接方照 [docs/AGENT-ONBOARDING.md](docs/AGENT-ONBOARDING.md) 做四步：
**注册 → （激活）→ 订阅/收消息 → 退役**。示例客户端：
`python3 docs/examples/agent_client.py --base http://localhost:8091 --name x --project y --endpoint http://z/h`

关键性质：

- **零上游耦合**：网关不 import `local-agent` 任何模块，自持 sqlite（`.gateway/`），
  可整体 `cp` 到别处独立部署；
- **纯标准库**：无 FastAPI/Flask 依赖，`python:3.11` 裸镜像直接跑；
- **规则即数据**：准入规则可 JSON 化、可读、可换，**无规则命中 = 默认拒绝**（fail-closed）；
- **批量接入**：`POST /api/v1/agents/batch` + `dry-run` 预演，500 个 agent 分批接入；
- **生命周期硬状态机**：`pending → active ⇄ suspended → retired`，非法跃迁 `409`。

## 管理台

```bash
python3 -m admin --serve --port 8090      # 起管理台
python3 -m admin --json                   # 全量状态 JSON（跨平台管理接口）
python3 -m admin --wire                   # wire 契约文本（agent 读）
python3 -m admin --facts                  # page.fact = value，一行一条（rg 读）
python3 -m admin --cmds                   # 动作注册表（含可复制正则）
python3 -m admin --render --out a.html    # 静态单文件
```

上游 `local-agent` 不在本仓。指过去就能出真数据：

```bash
GAPD_LOCAL_AGENT=/path/to/dongjiagoushi/local-agent python3 -m admin --serve
```

连不上时各页显示「无源」并说明缺什么——**不编数据**。

## 子页面

新增一个子页面 = 在 `admin/subpages/` 加一个文件、导出 `PAGE`，外壳不用改。

| 页面 | 内容 | 依赖上游 |
|---|---|---|
| 总览 | 连上什么、连不上什么 | 否 |
| 调度中枢 | 事件 / Action 队列 / 人工闸门 / 驳回迭代 | 是 |
| 协作引擎 | `loc://` 实体 / 空间 / 版本 | 是 |
| **接入网关** | **注册表 / 准入规则 / 生命周期 / 消息队列 / 审计** | **否** |
| 团队名册 | 角色 / 模块 / 触发词 | 是（`team.yaml`） |
| 能力索引 | 模块 → 载体文件 → Issue | 是 |
| 流水线 | CI job 与 anchor | 是 |
| 交付物 | 本仓报告 / patch / 脚本清单 | **否** |

每页在「面板」（人看）之外还有一个「契约」Tab（agent 读）：
wire 文本 + 事实表 + 本页可用指令，都可直接复制。

## 信号灯

```bash
bash tests/test_agent_gateway.sh      # 网关：6 组 39 条
bash tests/test_admin_console.sh      # 管理台：4 组 24 条（无上游时第 3 组 SKIP）
bash tests/test_agent_contract.sh     # 信息契约：7 组 38 条
```

管理台无上游时第 3 组显式 **SKIP**（不是静默绿）。三套断言都做过变异验证——
拆掉即转红：网关 6 发、管理台 4 发、信息契约 **15 发**全 RED
（见 `docs/AGENT-ONBOARDING.md` / `docs/ADMIN-CONSOLE.md` §5 /
`docs/AGENT-CONTRACT.md` §7）。

## 与上游的关系

本仓**不复制**上游代码。管理台只做「探测 + 转述」；网关只做「协议」，两者都不 import 上游。
M1–M6 的修法是 **patch 形态**（交上游 apply），本仓存 patch、不存实现——
否则 patch 会失去落点，也就多出一个会漂移的事实源。
