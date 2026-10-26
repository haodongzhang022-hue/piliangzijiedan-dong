# ADR · 多 Agent 协作核心层裁决（DD-1 ~ DD-6）

> 裁决人：架构·总师（dongjiagoushi）
> 日期：2026-10-08 · 对应 Issue #1 / 交付 PR #3
> 输入：上游调研 `2026-10-agent-collaboration-landscape.md` + 总师助理核验 `2026-10-agent-collab-baseline-review.md`
> 状态：**裁决完成 · 待人类批准 CP1 后放行开发**

---

## 0. 总师结论（先给结论）

1. **采信上游调研**。我独立复核：22/22 篇 arXiv 标题逐条命中，9/9 开源库星数一致（symphony 27.6k、adk-python 21.7k、MetaGPT 70.8k…）。**上游可直接当决策依据。**
2. **采信「补完 + 接线」而非「重建」**（DD-1=A）。我进入 `dongjiagoushi` 真实代码复核，存量资产**确实存在**，重建即重复造轮子，正好犯 Issue #1 要防的错。
3. **但差距 C 的表述要修正**（见 §2）。不是「完全没接线」，而是「**部分接线 + 异常被吞 + 版本写路径无人调用**」。落地方式因此不同：不是加一行 import，而是**把真实写路径改道到状态中介**。
4. **新增一处 HIGH 风险（差距 D）**：版本写路径 `latest_version()→add_version()` **无事务包裹**，存在 TOCTOU 竞态。接线前必须先修，否则接线会把竞态放大。

---

## 1. 独立复核记录（可追溯）

| 项 | 复核方式 | 结果 |
|---|---|---|
| 22 篇 arXiv | `export.arxiv.org/api/query?id_list=` 逐条取标题 | 22/22 命中，含 STORM/Planfence/ATR/ESAA/Reject-and-Rerun |
| 9 个开源库 | `api.github.com/repos/<r>` 取 stargazers | 9/9 星数一致 |
| 差距 A（冲突检测弱） | 读 `collab/engine.py:204` | ✅ 属实：复核时 `if latest > base_vno` 仅比版本号（M2 改道后已收敛为 `_baseline_mismatch()`（`!=`，三处同源），差距 A 的**识别面**由 M4 补齐） |
| 差距 B（零血缘） | 全仓 grep `derived_from\|lineage\|derivation` | ✅ 属实：0 命中 |
| 差距 C（未接主链） | grep 全仓 `update_entity_with_base\|merge_commit\|check_access` | ⚠️ 部分属实，见 §2 |
| 差距 D（写路径竞态） | 读 `collab/store.py:180/195` + `data/db.py` | 🔴 **新发现，属实** |

---

## 2. 差距 C 的精确化（影响 DD-4 落地方式）

总师助理原表述：「`orchestrator` 只 `from collab import peer`，没调用 `collab/engine`」。

**精确事实**：
- `orchestrator.py` 确实只 `from collab import peer`（无直接 engine 调用）；
- 但 `collab/peer.py:121` **有**调用 `engine.register_entity`——只是包在 `try/except: pass` 里，**失败静默**；
- 真正的问题是：`update_entity_with_base` / `merge_commit` / `check_access` 这三个**版本整合 + ACL 写路径**的核心函数，**在 engine 之外零调用者**（全仓 grep 确认）。

**结论**：状态中介的**读/注册**是接了的（虽脆弱），**写路径完全绕开**。所以 DD-4 不是「加一行 import」，而是：

> 把真实多 agent 写入路径，从「直接写 payload」改道到 `checkout → update_entity_with_base → merge_commit`，
> 并让 `conflicts()` 的产物进入受理闸门（dispatcher/reject）。

---

## 3. 决策表（DD-1 ~ DD-6）

| # | 决策点 | **裁决** | 依据 | 状态 |
|---|---|---|---|---|
| **DD-1** | 补完 vs 重建 | ✅ **补完**（A） | 存量已验证存在；重建=重复造轮子 | `done` |
| **DD-2** | 强制 `derived_from` | ✅ **强制**，先只覆盖 plan/提交两类产物（A，收窄范围） | 单点收益最高；全量铺开拖慢 | `done` |
| **DD-3** | decision conflict 范围 | ✅ 先做「**阻断 / 重规划**」两种结果（B），预留全量位 | 覆盖多数场景，成本可控 | `done` |
| **DD-4** | `collab/engine` 接主链 | ✅ **接**（A），**最高优先**；但先修差距 D 竞态 | 不接=引擎永远是摆设 | `done` |
| **DD-5** | 事件溯源层次 | ✅ **渐进 B→A**：先 append-only 语义 + replay 校验，再谈契约 | 现有 `record_event` 已 append-only，先补语义 | `done` |
| **DD-6** | 是否引入 DATS | ✅ **不引**，复用 `topology/fusion.py` 档位 | 已有 micro→huge 档位路由，等价能力 | `done` |

### 明确划界（防止两套并存）

- ❌ **不新建**任何平行核心层（不建 STORM 独立模块、不建 ESAA 独立模块）。
- ✅ 所有机制**落进既有 `local-agent/collab/`**：冲突检测升级改 `engine.py`，血缘进 `store.py` schema，事件溯源改 `data/repository.py`。
- ✅ 论文只作**概念参照**，一律先映射到现有实体（`loc://` / `gid` / `goal_meters`）再落地。
- ✅ `fusion` 保留为唯一规模档位来源，DATS 仅作理论对照写入文档。

---

## 4. 差距 D（新发现）· 必须先修

**现象**：`collab/engine.py:update_entity_with_base()` 先 `latest_version()` 读，再 `add_version()` 写，两步之间**无事务**（`data/db.py` 有 `transaction()` 但未被调用）。

**后果**：两个 agent 同时基于 v3 提交 → 双方都读到 latest=3 → 都写 vno=4 → **重复版本号，冲突检测失效**。这正是 Issue #1 说的「并发互踩」。

**规避**：接线（DD-4）前，先用 `db.transaction()` 包裹「读 latest + 写新版本」，或加唯一约束 `(entity_loc, branch, vno)` 兜底。

**状态**：`blocked` → 需人类确认修复方式（见 CP1）。

---

## 5. 实施计划与协作分工

| 模块 | 输入 | 输出 | 依赖 | 风险 | 状态 |
|---|---|---|---|---|---|
| M1 写路径事务化（差距 D） | `collab/store.py` | 原子化 `update_entity_with_base` | `db.transaction()` | LOW | `done`（CP1-a 放行） |
| M2 写路径接线（差距 C） | `orchestrator` 写路径 | 写入走 `checkout→update→merge` | M1 | HIGH | `done`（#8 · patch 交上游） |
| M3 血缘字段（差距 B） | `store` schema | plan/提交带 `derived_from` | M2 | MEDIUM | `done`（#9 · patch 交上游） |
| M4 decision conflict（差距 A） | `collab/engine.py` | 阻断/重规划两态 | M3 | MEDIUM | `done` |
| M5 事件溯源语义（DD-5） | `data/repository.py` | append-only + replay 校验 | — | LOW | `done`（#11 · 已合入 main） |
| M6 回归测试 | `tests/test_collab.sh` | 并发写入不产生重复 vno | M1-M4 | HIGH | `done`（#12 · 第 11 组收口） |

**分工**：总师定方向与边界（本 ADR）→ 总师助理落地改框架 → 总师把关每个 CP。
**接力规则**：每次改动须带测试凭据；失败必须记录原因，不吞异常（含修复 `peer.py` 的裸 `except: pass`）。

---

## 6. 暂停确认点（人批准才放行）

| CP | 内容 | 放行条件 | 状态 |
|---|---|---|---|
| **CP1** | 计划确认：DD-1~DD-6 裁决 + 差距 D 修复方式 | 人类批准 | ✅ **已批准（拆分为 CP1-a / CP1-b）** |
| **CP2** | 开发完成：M1-M6 落地 + 测试通过 | PR review 通过 | `pending` |
| **CP3** | 合并：接入主链 | 人类批准合并 | `pending` |

---

## 7. 风险清单

| 风险 | 等级 | 说明 | 规避 |
|---|---|---|---|
| 写路径竞态（差距 D） | **HIGH** | 并发产生重复 vno，冲突检测失效 | 接线前先事务化 |
| 接线后破坏现有 orchestrator | **HIGH** | 改道写路径影响面大 | 先加回归测试，灰度接入 |
| `derived_from` 改动面 | MEDIUM | 全量铺开拖慢 | 先只覆盖 plan/提交 |
| 论文语义与业务冲突 | MEDIUM | 通用场景 vs 架构协作域 | 先映射 `loc://`/`gid` 再落地 |
| 两套并存 | MEDIUM | 新建平行核心层 | 本 ADR §3 已明确划界 |

---

## 8. 二级信息快照（供人类俯瞰）

**📊 架构师 · 状态快照**
- ▶ 模块状态：M1-M6 **全部已落地**（M1-M4/M6 为 patch 形态，M5 独立旁链）；6/6
- ▶ 风险：HIGH×2（竞态、接线破坏）、MEDIUM×3
- ▶ 阻塞点：CP1 待人类批准；差距 D 修复方式待确认
- ▶ 决策摘要：DD-1~DD-6 **全部已定**（补完/强制血缘/两态冲突/接线/渐进溯源/不引 DATS）
- ▶ 索引：
  - 上游调研 → `docs/research/2026-10-agent-collaboration-landscape.md`
  - 核验映射 → `docs/research/2026-10-agent-collab-baseline-review.md`
  - 本裁决 → `docs/research/2026-10-08-ADR-collab-core-ruling.md`
  - 存量代码 → `dongjiagoushi:local-agent/collab/`

**goal_meters**：北极星 = 多 agent 并发不互踩、版本可对齐、写时拦冲突，真实任务跑通。
current **0.45** / goal_total 1.0 → distance **0.55**（本 ADR 只完成裁决，未推进代码，delta 0）

---

## 9. 一句话

**外面是真的，我们也不是空的——差距 C 要修正为「写路径绕开中介」，还多出一处 HIGH 竞态。**
方向定死：**补完 + 接线，不重建；接线前先修竞态。** 等 CP1 人类批准后开工。

---

## 10. CP1 放行记录（2026-10-11 补记）

人类拍板 **A**：**拆分 CP1，先放 sqlite 半**。原 CP1 一刀切「M1 必须连 pg 一起过」
会把 M1 永久冻死——实测证明 pg 缺陷（发现 I）与 M1 的 patch 无关，且体量约等于 M1 本身。

| 通道 | 内容 | 状态 | 载体 |
|---|---|---|---|
| **CP1-a** | sqlite 写路径事务化（D/E/F/G/H） | ✅ **放行** | M1（#7）· 见 `2026-10-11-CP1-split-and-M1-cp1a-verification.md` |
| **CP1-b** | pg 事务底座（发现 I） | 🔜 **独立立项** | #14 |

**CP1-a 放行凭据**（本机实跑）：7 段 patch apply 7/7 clean（+773/−103）· 双套件 RC=0 ·
12 支脚本 11 PASS · 变异三发 RED · M1 验收 5/5 达标。

> 口径：数字**唯一源 = `README-REPRO.md` 第 4 节矩阵**，本 ADR 与本批次报告
> 一律引用它，不另起口径；要改先改矩阵。
> 复核凭据见 `2026-10-13-CP1a-closeout-verification.md`（12 支 = 11 PASS +
> `pg_tx_path` fail-loud；该脚本 `rc=2` = 环境缺 `sqlalchemy` 早退、`rc=1` = 缺陷本体，
> 两层是同一件事，不是打架）。

**下一段**：按依赖顺序触发 M2（#8）→ M3（#9）→ M4（#10）→ M6（#12）；
CP1-b（#14）与 M5（#11）可并行。

---

## 11. M2 交付记录（2026-10-13 补记）

M2（写路径接线 · 差距 C / DD-4）已落地为 patch，**在 P1..P7 基线上 apply clean**。

| 项 | 结果 |
|---|---|
| 净增量 | **+537 / −18**（6 文件） |
| 改道入口 | `collab/engine.py: submit_entity_write()`（checkout→update→commit→merge） |
| 受理闸门 | `conflict_gate()` / `pending_conflicts()`；新增 `conflict_gates` 表 |
| 静默吞异常清零 | `collab/peer.py` 4 处裸 `except: pass` → `_degraded()` 留痕 |
| 回归 | `test_collab.sh`（8 组）/ `test_data_layer.sh`（11 组）**双 RC=0** |
| 变异测试 | **7 发全 RED**（判据/闸门/权限/静默吞异常各有锁） |

**顺带修掉 M1 遗留缺陷**：`update_entity_with_base` 判据 `latest > base_vno`
漏掉「基线**领先**主线」→ **静默覆盖**主线。已改 `!=`（三处判据同源：
`_current_baseline` / `_baseline_mismatch` / `merge_commit`），并钉成回归锁。

> 凭据全文 → `docs/research/2026-10-13-M2-write-path-routing.md`
> patch → `docs/research/2026-10-13-M2-write-path-routing.patch`
> 口径：数字**唯一源 = `README-REPRO.md` 第 4 节**。

---

## 12. M3 交付记录（2026-10-13 补记）

M3（血缘字段 · 差距 B / DD-2）已落地为 patch，在 **P1..P7 + M5 + M2 基线**上 `git apply` **clean**。

| 项 | 结果 |
|---|---|
| 净增量 | **+425 / −31**（8 文件） |
| 血缘工具 | `collab/engine.py`：`require_lineage` / `lineage_of` / `lineage_of_commit` / `trace_lineage` / `lineage_dependents` |
| 强制范围 | `plan` / `commit` 两类**在产物边界**强制；原语层缺省回落成推导边（**不写 null**） |
| 存储与迁移 | `versions` / `commits` 加 `derived_from`；M3 迁移补列 + 建索引（**排在补列之后**）；历史行留 `{}`（不伪造） |
| 主链接线 | `orchestrator._fractal_develop` plan 带**需求血缘**写入 |
| 回归 | `test_collab.sh`（9 组）/ `test_data_layer.sh`（12 组）**双 RC=0**；主链 `test_peer_collab.sh` RC=0 |
| 变异测试 | **9 发全 RED**（强制校验 / plan 边界 / 血缘落库 / 反查 / 回溯 / M3 迁移 / 提交校验 / 血缘品类 / 主链血缘） |

> 凭据全文 → `docs/research/2026-10-13-M3-derived-from-lineage.md`
> patch → `docs/research/2026-10-13-M3-derived-from-lineage.patch`
> 口径：数字**唯一源 = `README-REPRO.md` 第 4 节**。

---

## 13. M4 交付记录（2026-10-13 补记）

M4（decision conflict 两态 · 差距 A / DD-3）已落地为 patch，
在 **P1..P7 + M5 + M2 + M3 基线**上 `git apply` **clean**。

| 项 | 结果 |
|---|---|
| 净增量 | **+393 / −21**（6 文件） |
| 冲突结果全集 | `CONFLICT_OUTCOMES` 唯一规范表：`block`/`replan` 生效；`defer`/`escalate`/`vote` **预留**（`enabled=False`，DD-3 全量位） |
| 内容级识别 | `content_conflict()`：与在途提案**同键不同值**即分叉（版本号判据抓不到的面） |
| 血缘级识别 | `lineage_stale()`：**复用 M3 血缘**做消费面——受管输入当前头 ≠ 声明版本 → derivation currency 落后 |
| 两态分流 | `classify_conflict()`：**血缘级 > 内容级 > 版本号级**，落到两态之一，带 `reasons` 证据 |
| 两态牙齿 | `_apply_gate()`：`replan` 态**不可 accept 强合**（防 stale 产物落主线）；`block` 态正常合入 |
| 存储与迁移 | `conflict_gates` 加 `outcome`；M4 迁移补列 + 建索引；历史行留空（不伪造） |
| 回归 | `test_collab.sh`（10 组）/ `test_data_layer.sh`（含 M4 专属场景）**双 RC=0**；主链等 5 套件 RC=0 |
| 变异测试 | **7 发全 RED**（血缘级 / 内容级 / replan 强合 / 一态化 / 预留位 / outcome 落库 / M4 迁移） |

> 凭据全文 → `docs/research/2026-10-13-M4-decision-conflict.md`
> patch → `docs/research/2026-10-13-M4-decision-conflict.patch`
> 口径：数字**唯一源 = `README-REPRO.md` 第 4 节**。
> M4 只做**两态**（DD-3 收窄），全量结果位仅预留；不引 DATS，不新增平行核心层（§3 划界）。

---

## 14. M6 交付记录（2026-10-14 补记）

M6（回归测试 · 并发写入不产生重复 vno）已落地为 patch，
在 **P1..P7 + M5 + M2 + M3 + M4 + CP1-b 基线**上 `git apply` **clean**。

| 项 | 结果 |
|---|---|
| 净增量 | **+96 / −0**（单文件 `tests/test_collab.sh`，末尾追加第 11 组） |
| 核心信号灯 | 11.1：真并发 40 线程同 base → **零异常** + 恰 1 ok + 其余全 conflict |
| 唯一性 | 11.2：版本号全库唯一、主线恰为 `[1]`（唯一约束兜底在位） |
| 判据双面 | 11.3：base **领先**主线判 conflict（`>` 判据的漏网面，并发抓不住，必须串行钉） |
| 血缘 | 11.4：提交/冲突版本均带可反查血缘（经 `lineage_of`） |
| 两态 | 11.5：冲突落闸门带 `outcome`，block/replan 队列互不串 |
| 回归 | `test_collab.sh`（**11 组**·38 条；M6 前为 10 组·32 条）/ `test_data_layer.sh`（31 条）/ `test_peer_collab.sh`（8 条）**三 RC=0** |
| 变异测试 | **4 发 RED**（去写锁 / 判据 `>` / 拆两层血缘 / 闸门不落 outcome）；2 处**双保险**单独拆不红，已如实标注 |

> 凭据全文 → `docs/research/2026-10-14-M6-concurrent-vno-lock.md`
> patch → `docs/research/2026-10-14-M6-concurrent-vno-lock.patch`
> 口径：数字**唯一源 = `README-REPRO.md` 第 4 节**。
> M6 的风险是「假绿」——故每条断言先证明鉴别力，写不出牙齿的不算锁；
> 2 处双保险（M1 写锁×唯一约束、M3 engine×store 血缘）明确标注，不充数。
> 口径修订（2026-10-14 复核整改）：M6 前基数 **32 条**（曾误写 38，那是 M6 后的总数）；
> 变异 1 的记录只保留**方向**（基线恒 RAISED=0，变异后非 0），不复述单次采样的精确分配。

### 全链状态

M1 → M6 **全部落地**（M1-M4/M6 为 patch 形态，M5 独立旁链已合入 main）。
`goal_meters`：北极星 = 多 agent 并发不互踩、版本可对齐、写时拦冲突。
current **0.85** / goal_total 1.0 → distance **0.15**（剩余为扩位与上游落地）。
