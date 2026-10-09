# 多 Agent 协作 · 调研核验与现状差距映射

> 角色：架构·总师助理（专项：框架修正 / 保总师上下文纯净）
> 日期：2026-10-08 · 对应 Issue #1 / PR #2
> 上游产物：`docs/research/2026-10-agent-collaboration-landscape.md`（430 行，CodeBuddy 调研）
> **本报告不重做调研**，只做两件总师需要的事：**核验外部结论是否可信** + **把结论落到我们自己的框架上，标出差距与待裁决点**。

---

## 0. 结论先行

1. **上游调研可信**：22 篇 arXiv 论文 + 9 个开源参考全部**逐条核验为真**（标题/ID/星数一致），不是编造。**可以作为架构决策依据。**
2. **但上游报告有一个结构性缺口**：它只看了「外面有什么」，**完全没盘点「我们自己已经有什么」**。而我们仓库 `dongjiagoushi` 里，**STORM / Planfence / ATR / ESAA / Reject-and-Rerun 这五篇「核心层」已经有大半是可运行代码**，不是空白。若照上游报告从零建「核心层」，就是在**重复造自己已有的东西**——正好犯 Issue #1 明确要防的错。
3. **真正的差距不是「缺五篇」，而是三处「半成品」**：① 版本冲突检测是**版本号比对**（弱版乐观锁）；② 没有任何**推导血缘 `derived_from`**；③ 核心协作引擎**未接入主执行链**（`orchestrator` 只用了 peer，没用 engine）。这三处补上，成本远低于重建。
4. 已标出 **6 个待总师裁决的架构决策点（DD-1~DD-6）**，我不越权拍板，交总师判断方向。

---

## 1. 外部结论核验（先把地基验真）

核验方式：`export.arxiv.org/api/query?id_list=<id>` 逐条取标题比对；GitHub `api.github.com/repos/<r>` 取星数。**全部命中，无幻觉。**

**核心五篇（痛点直接对口）**

| 论文 | ID | 核验标题 | 结论 |
|---|---|---|---|
| STORM | 2605.20563 | Multi-agent Collaboration with State Management | ✅ 真 |
| Planfence | 2609.03340 | Fresh Memory, Stale Plans: Derivation Currency… | ✅ 真 |
| ATR | 2609.08015 | From Version Conflicts to Decision Conflicts… | ✅ 真 |
| ESAA | 2602.23193 | ESAA: Event Sourcing for Autonomous Agents… | ✅ 真 |
| Reject-and-Rerun | 2609.31490 | Authority at Commit Time: Reject-and-Rerun… | ✅ 真 |

其余 17 篇（DATS/MACGen/CodeCRDT/Governed Shared Memory/llmmas-otel/AgenticFlict/MCP-vs-A2A…）**标题均逐条比对一致**，详见上游报告 §7 清单。

**开源参考（星数为核验当日实测）**：openai/symphony 27.6k · openai-agents-python 29.9k · google/adk-python 21.7k · google/sam 956 · microsoft/agent-framework 14.0k · MetaGPT 70.8k · trigger.dev 16.5k · hatchet 8.1k · letta-ai/agent-file 1.2k —— 全部存在，量级与报告一致。

> **核验结论：上游调研可直接采信。** 争议不在「论文真假」，而在「我们该怎么用」。

---

## 2. 【核心缺口】我们自己已经有什么（上游报告漏掉的一半）

把 `dongjiagoushi` 现有代码与「业界 8 层共识骨架」逐层对齐，结果是**大部分地基已存在**：

| 业界骨架层 | 我们现有的 | 位置 | 成色 |
|---|---|---|---|
| ① 声明式 Agent 定义 + 仓库内 policy | 15+ 角色定义 + `team.yaml` DAG + 契约思路 | `.cnb/settings.yml`、`local-agent/team.yaml` | ✅ 已有 |
| ② 事件驱动触发 → 单一权威 Orchestrator | 调度中枢 dispatcher（事件源+规则引擎+Action 队列+人工闸门） | `local-agent/dispatcher/` | ✅ 已有 |
| ③ Per-item 隔离 + claim 去重 | guard 去重/去抖/幂等/频限 + `gid` 全局唯一 + 分形小组 | `dispatcher/guard.py`、`scale/`、`fractal.py` | ✅ 已有 |
| ④ **状态中介层（STORM）** | **`collab` 协作引擎**：loc:// 寻址 + 层级空间 + ACL + 版本整合 + 小组提交 + `conflicts()` | `local-agent/collab/engine.py` | ⚠️ **半成品**（见 §3） |
| ⑤ 只传结构化 artifact + 记忆门 | 记忆库（LanceDB/云端双兼容 + 语义触发） | `src/memory/` | ⚠️ **半成品**（缺写入门/检索门） |
| ⑥ **提交时受理权威（Reject-and-Rerun）** | dispatcher 人工审核闸门 + 驳回迭代闭环 + 受理队列 | `dispatcher/queue.py`、`reject.py` | ⚠️ **半成品**（缺依赖比对/幂等预留） |
| ⑦ **事件溯源（ESAA）** | `data/admin.record_event` + `repository.replay_topic` + progress 表 | `local-agent/data/` | ⚠️ **半成品**（缺 append-only 契约 + 哈希校验 + 物化视图） |
| ⑧ OpenTelemetry trace + 故障注入 | **无** | — | ⛔ **缺失** |

**另有我们独有的、业界骨架里没有的资产**（别丢）：
- **目标进度尺 `goal_meters` + 监控哨兵 sentinel**（停滞/横跳/重复错误机器判定 + 1级打断/2级上报）——这正是「防无效努力」的量化闭环，比论文里的 sentinel 概念更落地。
- **分发深度 L1→L4 模型**（声明→分发→触发接单→真实工作），直接回答「派了活没人干」。
- **规模承接体系 fusion（micro/small/medium/large/huge）**——**与 DATS「难度感知拓扑」是同一件事**，且已实现档位路由，不必再引入 DATS 另建。
- **接力卡校验 relay_card**（强制完整 `@org/repo(角色)` + `[触发:...]`，CI 可拦断链）。
- **缓存命中主线 cache-first + 5 层复用**——论文里只有零散 Gated-Memory，我们是系统级。

> **一句话**：上游报告的「P0 建 STORM / P1 建 ESAA / P1 建受理权威」，对我们不是「从零建」，而是「**把已有半成品补完 + 接进主链**」。方向对，但工作量与风险被高估了，且**照抄会有重复造轮子的真实风险**。

---

## 3. 三处真差距（把「半成品」说清楚）

### 差距 A · 版本冲突检测太弱（对应 STORM + ATR）

现状 `collab/engine.py:update_entity_with_base()` 的冲突判定，是拿提交者声明的 `base_vno` 与当前 `latest_vno` **做版本号比对**：

- 这只能回答「**版本变了没有**」（= 论文说的 version conflict）；
- **回答不了「变了之后，我这个动作的理由还成不成立」**（= decision conflict，ATR 的核心区分）；
- 而且 `base` 由调用方自己传，**上游没有强制记录「我是基于哪个版本算出来的」**，等于乐观锁的 base 可被写错。

→ 结果：**version conflict 能测到，decision conflict 测不到**；`conflicts()` 只会报「有冲突版本」，不会告诉总师「这个冲突是否推翻原计划」。

### 差距 B · 零推导血缘（对应 Planfence / derivation currency）

全仓搜索 `derived_from` / `lineage` / `derivation`：**0 命中**。

- 意味着产物（plan / 提交 / 提案）**不记得自己是从哪些输入、哪个版本推导出来的**；
- 于是「fresh memory, stale plan」必然发生：手里的需求是最新的，执行的是旧需求推出来的计划，**且机器抓不到**（因为比的是 observation currency，不是 derivation currency）。

→ 这是**版本不对齐问题的真正根因**，也是**单点收益最高**的一处。

### 差距 C · 核心协作引擎没接进主执行链（最隐蔽、最危险）

`orchestrator.py` 里只 `from collab import peer`（同岗协作），**没有调用 `collab/engine.py` 的实体注册/ACL/版本整合/小组提交**；`sentinel` 也只在部分路径接线。

- 也就是说：**我们造了一台「状态中介层」引擎，但主管道没走它**——真跑起来时，多 agent 的写仍然绕过了 ACL 与版本整合。
- 这正是 Issue #1 担心的「**不看最新进度，开发个半成品**」在我们自己身上的体现：**半成品已经存在了**。

---

## 4. 待总师裁决的架构决策点（DD-1 ~ DD-6）

> 以下由总师判断「是否做架构调整 / 走哪条路」；我只负责把选项、影响面、取舍列清，不代拍。

| # | 决策点 | 选项 | 影响面 | 我的建议（供参考，不代拍） |
|---|---|---|---|---|
| **DD-1** | 核心层「**补完 vs 重建**」 | A 补完现有 `collab`+`sentinel`+`data`；B 按论文从零建 STORM 层 | A 成本低、保上下文；B 重复造轮子、与现有 15+ 角色冲突 | **A**（上游报告的 P0 应改写为「补完」而非「新建」） |
| **DD-2** | 是否**强制**引入 `derived_from` 血缘 | A 产物 schema 强制带输入版本；B 可选、不强制 | 强制=可测但改所有产物；可选=抓不到 stale plan | **A**，但**先只覆盖 plan/提交两类产物**，不全量铺开 |
| **DD-3** | 冲突检测升级到 decision conflict 的**范围** | A 全量正当性条件；B 先做「阻断 / 重规划」两种结果 | A 完备但重；B 覆盖多数场景 | **B**，留 A 的扩展位（对齐 ATR 的 9.3μs 单条件重检思路） |
| **DD-4** | 是否把 `collab/engine` **接进 orchestrator 主链** | A 接（真跑走状态中介）；B 不接（保持现状） | A 才能兑现「写时冲突检测」；B 引擎永远是摆设 | **A**，且应作为**最高优先**（差距 C 是根因） |
| **DD-5** | 事件溯源**做到哪一层** | A 完整 ESAA（append-only + 哈希 replay + 物化视图 + 契约）；B 沿用现有 record_event 增强 | A 可取证可重放；B 够用但不防「已完成被覆盖」 | **B→A 渐进**：先给现有事件流加「append-only 语义 + replay 校验」，再谈契约 |
| **DD-6** | 难度感知路由**是否引入 DATS** | A 引入论文 DATS；B 复用已有 `fusion` 档位 | B 已实现 micro→huge 档位+角色子集，等价能力 | **B**（别为了论文而论文，我们已有同类实现且更贴业务） |

---

## 5. 目标进度尺（goal_meters）

北极星 = **「多 agent 并发协作不互踩、版本可对齐、冲突在写时被拦」在真实任务上跑通并留痕**。

| 阶段 | current | goal_total | distance | delta |
|---|---|---|---|---|
| 上游调研完成 | 0.35 | 1.0 | 0.65 | +0.35（本次承接） |
| 本次核验+差距映射完成 | 0.45 | 1.0 | 0.55 | +0.10 |
| DD-1~DD-6 裁决后（待总师） | 0.45 | 1.0 | 0.55 | 0（等裁决） |
| 差距 C 接线完成（预计） | 0.65 | 1.0 | 0.35 | +0.20 |
| 差距 B 血缘落地（预计） | 0.80 | 1.0 | 0.20 | +0.15 |
| 真实任务验证通过（预计） | 1.00 | 1.0 | 0.00 | +0.20 |

> 口径说明：current 为「已可核验完成度」估计值，非自评达标；每次推进须以落盘产物 + 测试为凭据再改数。

---

## 6. 风险与折中

| 风险 | 等级 | 说明 | 规避 |
|---|---|---|---|
| 照抄上游报告导致重复造轮子 | **HIGH** | 报告未盘点存量，P0 可能建出已有能力 | 本报告 §2/§3 已标出，DD-1 建议补完 |
| 引擎未接线（差距 C）持续存在 | **HIGH** | 「以为有、其实没生效」，最易误判进度 | 列为最高优先，接进主链并加测试 |
| `derived_from` 强制改所有产物 | MEDIUM | 改动面大、易拖慢 | 先只覆盖 plan/提交两类 |
| 论文方案与既有业务语义冲突 | MEDIUM | 论文是通用场景，我们是架构协作域 | 一律先映射到现有实体（loc://、goal_meters、gid）再落地 |
| 一次性大改污染总师主线 | MEDIUM | 正是本角色要防的 | 本报告只做核验与映射，**改动等总师裁决后再执行** |

---

## 7. 交给总师的判断请求

**请总师就 DD-1~DD-6 给出裁决**（尤其 DD-1 补完/重建、DD-4 是否接线）。裁决后：

- 若判定「补完 + 接线」→ 由本角色（总师助理）落地改框架，总师把关方向；
- 若判定「需新建核心层」→ 请总师明确新建边界与既有 `collab` 的去留，避免两套并存；
- 涉及「是否做架构调整」由总师判断，本角色不代拍责任归属。

---

## 8. 一句话

**外面是真的（22 篇 + 9 库全部核验为真），但我们不是空的。**
真差距是三处半成品：**冲突检测太弱、没有推导血缘、核心引擎没接进主链**。
建议把上游的「P0 建核心层」改写为「**P0 补完已有核心层并接线**」——省一半工，且不犯 Issue #1 要防的错。
