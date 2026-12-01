# piliangzijiedan-dong · 交付物 + 管理台 + Agent 接入网关 + GitHub 部署

## 🚀 新增功能：GitHub 部署与本地协作

**本仓现已支持完整的 GitHub Actions CI/CD 和本地-GitHub-Agent 协作流程！**

### 快速开始

```bash
# 一次性设置
bash scripts/setup-local-sync.sh

# 配置 GitHub 秘钥（见 docs/GITHUB-SETUP.md）
gh secret set GATEWAY_OPERATOR_TOKEN -b "$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
gh secret set GATEWAY_AUDIT_KEY -b "$(python3 -c 'import secrets;print(secrets.token_hex(32))')"

# 日常开发
git checkout -b feature/xxx
git commit -m "req: 需要 Agent 处理某功能"  # 添加 'req:' 标记
git push -u origin feature/xxx
# GitHub Actions 自动运行，Issue 自动创建，Agent 自动接手
```

### 核心流程

```
本地开发 → GitHub 推送 → 自动化流水线 → Issue 创建 → Agent 领取 → 完成 → PR 合并 → 部署
```

### 新增 GitHub Actions 工作流

| 工作流 | 触发条件 | 功能 |
|--------|--------|------|
| **ci.yml** | 每次推送 | 信号灯测试、CI/CD 验证 |
| **issue-handler.yml** | Issue / 评论 | 自动创建工作条目、Agent 通知 |
| **local-sync.yml** | 手动 / 每小时 | 本地需求与 GitHub Issue 同步 |
| **deploy.yml** | 手动 / 发布分支 | 网关与 Agent 基础设施部署 |

### 文档

- 🏃 **5 分钟快速开始**: [`docs/QUICKSTART-LOCAL-GITHUB.md`](docs/QUICKSTART-LOCAL-GITHUB.md)
- 📖 **完整协作指南**: [`docs/LOCAL-GITHUB-COLLABORATION.md`](docs/LOCAL-GITHUB-COLLABORATION.md)
- ⚙️ **GitHub 仓库配置**: [`docs/GITHUB-SETUP.md`](docs/GITHUB-SETUP.md)
- 🔧 **工作流详解**: [`.github/WORKFLOWS.md`](.github/WORKFLOWS.md)

---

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
5. **鉴权与密钥**：`admin/gateway/auth.py` —— 两平面（operator / agent）、
   自限、限流、只存哈希、轮换与吊销。见 [docs/SECURITY.md](docs/SECURITY.md)。
6. **模式开关 + 降级回路 + 降级告警**：`admin/gateway/mode.py` + `notify.py` ——
   自动派单这套东西**能不能开**由本仓管，上游执行臂只是可插拔依赖。
   开/关/自动降级/人工接管都在这里；降级真的发生时**自己出网告警**，
   不等人打开页面。上游挂了照常能用（`manual` 是完整闭环，不是残废状态）。
   见 [docs/MODE-SWITCH.md](docs/MODE-SWITCH.md)。
7. **接单池**：`admin/gateway/store.py` + `handlers.py` —— 外部调度方（游戏 /
   中控 / NPC 编排器）按一份协议领活。三条硬约束都落在代码里：
   **原子领取**（一条带状态守卫的 UPDATE，结构性不可能两人拿到同一张）、
   **默认不抢人的单**（只碰 `handoff=true` 的显式托管单）、
   **不瞬发**（一次调用一张，节拍在调用方）。另有租约 + 续租 + 到期回收、
   优先级降序调度、结单归属。见 [docs/WORK-POOL.md](docs/WORK-POOL.md)
   （含「哪些是网关该做的、哪些是游戏内该做的」分界清单与对接图）。
   **目录 ≠ 内容**：`GET /work` 不给 `payload`，要内容得 `?include=payload`
   并落审计；租约与重试上限是**这张单**的属性（建单时定）。

```bash
python3 -m admin.gateway --work-create '{"title":"挖矿","priority":80,"handoff":true}'
python3 -m admin.gateway --work-stats            # 积压 / 在做 / 托管存量
python3 -m admin.gateway --work                   # 队列（priority 降序）
python3 -m admin.gateway --work-claim agt_xxx     # 本地排查用（必须点名是谁在领）
```

   游戏侧只有一个循环：`claim → 干活 → renew（活长时）→ finish`。
   示例客户端：`python3 docs/examples/agent_client.py --post-job 挖矿 --work-once`

8. **三道闸门之后还有两道**：请求签名/防重放（`signing.py`）、
   回调地址 SSRF 前置闸门（`safety.py`）、审计哈希链（`store.audit_verify()`）。

## Agent 网关（解耦方向）

Issue #32 指的方向：本仓自己做管理面 + 一套规则批量放行其他 agent 注册进来，
形成触发/消息全生命周期，**不耦合 `dongjiagoushi`**。

```bash
python3 -m admin.gateway --serve --port 8091     # 起网关
curl -s http://localhost:8091/api/v1/meta        # 接口自描述（对接方先看这个）
python3 -m admin.gateway --overview              # 总览
python3 -m admin.gateway --rules-templates       # 准入规则
python3 -m admin.gateway --security              # 安全态势（凭据/令牌/限流/SSRF 开关/审计链）
python3 -m admin.gateway --audit-verify          # 校验审计哈希链（改过行会指到断在哪）
python3 -m admin.gateway --maintenance           # 清理过期 nonce
python3 -m admin.gateway --rotate agt_xxx        # 轮换凭据（旧密钥当场失效）
python3 -m admin.gateway --mode                  # 看模式（auto/manual/off）+ 能否自持
python3 -m admin.gateway --mode manual           # 人工接管（执行臂挂了也照常干活）
python3 -m admin.gateway --mode auto             # 开自动派单（连续失败会自动降回 manual）
python3 -m admin.gateway --notify                # 看降级告警通不通（GATEWAY_NOTIFY_URL）
python3 -m admin.gateway --notify-test           # 真发一条测试通知（通道自检）
```

**模式开关**（Issue #37）：`auto` 依赖外部执行臂，`manual` / `off` **谁都不依赖**。
默认 `manual`——自动是需要人按一下才开的能力。降级只降不升：恢复要人点头。
`off` 是真停摆（`trigger` 扇出为 0、存量消息也拉不走，两者都留痕；`ack` 照收），
`manual` 不拦（人工接管照常干活）。降级回路不等你看页面：每个请求按间隔
（`GATEWAY_MODE_TICK_SEC`，默认 60s）顺手体检一次 —— 被 401 挡掉的请求也算，
但**匿名请求不算**（不给「无钥匙就能让网关去拨上游」留口子）。
降级**要有人听见**：配 `GATEWAY_NOTIFY_URL` 后，自动降级、切回 auto、主动停
各发一条 webhook（`mode.trip` / `mode.recover` / `mode.stop`）；
通知失败不影响降级本身（两级兜底），地址里的 token 脱敏后才落库。
详见 [docs/MODE-SWITCH.md](docs/MODE-SWITCH.md) §4.6。

对接方照 [docs/AGENT-ONBOARDING.md](docs/AGENT-ONBOARDING.md) 做四步：
**注册 → （激活）→ 订阅/收消息 → 退役**（注册要 operator 令牌）。示例客户端：
`python3 docs/examples/agent_client.py --base http://localhost:8091 --operator-token $OP --name x --project y --endpoint http://z/h`

关键性质：

- **零上游耦合**：网关不 import `local-agent` 任何模块，自持 sqlite（`.gateway/`），
  可整体 `cp` 到别处独立部署；
- **纯标准库**：无 FastAPI/Flask 依赖，`python:3.11` 裸镜像直接跑；
- **规则即数据**：准入规则可 JSON 化、可读、可换，**无规则命中 = 默认拒绝**（fail-closed）；
- **批量接入**：`POST /api/v1/agents/batch` + `dry-run` 预演，500 个 agent 分批接入；
- **生命周期硬状态机**：`pending → active ⇄ suspended → retired`，非法跃迁 `409`；
- **两平面鉴权**（Issue #34）：治理面要 `X-Operator-Token`，接入面用自己凭据**且只能动自己**；
  密钥只存哈希、明文只发一次、可轮换可吊销；限流 `429` + `Retry-After`。
- **请求签名 + 防重放**：`Authorization: Gateway-HMAC key_id=…, nonce=…, ts=…, sig=…`，
  密钥不上链路、body 绑进签名、双向时钟窗、nonce 落库。`GATEWAY_REQUIRE_SIGNING=1` 时二值强制。
- **回调地址闸门**：只收 `http`/`https`，拒回环/私有段/云元数据地址（`422` + 理由码，
  如 `scheme` / `private_ip` / `metadata_host`）。默认不放行内网，
  `GATEWAY_ALLOW_PRIVATE_ENDPOINT=1` 才放，开关在 `/api/v1/security` 自报。
- **审计可验证**：每行带 `prev_hash`/`hash`（HMAC，密钥 `GATEWAY_AUDIT_KEY`），
  `GET /api/v1/audit/verify` 能指到断在第几行（改内容 → `hash_mismatch`；
  老库未链上 → `unchained`，但**之后的新行照样验过**，不因历史段脏就整条作废）。

### 审计链自检与清理（HTTP 口径）

CLI 那两个（`--audit-verify` / `--maintenance`）是同一件事的本地入口；
对外部署时用 HTTP 那两个，都要 operator 钥匙：

```bash
export OP="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"   # 与服务端一致

# 审计链自检：断在第几行、为什么断（hash_mismatch / prev_mismatch / unchained）
curl -s -H "X-Operator-Token: $OP" localhost:8091/api/v1/audit/verify
# → {"ok":true,"audit_chain":{"ok":true,"checked":42,"broken_at":null,
#     "reason":"","head":"…","keyed":false,"unchained":[]}}

# 清理过期 nonce（保留 2× 签名窗口内的），返回删了几行
curl -s -X POST -H "X-Operator-Token: $OP" \
     "localhost:8091/api/v1/maintenance?nonce_keep_sec=600"
# → {"ok":true,"pruned_nonces":0,"keep_sec":600}
```

`checked` 是**真验过的行数**，不是扫过的行数 —— 升级上来的库有一段历史行没链上，
它们不计入 `checked`，只在 `unchained` 里如实报出来（不假绿）。
`keyed=false` 表示没设 `GATEWAY_AUDIT_KEY`：链用公开常量算，挡得住无意改动、
挡不住「改完把每行哈希重算一遍」的人。

### 先设钥匙（不设 = 没加固）

```bash
export GATEWAY_OPERATOR_TOKEN="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
export GATEWAY_AUDIT_KEY="$(python3 -c 'import secrets;print(secrets.token_hex(32))')"  # 审计链密钥
```

不设会落到**可预测的内置默认值**，而网关会自己招认这件事：

```bash
curl -s localhost:8091/api/v1/health | grep operator_token_default   # true = 还没加固
```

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

## 拉到本地怎么测

**第一件事就跑这个：**

```bash
bash tests/test_all.sh
```

它自己探测上游、跑完三套信号灯、报结果、给退出码；没上游时**显式打印跳过了什么**
（不是静默绿）。指上游：

```bash
git clone https://cnb.cool/dongdongxiaozu/dongjiagoushi.git
GAPD_LOCAL_AGENT="$PWD/../dongjiagoushi/local-agent" bash tests/test_all.sh
```

也可以单跑某一套：

```bash
bash tests/test_agent_gateway.sh       # 网关：15 组 119 条（含 9 发变异验证）
bash tests/test_admin_console.sh       # 管理台：4 组 21 条（无上游时第 3 组 SKIP）
bash tests/test_agent_contract.sh      # 信息契约：8 组 42 条
bash tests/test_agent_signing.sh       # 签名与防重放：7 组 67 条
bash tests/test_mode_switch.sh        # 模式开关：12 组 75 条（+ 35 发变异验证）
bash tests/test_branch_convergence.sh  # 分支收束：5 组 24 条（读远端，需网络）
```

### 三种环境，跑出来的东西不一样

| 环境 | 管理台 | 契约 | 网关 | 分支收束 | repro 脚本 | `test_all.sh` 退出码 |
|---|---|---|---|---|---|
| 没有上游、远端已收束 | 21/0 + 1 SKIP | 42/0 | 119/0 | 22/0 + 2 SKIP | 全部 SKIP | `0` |
| 没有上游、**远端没收束** | 21/0 + 1 SKIP | 42/0 | 119/0 | **≤22 且有红** | 全部 SKIP | **`1`** |
| 有上游（**未打批次**） | 27/0 | 42/0 | 119/0 | **≤22 且有红** | 12 FAIL / 1 PASS / 1 SKIP | **`1`** |
| 有上游（**打过 P1..P7/M1..M6/CP1-b/M5-A**） | 27/0 | 42/0 | 119/0 | **≤22 且有红** | 14/14 PASS | **`1`** |

> 表里「分支收束」那栏是**会变的**，不是永远：它答的是远端此刻的样子。
> 2026-11-08 这次收束之后，本仓是 `main` 与默认分支同头、只剩 1 条分支、0 条带独有内容 → `22/0 + 2 SKIP`。
>
> 这个数字来回改过四次，每次都值得记一笔 —— 因为它们**全是判据自己的 bug**：
>
> | 数字 | 当时错在哪 |
> |---|---|
> | 5 → 7 | 数少了：旧判据只看得见「分支还在、ref 没被顶掉」的那几个，分支一删就当成已核对 |
> | 8 | 数多了：`merged` 有两种以上，squash 合并和「合完又往前推」的头 sha 必然变，全被报成丢件 |
> | 3 | 判据换成**内容**（PR 带来的文件，主干上 blob 相同才算落下），缺文件与内容不同分开报 |
> | 4 → 0 | 2026-11-08：那 4 条**不是丢件**，是 `main` 落后。快进之后自己就绿了 —— 判据没错，是我把「落后」读成了「丢了」 |
>
> 还有两次更值得记，都是「恒绿」——**判据拿自己跟自己比，怎么比都绿**：
> 4.1 曾经是 `rev-list A..A`（基准与主干同源）；4.2 曾经是 `same_head $REMOTE/$TRUNK $TRUNK_SHA`
> 而 `TRUNK_SHA` 就是 `rev-parse $REMOTE/$TRUNK`（换个变量名，同一颗 sha 自己跟自己比）。
> 4.1 现在的处置是 **SKIP 并说明原因**；4.2 换成「默认分支 vs 主干两个不同名字」，并新增 4.2d
> 拿夹具验它的鉴别力。细节见 [docs/BRANCH-CONVERGENCE.md](docs/BRANCH-CONVERGENCE.md) §0.4。
>
> 修法在分支侧（合掉或删掉），**代码不用动**。它绿不绿取决于远端，不取决于你 clone 的是哪一支。

**红有三种，读法完全相反**（`test_all.sh` 末尾会再打一遍，别混）：

| 哪套红 | 真相 | 要动什么 |
|---|---|---|
| 管理台 / 契约 / 网关 / 签名 | 本仓代码坏了 | 改代码 |
| **分支收束** | 默认分支没收到合并，或有分支带主干没有的内容 | 改**分支**（合 / 删 / 改默认分支），不是代码 |
| repro 脚本 | 上游没打 patch，缺陷还在（脚本是复现器，不是自测） | 给上游打 patch，不是改脚本 |

第二类（分支收束）是 Issue #29 的病根，判据见
[docs/BRANCH-CONVERGENCE.md](docs/BRANCH-CONVERGENCE.md) §0：

```bash
bash tests/test_branch_convergence.sh   # 退出码 0 = 默认分支收齐了、没有分支带独有内容
```

它认的不是 PR 的 `state`，也不是 `mergeable_state: merged`，只有两件硬事实：
**默认分支头 == 主干头**、**每个分支的内容是不是主干的子集**。

另外两个「不骗自己」的口径，用之前值得知道：

- **默认分支名不写死**：从 `git ls-remote --symref origin HEAD` 取。
  本仓此刻是 `auto/agent-collab-research-3843`，不是 `main`。
- **拿不到数据就 SKIP，不报绿**：`cnb pulls list-pulls` 读不到 PR 列表时第 5 组走 SKIP，
  输出里明说「没核对」——`没跑` 和 `跑过且通过` 是两件事。

**repro 脚本红，红的意思和别人不一样。** repro 脚本打的是上游代码：
上游没打那批 patch，脚本 FAIL 是在**证明缺陷还在**（它本来就是个复现器），
不是本仓坏了。所以 `test_all.sh` 照实给 `1`，同时把这句话打出来——
「红是事实，怎么读这个红是另一回事」。想让它绿，就给上游打 patch，不是改脚本。

脚本口径的唯一源是 [README-REPRO.md](README-REPRO.md) §4 的 `e087f5f` 基线矩阵——
拿上游 `main` 当基线比会得到一屏假失败（实测：`main` 与 `e087f5f` 的 `local-agent`
只差一个 `dsh-adapter` 提交，但 `main` 上**同样没打这七批 patch**，跑出来是同一屏 FAIL），别踩。

> 顺带说明：契约信号灯在**有源但库没建表**时也是绿的。它锁的是「四类失败可区分」，
> 而不是「上游必须是建好表的」——有源未建表会走「未建表」那一类，照样通过。

管理台无上游时第 3 组显式 **SKIP**（不是静默绿）。四套断言都做过变异验证——
拆掉即转红：网关 **11 + 12 + 7 发**、管理台 8 发、信息契约 **15 发**全 RED
（见 `docs/SECURITY.md` §7 / `docs/ADMIN-CONSOLE.md` §5 /
`docs/AGENT-CONTRACT.md` §7）。

> 变异验证也会假绿。`docs/SECURITY.md` §7.3 记了本轮踩的 5 个坑
> （共享库、`env -u` 折行、崩溃被判成绿、驱动脚本 import 原仓库、白名单硬编码）——
> 那 5 条现在都是脚本里的注释，不是事后复盘。

## 与上游的关系

本仓**不复制**上游代码。管理台只做「探测 + 转述」；网关只做「协议」，两者都不 import 上游。
M1–M6 的修法是 **patch 形态**（交上游 apply），本仓存 patch、不存实现——
否则 patch 会失去落点，也就多出一个会漂移的事实源。
