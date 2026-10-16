# piliangzijiedan-dong · 架构协作体系的「交付物 + 管理台」

本仓有两样东西：

1. **交付物**：`docs/research/` 的报告与 patch、`scripts/` 的复现脚本。
   这些针对上游 `dongdongxiaozu/dongjiagoushi` 的 `local-agent/` 子树，
   落地方式见 [README-REPRO.md](README-REPRO.md)（含前置条件与复跑命令）。
2. **管理台**：`admin/` —— 一个页面，下面挂子页面，用来跨平台俯瞰协作运行态。
   见 [docs/ADMIN-CONSOLE.md](docs/ADMIN-CONSOLE.md)。

## 管理台

```bash
python3 -m admin --serve --port 8090      # 起管理台
python3 -m admin --json                   # 全量状态 JSON（跨平台管理接口）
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
| 团队名册 | 角色 / 模块 / 触发词 | 是（`team.yaml`） |
| 能力索引 | 模块 → 载体文件 → Issue | 是 |
| 流水线 | CI job 与 anchor | 是 |
| 交付物 | 本仓报告 / patch / 脚本清单 | **否** |

## 信号灯

```bash
bash tests/test_admin_console.sh
```

四组 24 条断言。无上游时第 3 组显式 **SKIP**（不是静默绿）。
每条断言都做过变异验证——拆掉即转红，见 `docs/ADMIN-CONSOLE.md` 第 5 节。

## 与上游的关系

本仓**不复制**上游代码。管理台只做「探测 + 转述」：
零件在 `dongjiagoushi/local-agent/`，管理台只决定「能不能连上、怎么把它摊开给人看」。
M1–M6 的修法是 **patch 形态**（交上游 apply），本仓存 patch、不存实现——
否则 patch 会失去落点，也就多出一个会漂移的事实源。
