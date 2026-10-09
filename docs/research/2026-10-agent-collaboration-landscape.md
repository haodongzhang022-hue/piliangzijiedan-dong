# 多 Agent 协作体系 · 现状调研报告

> 调研日期：2026-10
> 目的：在自研前把「多 Agent 批量建立 / 触发条件 / 协作机制 / 同写与版本对齐」这条线上，
> 学术界与工业界**已经做到哪一步**整理清楚，避免重复造一个半成品。
> 结论先行：**这几个问题都已被单独立题并给出可复用范式，业界正在收敛到同一套答案。**

---

## 0. 需求拆解（先把我们自己的话翻译成业界术语）

| 我们的说法 | 业界术语 | 现状 |
|---|---|---|
| 批量建立 agent、完善触发条件 | Agent 定义 / 声明式配置 + 事件驱动触发 | 成熟，有标准 |
| 各种工具、提示词、记忆、MCP | Tool / Prompt / Memory / MCP | 成熟，MCP 已是事实标准 |
| 审核索引触发机制 + 任务侧 agent 预处理 | Harness Engineering / 事件路由 / 预处理流水线 | 有最佳实践，无统一标准 |
| agent 与正则化内容触发协作 | 编排拓扑（orchestration topology）/ 消息协议 | 有标准（A2A / MCP） |
| **协作机制（主要）** | Multi-Agent Collaboration | 论文密集，2026 年爆发 |
| **同写冲突 + 版本不对齐（核心痛点）** | Concurrent Edit Conflict / State Alignment / Derivation Currency | **已有直接对口论文，见 §3** |

关键判断：我们踩的坑，**不是没人踩过**，而是散落在 4 个不同学科社区（MAS 理论 / 软件工程 / 分布式系统 / Agent 平台工程）。
所以先别写代码，先选范式。

---

## 1. 学术侧：必须知道的 5 条主线

### 1.1 协作拓扑：固定拓扑是错的

- **《Learning How Much to Collaborate: Difficulty-Aware Topology Selection for Multi-Agent Code Generation》** (arXiv:2609.13890, 2026-09)
  - 在 614 道题上测 5 种拓扑：**难度越高的题，层级协作相对单 Agent 的收益从 +2.4 涨到 +21.1 分，但 token 成本约 10 倍**。
  - 结论：**用「每个任务都一样的拓扑」是错误的粒度**；应该按任务难度动态选拓扑，在同等预算下比较。
  - 对我们直接可用：不同 Issue 走不同协作强度（简单任务单 agent，复杂任务才上多 agent）。

- **《Inference-Time Graph Engineering for Multi-Agent LLM Workflows》ReActNet** (arXiv:2609.05774, 2026-09)
  - 不优化静态拓扑，而是**为每个任务编译一张「时序工作流图」**，每条边带自然语言指令（谁给谁传什么）。
  - **把「图编译」和「图执行」分离**，使协作关系显式、可检查、任务条件化，不需要 RL 训练。
  - 对我们直接可用：协作关系应该是一份**可审查的声明**，而不是藏在 prompt 里。

### 1.2 协作开销：不是所有步骤都值得执行

- **《Learning What to Skip: Counterfactual Credit Assignment for Efficient Multi-Agent LLM Workflows》LW2S** (arXiv:2609.30734, 2026-09)
  - 把「跳过某个环节」建模为反事实信用分配：**执行所有环节会浪费算力，甚至会覆盖掉已经正确的中间答案**。
  - 用 skip 干预日志学习各环节的条件价值，配 domain guard 决定跳过。
- **《Gated-Memory Routing》** (arXiv:2609.00237, 2026-08)
  - 用学习到的「记忆写入门 + 检索门」，只把**非冗余**的推理步骤写入执行记忆，再按需供给每个 agent，
    避免「全量 history 塞给后续决策」造成的 execution-history overload。
  - HumanEval 上比最强 baseline 再降 31.9% 推理成本。
- **《ProgRouter》** (arXiv:2608.25992, 2026-08)
  - 按任务进度动态路由到不同 LLM/agent，而不是 query 级一次性决策。

> 启示：协作机制不是「越多越好」。**必须内建跳过/路由/预算控制**，否则 token 成本会失控。

### 1.3 上下文划分：别共享全部对话

- **MACGen** (arXiv:2608.25457, 2026-08)
  - 明确批评「shared-dialogue multi-agent feedback」会**模糊角色边界 + context bloat**。
  - 方案：**每个 agent 只接收上游阶段的结构化产物，而不是完整对话历史**，强制角色专精。
  - CWEval / BaxBench 上 F&S@1 提升 19.61 / 10.57 个百分点。
- **StateBridge** (arXiv:2608.13317, 2026-08)
  - 更进一步：**训练无关**地把发送方最后一层隐状态对齐到接收方输入空间（闭式正交变换），
    用连续 prefix 代替离散文本传输，绕开「文本离散瓶颈」。

> 启示：我们做「正则化内容触发协作」时，正确的做法是**传结构化产物（artifact），不传对话记录**。

---

## 2. 工业侧：参考实现已经存在（这部分最值钱）

### 2.1 OpenAI

| 项目 | 关键点 | 对我们的价值 |
|---|---|---|
| **openai/symphony** (27.5k★) | 把项目工作变成**隔离的、自治的实现运行**；监控 issue tracker → 每个 Issue 建独立 workspace → 跑 agent session → 回报 CI/评审/walkthrough 证据 → 验收后安全落地 PR | **与我们目标几乎一致**，SPEC.md 可直接当设计基线 |
| **openai/openai-agents-python** (29.8k★) | 轻量多 agent 工作流框架 | 编排层实现参考 |
| **openai/swarm** (22k★) | 轻量 orchestration 教学实现 | 概念参考 |
| **Harness Engineering**（OpenAI 文章） | "harness engineering" = 围绕 agent 的工程化护栏 | 名词对齐 |

**Symphony SPEC 中最值得直接抄的几条设计（强烈建议）：**

1. **单一权威编排状态**：一个 orchestrator 拥有 in-memory runtime state（running / claimed / retry / totals）。
   —— 不要多个 agent 各自维护「我以为的进度」。
2. **Per-issue workspace 隔离 + 确定性路径**：`workspace_key` = issue identifier 清洗 + 哈希后缀防碰撞。
3. **Policy 放在仓库里**：`WORKFLOW.md`（YAML front matter + prompt body），**工作流策略随代码版本化**。
   —— 这一条直接回应我们「提示词/触发条件散落」的问题。
3. **workspace 在多次 run 之间保留**（deterministic & preserved），支持重启恢复。
4. **claim 机制**：`claimed` 集合保证同一个 Issue 不会被并发 dispatch 两次。
5. **状态变化即停止**：issue 状态变更使 run 不再 eligible 时，主动停掉正在跑的 agent。
6. **凭据最小化**：tracker secret 由宿主持有，**不下发给 coding-agent 子进程**。
7. **收尾状态不一定是 Done**：可以是 `Human Review` 这样的人工交接状态。

### 2.2 Google

| 项目 | 关键点 |
|---|---|
| **google/adk-python** (21.7k★, ADK 2.0) | 图执行引擎：routing / fan-out+fan-in / loops / retry / **state management** / 动态节点 / human-in-the-loop / 嵌套工作流；**Task API** 提供结构化 agent 间委派（多轮任务模式、单轮受控输出、混合委派） |
| **google/sam** (952★) | **Agent Mesh**：agent 私有网络。节点发布/发现工具与模型，**默认不可达**，策略按 service name 授权，身份来自 OIDC |
| **google/ax** (13.2k★) | Agentic orchestration runtime |
| **google/mantis** | 让 coding agent 自主发现/复现/修复漏洞 |

**ADK 2.0 的 Workflow Runtime + Task API 是当前最接近「声明式协作 + 状态管理」的生产级开源实现**，
而 **SAM 的 Mesh 模型回答了「批量建立 agent 后它们怎么互相发现和授权」**（默认拒绝 + 按名授权 + OIDC 身份）。

### 2.3 Microsoft / 其他

- **microsoft/agent-framework** (14k★)：orchestrate & deploy AI agents / multi-agent workflows。
- **FoundationAgents/MetaGPT** (70.8k★)：SOP 驱动的多 agent 软件公司范式（`MetaGPT` / `ChatDev` 论文是经典基线）。
- **triggerdotdev/trigger.dev** (16.5k★)、**hatchet-dev/hatchet** (8.1k★)：
  **durable workflow / 后台任务编排引擎** —— 这类「持久化执行」引擎是解决 agent 长时间运行 + 状态恢复的成熟方案，别自己写。
- **letta-ai/agent-file**：`.af` 开放文件格式，**序列化有状态 agent**（记忆 + 配置）—— 对应我们「批量建立 agent」。
- **go-kratos/blades**、**trpc-group/trpc-agent-go**：Go 生态的生产级 agent 框架（graph workflow / memory / A2A / MCP / evals）。

### 2.4 协议层

- **MCP (Model Context Protocol)**：工具/上下文接入的事实标准。
- **A2A (Agent2Agent)**：agent 间协作协议。
- **《A Comparative Study of MCP and A2A for Inter-Agent Coordination in LLM-Based Systems》** (arXiv:2607.23884, 2026-07)
  - 结论很有用：**MCP 能以更轻的实现支持受约束的 agent 间协作，但「会话状态管理」和「任务生命周期」必须自己在应用层实现**；
    A2A 对**有状态多轮协作**有原生抽象（task & lifecycle），但实现与协调复杂度显著更高。

> 选型建议：**工具接入用 MCP，任务级协作若要上就上 A2A；但状态管理无论选谁都得自己做**——这正是我们要建的核心。

---

## 3. 【核心】同写冲突 + 版本不对齐：direct-hit 论文清单

这一节是我们痛点的**直接答案**，按重要性排序。

### 3.1 并发编辑共享代码库 → STORM（最对口）

**《Multi-agent Collaboration with State Management》STORM** (arXiv:2605.20563, 2026-05)

- 问题陈述和我们一模一样：
  > "when multiple agents edit a shared codebase concurrently, their changes can **silently conflict** and **inconsistent views** lead to **integration failures**."
- 指出**主流做法（git worktree 隔离，一 agent 一个 worktree）是错的**：它把冲突解决**推迟到事后 merge**，恢复成本极高。
- STORM 方案：**用中介层管理 agent 与共享工作区的交互**，保证
  1. 每个 agent 看到一致的代码库视图（consistent view）；
  2. **冲突在 write time 就被检测和解决**，而不是 merge time。
- 效果：Commit0-Lite 上比 git-worktree baseline **+18.7**，PaperBench +1.4，成本持平或更优；
  结合单 agent run 后两榜最高分 87.6 / 78.2。
- **结论（原文）**：*explicit state management is a more effective foundation for multi-agent collaboration than workspace isolation.*
- 且 **STORM 可无缝插入任意多 agent 系统**。

> **这是我们要做的那层。** 不要用 worktree 隔离 + 事后 merge。

### 3.2 无锁并发写 → CodeCRDT

**《CodeCRDT: Observation-Driven Coordination for Multi-Agent LLM Code Generation》** (arXiv:2510.18893, 2025-10)

- 范式：agent **不靠显式消息传递**协调，而是**观察一个带可观察更新的共享状态**，靠 CRDT 保证**确定性收敛（strong eventual consistency）**。
- 结果（600 次试验）：**100% 收敛、零 merge 失败**；但速度上 **部分任务提速 21.1%，部分任务减速 39.4%**。
- 关键发现：**语义冲突率仍有 5–10%** —— 结构无冲突 ≠ 语义无冲突。

> 启示：CRDT 能解决「结构同写」，但**解决不了语义冲突**。语义层必须另有机制（见 3.3 / 3.4）。

### 3.3 版本冲突 vs 决策冲突 → ATR（概念上最深刻）

**《From Version Conflicts to Decision Conflicts: Selective Revalidation for Long-Running AI Agents》** (arXiv:2609.08015, 2026-09)

- 场景：agent 读状态 → 推理 → 等工具/人工审批 → **很久之后**才执行外部动作。这中间状态可能已经变了。
- 核心区分（**这是最该被我们内化的概念**）：
  - **version conflict**：检测到版本变了。
  - **decision conflict**：版本变化**导致这个动作的理由不再成立**。
  - 二者**不等价**。例子：原批准 80 元退款（上限 100）→ 客户改名（只影响展示元数据，**不是 decision conflict**）；上限改 90（仍允许）；上限改 50（**是 decision conflict**）；别人已退款（必须防重复）。
- ATR 方案：记录**支撑该待执行动作的、显式的、可执行的「正当性条件」**，变更发生时**只重检受影响的那些条件**，然后选择：保留 / 只刷新非决定性元数据 / 要求重新规划 / 阻断执行。
- 效果：210,000 次受控执行 / 15 种变更情形，**与开发者指定结果完全一致，零误放行零误阻断**；持久化场景下每次变更平均只评估 0.6 个条件（全扫描是 6.0）；
  4093 次已记录读取：**9.3 μs vs 2595.9 μs**。

> **标准乐观并发控制只会告诉你「变了」，不会告诉你「这个变化是否推翻了我的动作」。** 我们要建的是后者。

### 3.4 版本变新了但计划是旧的 → Derivation Currency / Planfence

**《Fresh Memory, Stale Plans: Derivation Currency for Distributed LLM-Agent Memory》** (arXiv:2609.03340, 2026-09)

- 命名了一个失败模式 —— **fresh memory, stale plan**：
  agent 通过共享记忆继承了一个 plan，它**手里是最新的需求，但执行的是基于旧需求推导出的 plan**。
- 为什么现有 freshness check 抓不到：它们比较的是「本地副本 vs 当前状态」（**observation currency**），
  而不是「这个 plan 当初是从哪些输入推导出来的」（**derivation currency**）。
- Planfence 方案：**存储的 plan 带「其输入的精确链接」**；执行受保护动作前，沿链接走到
  **action-specific dependency frontier**，向每个输入的所有者询问当前 head，只刷新变化的部分，允许**一次重规划**，否则阻断。
- 效果：修好「保留继承输入版本」这一点后，检出率从 **0/30 → 30/30**；
  30 个五 agent 实况工作流中，只做 freshness 的执行器 **每次都执行了陈旧 plan**，Planfence 全部正确完成。
- 延迟：每次动作 stall 143–237 ms（跨 64× 更新率范围稳定）；而 per-update 同步在 52→1196 ms 之间增长。
  **只在最低更新率下同步才更便宜**。定向查询 8.1 KiB/动作（全键校验的 1/10）。

> **这是我们「版本不对齐」问题最精准的形式化。** 关键动作：**plan 要记住自己的输入版本（derivation lineage）**。

### 3.5 提交时授权 → Reject-and-Rerun

**《Authority at Commit Time: Reject-and-Rerun Semantics for Governed Agentic Systems》** (arXiv:2609.31490, 2026-09)

- 原则：agent 是**提案生产者**，一个逻辑上权威的服务是**受治理副作用（effect）的唯一权威**。
  **任务跑完 ≠ 获得机构授权**（snapshot 可能早已失效）。
- 准入时：服务比对 proposal 声明的依赖 + 组件清单与当前状态 → 应用当前 verifier →
  要么**为幂等副作用预留（transactional outbox）**，要么**拒绝受影响的工作并重新同步+重跑**；
  **不受影响的工作可以继续**。
- 组成：乐观并发控制 + 语义验证 + 事务性 outbox。
- 特别点：它的 read set 里包含 **normative authority（规范权威）** 和 **产出该提案的模型组件**。

> 我们的「任务侧审核索引触发」应该就是这个角色：**唯一的受理权威（admission authority）**。

### 3.6 共享记忆的治理 → Governed Shared Memory

**《Governed Shared Memory for Multi-Agent LLM Systems》** (arXiv:2606.24535, 2026-06)

- 形式化 fleet-memory 问题，点名 **4 个基础失败模式**：
  1. **unauthorized leakage**（越权泄漏）
  2. **stale propagation**（陈旧传播）
  3. **contradiction persistence**（矛盾长期共存）
  4. **provenance collapse**（来源塌陷）
- 给出 4 个系统级原语：**scoped retrieval / temporal supersession / provenance tracking / policy-governed memory propagation**。
- 生产环境实测暴露的两个架构坑（**值得警惕**）：
  - **非对称作用域执法**：租户隔离正常，但按 id 直取（GET-by-id）时 **sub-tenant 作用域被绕过**。
  - **流水线顺序冲突**：矛盾取代逻辑对已准入写入有效，但一个**同步的近重复闸门会更早拒掉矛盾写入**，
    导致异步矛盾检测器根本没机会评估。
- 结论：**长上下文检索本身不足以支撑生产级多 agent 记忆**，必须有显式的系统级抽象；且**必须跑真实环境**才能暴露仅靠设计发现不了的执法与顺序问题。

### 3.7 事件溯源 → ESAA（非常适合做我们的骨架）

**《ESAA: Event Sourcing for Autonomous Agents in LLM-Based Software Engineering》** (arXiv:2602.23193, 2026-02)

- 核心思想：**把 agent 的「认知意图」与「项目状态变更」分离**。
  - agent **只输出结构化意图**（`agent.result` / `issue.report` 的校验 JSON）；
  - **确定性 orchestrator** 负责校验、把事件追加写入 append-only log（`activity.jsonl`）、
    施加文件写入副作用、投影出可验证的物化视图（`roadmap.json`）。
- 配套：**边界契约 `AGENT_CONTRACT.yaml`**、metaprompting 配置（PARCER）、**带哈希的 replay 校验**（`esaa verify`），
  保证已完成任务的不可变性与取证可追溯。
- 验证：单 agent 项目（9 任务 / 49 事件）+ **多 agent 项目（50 任务 / 86 事件 / 4 个并发 agent / 8 个阶段）**，
  异构 LLM（Claude Sonnet 4.6 / Codex GPT-5 / Gemini 3 Pro / Claude Opus 4.6），
  **真实并发编排**，run.status=success、verify_status=ok。

> **这是「批量建立 agent + 确定性 orchestration + 版本可追溯」最完整的可落地架构**，且已有异构模型并发跑通的证据。
> 还有续作 **ESAA-Conversational** (arXiv:2606.23752)：作为 **event-sourced memory layer**，做**跨异构 coding agent 的连续性、交接（handoff）与策展**。

### 3.8 现实校验：冲突到底有多频繁

- **AgenticFlict** (arXiv:2604.03551)：142K+ AI coding agent PR（59K+ 仓库），107K+ 完成确定性 merge 模拟，
  **29K+ 存在 merge conflict → 冲突率 27.67%**，提取 336K+ 冲突区域。
  → **冲突在 AI 生成贡献里是高频且常常实质性的**，不同 agent 之间差异明显。
- **《Can LLMs Resolve Real Java Merge Conflicts?》** (arXiv:2607.27674)：
  LLM 解决真实 Java 冲突，与开发者自身解决一致率约 55%（保守下界），
  **覆盖率公平比较下 LLM (55–59%) 比最强传统工具 AutoMerge (36.7%) 高 18–22 分**；
  优势**几乎全部来自覆盖率**（工具在 20–90% 冲突上弃权，LLM 不弃权）。
  同时警告：**LLM judge 接受了 5 个不通过确定性结构检查的解决方案中的 4 个** →
  **结构正确性不能委托给 LLM**。
- **《Observability and Fault Injection for LLM-Based MAS in SE》llmmas-otel** (arXiv:2608.24271)：
  基于 **OpenTelemetry 分布式追踪 + 故障注入** 的框架无关工具，
  对 workflow 阶段 / agent 步骤 / agent 间通信 / 工具调用 / LLM 调用做 trace 对齐遥测，支持定点故障注入。
- **《Developing LLM-based MAS in SE: A Mixed-Method Experience Report》** (arXiv:2608.11965)：
  量化评估主流开源 MAS 框架 —— **基础组件覆盖良好，但 agent 遥测（telemetry）等高级能力仍然缺失**。

> 结论：**可观测性（OpenTelemetry trace）是一等公民，不是附加项**；且**结构校验必须用确定性检查器，不能靠 LLM**。

---

## 4. 范式收敛：业界正在走向同一套答案

把上面拼起来，2026 年下半年的共识骨架是这样的：

```
① 声明式 Agent 定义 + 仓库内版本化的 policy（WORKFLOW.md / AGENT_CONTRACT.yaml）
        ↓
② 事件驱动触发（Issue / PR / 评论 / NPC 事件）→ 单一权威 Orchestrator
        ↓
③ Per-item 隔离工作区 + claim 去重（一个 Issue 只被一个 run 拥有）
        ↓
④ 状态中介层（STORM）——写时检测冲突，而非事后 merge
   + CRDT / 乐观并发（结构层）
   + Derivation lineage（语义层，plan 记住输入版本）
        ↓
⑤ 只传结构化 artifact，不传对话历史（MACGen）＋ 记忆写入门/检索门（Gated-Memory）
        ↓
⑥ 提交时受理权威（ATR / Reject-and-Rerun）——version conflict ≠ decision conflict
        ↓
⑦ append-only event log + 投影视图 + 哈希 replay 校验（ESAA）
        ↓
⑧ OpenTelemetry 全链路 trace + 故障注入（llmmas-otel）
```

**我们缺的不是某一环，而是把 ③④⑥⑦ 当成一等公民**。目前多数「多 agent 框架」只做了 ①②⑤。

---

## 5. CNB 平台侧：我们已经有的地基（别重复造）

CNB 平台原生已提供：

| 能力 | 说明 | 对应上面哪一环 |
|---|---|---|
| **NPC（自动化角色）** | 自定义角色 via `.cnb/settings.yml` 的 `npc.roles[]`（name / slogan / prompt / enableThinking / avatar）；`@仓库路径(角色名)` 提及 | ① Agent 定义 |
| **NPC 事件** | `issue.comment@npc` 与 `pull_request.comment@npc` 两种；**单次最多 10 个 NPC 事件**；评论 >100 条后不再触发 | ② 触发 |
| **委托代理模型** | principal（当事人）/ agent（代理人）/ delegated authority（代理权）：**限时 + 限地（当前仓库）+ 限权（角色上限 Developer）** | ⑥⑧ 权限与治理 |
| **`替上班` 工作模式** | 开启后 NPC 可写码、推码、建分支、发 PR、按评审意见改码 | ③④ 执行权限 |
| **NPC 跨仓操作** | 组织级开关，把 CNB_TOKEN 范围放宽到根组织内（只放宽"限地"） | ⑤ 协作范围 |
| **流水线触发规则** | Git 操作 / 页面操作 / API / 定时任务 / **Issue 事件** / **NPC 事件** | ② 触发 |
| **`npc:go` 内置任务** | 执行 NPC 任务的入口，支持 `model` / `supportImage` 等 options | ③ 执行 |
| **可自定义运行环境** | `.cnb.yml` + `Dockerfile` 构建 NPC 专属镜像，可预装 Skill / 语言 / 工具 | ⑤ 上下文准备 |
| **知识库插件 `knowledge:update`** | 仓库内容 + **Issue 同步**（`issueSyncEnabled`）→ 切片/分词/向量化 → 供页面问答与 Open API 检索（RAG） | ⑤ 记忆/检索 |
| **Open API / cnb CLI** | 覆盖代码仓库、Issue、PR、CI、制品库读写 | ⑧ 集成 |
| **`.cnb.yml` 复用机制** | include / imports / optionsFrom / settingsFrom（含密钥仓库引用） | ① policy 版本化 |
| **按角色配置流水线** | `.cnb.yml` 顶层 key 用**角色名**或 `$`，为不同 NPC 角色定制不同流水线 | ① 多角色差异化 |

**重要约束（会限制设计）：**
- NPC 事件**只在评论/描述提及触发**；重新打开、编辑描述或评论都**不会重新触发**。
- **一次最多 10 个 NPC 事件**；Issue/PR 评论数 > 100 时 comment 与 `@npc` 事件**都不再触发**。
- 引用块 / 代码块 / 折叠块 / 有序无序列表 / 表格 / 部分 HTML 中的 `@` **不触发**。
- 默认**无跨仓访问**，需要组织管理员显式开 `允许 NPC 跨仓操作`。
- `Reporter`/`Guest` 触发时最大角色为 `Reporter` 且**无法启用工作模式**。
- 引用了密钥仓库文件的 NPC **不可被分享**（不进 NPC 榜单）。

> 结论：**触发层与权限治理层，CNB 已经给了现成的，不需要自研**。
> 我们需要自研的是平台没给的那一层：**并发写中介 / 版本与推导对齐 / 提交时受理 / 事件溯源状态**。

---

## 6. 我们该做什么（建议路线）

### 6.1 不要做的事（避免半成品）

- ❌ **不要**做「一 agent 一个 git worktree，跑完再 merge」——STORM 已证明这是次优基础。
- ❌ **不要**让 agent 之间共享完整对话历史——MACGen 已证明会模糊角色边界 + context bloat。
- ❌ **不要**用 LLM 做结构正确性校验——已被证明会放过结构性错误。
- ❌ **不要**重写一个通用 durable workflow 引擎——trigger.dev / hatchet / ADK Workflow Runtime 已成熟。
- ❌ **不要**自己发明 agent 间协议——工具走 MCP，任务级协作若要上走 A2A。
- ❌ **不要**把「一切都多 agent 化」——难度感知路由（DATS）证明简单任务上多 agent 只是烧钱。

### 6.2 该做的事（按投入产出排序）

**P0 · 建一层状态中介（STORM 思路）**
在我们的 agent 与共享仓库之间插入中介层，保证一致视图 + **写时冲突检测**。这是所有其他机制的地基。

**P0 · 让每个 plan / 产物记住自己的推导输入（Planfence / derivation currency）**
结构化产物携带 `derived_from: {<输入标识>: <版本>}`。执行受保护动作前，沿链只重检受影响的依赖。
这一条单独就能消掉「版本不对齐」的大半。

**P0 · 区分 version conflict 与 decision conflict（ATR）**
每个待执行动作显式声明**正当性条件**（可执行谓词）。变更到来时只重检受影响条件，
输出四选一：保留 / 刷新非决定性元数据 / 要求重新规划 / 阻断。

**P1 · 事件溯源骨架（ESAA）**
agent **只输出结构化意图 JSON**；确定性 orchestrator 校验 → 追加 append-only log → 施加副作用 → 投影物化视图；
配 `AGENT_CONTRACT.yaml` 边界契约 + 哈希 replay 校验。
这一步同时解决可追溯、可重放、防「已完成任务被覆盖」。

**P1 · 提交时受理权威（Reject-and-Rerun）**
任务侧的「审核索引触发」升级为 admission authority：比对声明的依赖集与当前状态，
**幂等预留（transactional outbox）或拒绝受影响工作并重跑；不受影响的工作继续**。

**P1 · 结构化 artifact 传递取代共享对话**
每个角色只接收上游的**结构化产物**；记忆层加**写入门（去冗余）+ 检索门（按需供给）**。

**P2 · 依托 CNB 现成能力，别重复造**
- Agent 定义 → `.cnb/settings.yml` 的 `npc.roles[]`（+ `npc.imports` 复用）
- 触发 → NPC 事件 + Issue 事件 + 定时任务（注意 10 个上限 / 100 评论上限）
- Policy 版本化 → 仓库内 `WORKFLOW.md` / `AGENT_CONTRACT.yaml` + `.cnb.yml` 的 include/imports
- 检索 → 知识库插件 + Open API
- 触发→执行为 per-role pipeline

**P2 · 可观测性从第一天就要有（llmmas-otel）**
OpenTelemetry 对齐 trace 覆盖：workflow 阶段 / agent 步骤 / agent 间通信 / 工具调用 / LLM 调用，
并且**要能定点注入故障**做对照实验。业界经验报告的结论是：**框架普遍缺 agent 遥测**，做了就是差异化。

**P2 · 难度感知的协作强度路由（DATS）**
按任务难度决定「单 agent / 轻协作 / 层级协作」，并在 token 预算对齐下比较效果。

**P3 · 记忆治理（Governed Shared Memory）**
四种失败模式对应四个原语：scoped retrieval / temporal supersession / provenance tracking /
policy-governed propagation。特别注意两个已踩过的生产坑：**GET-by-id 绕过 sub-tenant 作用域**、
**同步去重闸门饿死异步矛盾检测**。

### 6.3 建议的落地顺序

1. 先写 **契约**（`AGENT_CONTRACT.yaml` + 产物 schema 里带 `derived_from`），不写代码。
2. 再写 **状态中介 + 写时冲突检测**（最小可用：单仓库，串行化写入 + 一致性视图）。
3. 接 **ATR 式正当性条件重检**（先做「阻断 + 重规划」两种结果）。
4. 上 **事件溯源日志 + 投影 + replay 校验**。
5. 加 **OpenTelemetry trace**，然后才开始批量扩 agent 数量。
6. 最后做 **难度感知路由** 和 **记忆治理**。

---

## 7. 关键参考清单（按优先级）

**必读（与痛点直接对口）**
1. STORM — arXiv:2605.20563 · 状态中介，写时冲突检测，替代 worktree 隔离
2. Planfence — arXiv:2609.03340 · derivation currency，fresh memory stale plan
3. ATR — arXiv:2609.08015 · version conflict vs decision conflict
4. ESAA — arXiv:2602.23193 · event sourcing 骨架（+ arXiv:2606.23752 续作）
5. Reject-and-Rerun — arXiv:2609.31490 · 提交时受理权威

**协作机制**
6. DATS — arXiv:2609.13890 · 难度感知拓扑选择
7. ReActNet — arXiv:2609.05774 · 时序工作流图，图编译/执行分离
8. MACGen — arXiv:2608.25457 · 只传结构化 artifact
9. Gated-Memory Routing — arXiv:2609.00237 · 记忆写入门/检索门
10. LW2S — arXiv:2609.30734 · 反事实信用分配决定跳过
11. ProgRouter — arXiv:2608.25992 · 在线进度引导路由
12. CodeCRDT — arXiv:2510.18893 · CRDT 观察驱动协调（注意 5–10% 语义冲突）

**治理与可观测**
13. Governed Shared Memory — arXiv:2606.24535 · 四种记忆失败模式
14. llmmas-otel — arXiv:2608.24271 · OTel trace + 故障注入
15. MAS in SE 经验报告 — arXiv:2608.11965 · 框架能力盘点（缺遥测）
16. MCP vs A2A — arXiv:2607.23884 · 协议选型

**现实基线 / 数据集**
17. AgenticFlict — arXiv:2604.03551 · 27.67% 冲突率数据集
18. Java Merge Conflict LLM 评测 — arXiv:2607.27674 · 覆盖率优势 + LLM judge 不可信
19. Spec-Driven Development for ASE — arXiv:2609.00252 · harness 与社会技术模型
20. SDAD — arXiv:2608.20341 · 规范驱动 agentic 开发

**开源参考实现**
- openai/symphony（SPEC.md 设计基线）
- google/adk-python（Workflow Runtime + Task API）、google/sam（Agent Mesh）
- microsoft/agent-framework
- FoundationAgents/MetaGPT（70.8k★）
- triggerdotdev/trigger.dev、hatchet-dev/hatchet（durable workflow）
- letta-ai/agent-file（`.af` agent 状态序列化格式）
- openai/openai-agents-python（29.8k★）

---

## 8. 一句话结论

**别从零设计。** 把 STORM（写时状态中介）+ Planfence（推导版本对齐）+ ATR（决策冲突重检）
+ ESAA（事件溯源）+ Reject-and-Rerun（提交时受理）这五篇拼成我们的核心层，
上面用 CNB 的 NPC / 触发 / 知识库当地基，用 symphony / ADK 的编排设计当参照，
第一天就上 OpenTelemetry trace。

这样落地的是「2026 下半年共识架构」，而不是又一个半成品。
