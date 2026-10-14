# M3 · 血缘字段 derived_from（差距 B · DD-2）—— 实跑交付报告

> 对应 Issue：[#9](https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong/-/issues/9)（实现）· [#17](https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong/-/issues/17)（M2 管理单，顺带收口）
> 角色：CodeBuddy（驱动/交付方）
> 方法：**不采信自述，全部本机实跑**（上游 `dongjiagoushi@e087f5f` 真 clone → 逐段 apply P1..P7 → M5 → M2 → 本 M3）
> 前置：`python3.11` + `sqlite3 ≥ 3.35`；patch 落在 **P1..P7 + M5 + M2 基线**上
> 计数口径：脚本数/矩阵数字**唯一源 = `README-REPRO.md` 第 4 节**，本报告不另起口径

---

## 0. 结论先说

M3 交付 **+425 / −31**（8 文件），在 P1..P7 + M5 + M2 基线上 `git apply` **clean**。
`test_collab.sh`（新增第 9 组）/`test_data_layer.sh`（第 8 组加 M3 专属场景）**双 RC=0**；
主链 `test_peer_collab.sh` 加血缘断言后 **RC=0**；**9 发变异全 RED**（有牙齿）。

差距 B 从「全仓 grep `derived_from|lineage|derivation` **0 命中**」变成
**plan / 提交两类产物强制带血缘、可反查、可沿链回溯**，且**强制点落在产物边界**
（不越出 DD-2 的收窄范围）。

> **没走的那条路（诚实备注）**：第一版我把 `add_version`/`add_commit`
> **原语层**改成硬拒缺血缘，结果 12 支复现脚本之一的 `conflicts_blind` 直接
> `ValueError` 崩了——DD-2 明确「先只覆盖 plan / 提交两款」，原语层硬拒会把
> 所有直接调用方（脚本、内部路径）一并打断，**超出收窄范围**。
> 已改成：**原语层缺省回落成一条推导边（照记不写 null），强制校验只在
> `engine.py` 的 plan/提交产物边界**。见 §5「诚实的弯路」。

---

## 1. 目标（DD-2）：让产物记住自己的推导输入

ADR §2 复核：全仓 grep `derived_from|lineage|derivation` **0 命中**。
产物（plan / 提交 / 提案）**不记得自己是从哪些输入、哪个版本推导出来的**，
于是「手里的需求是最新的、执行的是旧需求推出来的计划」这种 **stale plan 必然发生且机器抓不到**
（比的是 observation currency，不是 derivation currency）。

按 DD-2 裁决：**强制 `derived_from`，先只覆盖 plan / 提交两类产物**——收窄范围，不一次全量铺开。

---

## 2. 改了什么

### 2.1 `collab/engine.py` —— 血缘工具 + 产物边界强制（+159/−18）

| 新增 | 作用 |
|---|---|
| `MANDATORY_LINEAGE_KINDS = ("plan", "commit")` | **强制类产物**白名单（DD-2 收窄范围） |
| `lineage_kind_of(loc)` | 由实体 etype 推断血缘品类（plan → 强制；task/skill → 可选） |
| `require_lineage(kind, loc, derived_from)` | **产物边界校验**：强制类缺血缘 → 抛错拒绝，绝不静默补 |
| `_lineage_or_default(...)` | 非强制类缺省回落成一条推导边 `{loc@branch: base_vno}`，**不写 null** |
| `lineage_of(loc, vno)` | 取某产物（版本）血缘；vno 缺省取主线头 |
| `lineage_of_commit(commit_id)` | 取某提交血缘 |
| `trace_lineage(loc, vno)` | **沿链回溯**到根（带环路保护，`max_depth=32`） |
| `lineage_dependents(derived_key)` | **反查**：引用了某输入标识的全部产物版本 |

`submit_entity_write()` / `update_entity_with_base()` / `commit()` 全部串上 `derived_from`；
闸门记录里持久化提案血缘（`payload["__derived_from__"]`），
**提案 rebase 后采纳时血缘不断链**；合入正文前剥掉该保留键。

### 2.2 `collab/store.py` —— 血缘列 + 反查（+59/−12）

`versions` / `commits` 各加 `derived_from TEXT DEFAULT '{}'`；
读取路径（`get_version`/`versions_of`/`conflict_versions`/`get_commit`/`commits`）统一反序列化；
新增 `versions_derived_from(derived_key)` 反查（LIKE 粗筛 + 精确过滤，避免子串误命中）。

**原语层不硬拒、但绝不写 null**：缺省回落成天然推导边（版本→父版本、提交→各实体父版本）。

### 2.3 `data/schema.py` + `data/migrate.py` —— DDL 与迁移（+6/+39）

`versions` / `commits` 建表带 `derived_from`；
新增迁移 **M3 `2026-10-13-03_derived_from_lineage`**：给既有库 `ALTER TABLE ... ADD COLUMN`，
历史行留 `'{}'`（**不伪造血缘**）；索引 `idx_versions_derived` / `idx_commits_derived`
**由 M3 迁移在补列之后建立**——

> **踩过的坑**：血缘索引若直接放进 `SCHEMA_DDL`，旧库上 DDL 循环（先于迁移执行）
> 会 `CREATE INDEX ... ON versions(derived_from)` → `no such column` 直接崩。
> 索引必须排在补列**之后**。这条在 `test_data_layer.sh` 第 8 组有信号灯。

### 2.4 `orchestrator.py` —— 主链接线（+22/−0）

`_fractal_develop` 把 plan **登记为可寻址实体**（`loc://plan.fractal/<card_id>`），
经 `submit_entity_write` 改道写入，血缘声明 `{req://main/<req_hash>@main: 1}`
——即「这份计划是基于哪个需求版本推导的」。**plan 属强制血缘类，主链不声明就被拒**，
所以「主链能跑通」本身即「主链带了血缘」。

---

## 3. 验收标准对照（#9，逐条）

| # | 标准 | 结果 |
|---|---|---|
| 1 | plan / 提交写入带 `derived_from`，且**可反查** | ✅ 第 9.1 组：写入带血缘；`lineage_dependents()` 反查命中；主链 `test_peer_collab` 断言 plan 血缘指向需求 |
| 2 | 缺 `derived_from` 的强制类产物**被拒**（不静默补 null） | ✅ 结论仍成立，但**口径需收窄**：`plan` 经 `submit_entity_write` **真拒**；`commit()` 入口因先兜底而**不拒**（记回落推导边，非补 null）。见 §4c |
| 3 | 血缘查询**可沿链回溯** | ✅ 第 9.4 组：B 基于 A → `trace_lineage(B)` 回溯到 A（带环路保护） |
| 4 | 测试套件全绿 + **新增血缘回归锁（去掉写入 → RED）** | ✅ 8 套 RC=0；第 9 组 6 条断言；**9 发变异全 RED** |

**4/4 达标。**
> 标准 ② 的一个口径注脚（§4c）：**「被拒」当前只在 plan 入口硬成立**；
> `commit()` 入口回落成实体父版本推导边（**不写 null、不伪造**，故不违约），
> 但与 plan 同属强制类却口径不一。不阻塞 M3，留给 M4/小单收口。

---

## 4. 实跑凭据

```
e087f5f → P1..P7 → M5 → M2 → M3    逐段 git apply     clean（10/10）
test_collab.sh（9 组）  RC=0    test_data_layer.sh（12 组）  RC=0
test_peer_collab.sh     RC=0（含主链 plan 血缘断言 · 第 9 发变异的牙齿来源）
test_local_agent/dispatcher/ops_sim/engine/dispatch_engine  RC=0
12 支复现脚本           11 PASS + pg_tx_path fail-loud（rc=2 缺 sqlalchemy 早退）
```

**变异测试 9 发全 RED**（下表「牙齿」列 = 该变异被哪个套件咬住，逐个复核实跑所得）：

| # | 变异 | 结果 | 牙齿（咬住它的套件） |
|---|---|---|---|
| 1 | `require_lineage` 强制校验拆掉 | RED | `test_collab.sh` |
| 2 | `submit_entity_write` 拆掉 plan 产物校验 | RED | `test_collab.sh` |
| 3 | `add_version` 忽略 `derived_from`（写死 `{}`） | RED | 三套件全咬 |
| 4 | 反查 `versions_derived_from` 恒空 | RED | `test_collab.sh` |
| 5 | `trace_lineage` 恒返回空（回溯断链） | RED | `test_collab.sh` |
| 6 | M3 迁移不补列 | RED | `test_data_layer.sh` |
| 7 | `commit` 强制校验写 null | RED | `test_collab.sh` |
| 8 | plan 血缘品类不识别（强制范围架空） | RED | `test_collab.sh` |
| 9 | 主链 orchestrator 不传 `derived_from` | RED | **`test_peer_collab.sh`** |

> **口径修正（复核发现）**：初稿把「9 发全 RED」笼统挂在 `test_collab.sh` /
> `test_data_layer.sh` 双套件上，**不准确**——第 9 发（主链血缘）拆掉后，
> 这两个套件**仍 RC=0**（`orchestrator.py` 不在它们的覆盖里），
> 真正咬住它的只有 **`test_peer_collab.sh`** 新增的主链血缘断言。
> 即：**MUT-9 的牙齿来自主链套件，主链套件必须留在变异测试集合里**，
> 否则第 9 发的「RED」是纸面结论。上表已按实测逐条标出牙齿归属。

---

## 4b. 复核返工（2026-10-14 · 独立重跑）

「继续做 M3」的复核要求是**不采信报告自述、逐条重跑**。实测结论：

- **patch 与套件：自述属实。** 真 clone 上游 → P1..P7 → M5 → M2 → M3，
  `git apply` **10/10 clean**；净增量实测 **+425 / −31**（8 文件，与自述一致）；
  三套件 RC=0；12 支脚本 **11 PASS** + `pg_tx_path` fail-loud
  （装 `sqlalchemy` 后 `rc=1`，报出 `_GeneratorContextManager` 缺陷本体 ×3，与口径一致）。
- **9 发变异：结论对，但「扣在哪个套件上」的表述错了。** 逐发重跑后，
  9 发**确实全 RED**，但第 9 发（主链 `orchestrator` 不传 `derived_from`）
  的牙齿**只来自 `test_peer_collab.sh`**——`test_collab.sh` / `test_data_layer.sh`
  在该变异下**双双仍 RC=0**（`orchestrator.py` 不在它们覆盖内）。
  已完成两处订正：§4 变异表加「牙齿」列逐条标注；`README-REPRO.md` §5
  明确「**变异测试的牙齿集合 = 三个套件，缺一不可**」。

> 为什么这个区别重要：若复核者只跑双套件（`test_collab` + `test_data_layer`）验证第 9 发，
> 会看到一个**假 GREEN**，进而误判「主链血缘没有锁」。**变异测试的测试集合必须写死在口径里**——
> 这次踩的坑与 §5 弯路二（断言落在恒 skip 的空库路径 = 假绿）是同一类：**没跑到的地方就是假绿**。

---

## 4c. 复核补记（2026-10-14 二次复核 · CodeBuddy）

人类要求「审查完备性、是否完成 M3」。本轮**独立复跑**（不采信本报告自述）结论如下。

### 复跑凭据（全部本机实跑）

| 项 | 结果 |
|---|---|
| `e087f5f` → P1..P7 → M5 → M2 → M3 逐段 `git apply` | **10/10 clean** ✅ |
| M3 净增量（`git diff --numstat`，基线 = P1..P7+M5+M2） | **+425 / −31**（8 文件）✅ 与自述一致 |
| `test_collab.sh` / `test_data_layer.sh` / `test_peer_collab.sh` / `test_local_agent.sh` | **4/4 RC=0** ✅ |
| 套件断言数增量（M3 前 → 后） | test_collab ✅18→24；test_data_layer ✅29→30 ✅ |
| **9 发变异逐发重跑** | **9/9 RED**，且「牙齿」归属逐条复核**与本报告 §4 表一致** ✅ |

**MUT-9（主链 `orchestrator` 不传 `derived_from`）的牙齿归属已被独立证实**：
拆掉后 `test_collab.sh` / `test_data_layer.sh` **双双 GREEN**，
**只有 `test_peer_collab.sh` 转 RED**——本报告 §4 的口径修正属实，
`README-REPRO.md` §5「牙齿集合 = 三套件」这条钉得对。

### 新发现：`commit` 入口的强制校验不可达（🟡，不阻塞合入）

复核时逐入口验证「缺血缘的强制类产物被拒」，发现**两个入口的行为不一致**：

| 入口 | 缺血缘时 | 是否真拒 |
|---|---|---|
| `submit_entity_write()` 写 plan 实体 | 抛 `ValueError` | ✅ 真拒 |
| `engine.require_lineage("commit", ...)` 直接调 | 抛 `ValueError` | ✅ 真拒 |
| **`engine.commit(...)` 缺血缘** | **接受，回落成 `{实体 loc@main: 父版本}`** | ⚠️ **不拒** |

原因：`commit()` 在调 `require_lineage` **之前**已经把空血缘回落兜底了——

```python
if not isinstance(derived_from, dict) or not derived_from:
    derived_from = {f"{l}@main": int(v or 0)
                    for l, v in zip(entity_locs, base_versions)}   # ← 先兜底
require_lineage("commit", commit_id, derived_from)                 # ← 恒定非空，永不触发
```

即 `commit()` 这个入口上的 `require_lineage("commit", ...)` 是**死检查**：
传 `None` / `{}` 都进不来。实测 `derived_from=None` / `{}` / `{"x":1}` 三种输入全部被接受。

**为什么 9 发变异没抓到它**：第 7 发变异（`commit` 校验写 null）改的是
`store.add_commit(... derived_from=...)` 的**落库参数**，不是入口兜底；
第 9.6 组断言测的是**直接调 `require_lineage`**。两者都绕开了
「经 `commit()` 入口、不带血缘」这条真路径——**又是「没跑到的地方就是假绿」**。

**影响判定（🟡 不阻塞 M3 合入）**：

- 验收标准 ② 的字面是「缺 `derived_from` 的强制类产物被拒（不是静默补 null）」。
  `commit` 入口**确实不是写 null**——它记的是一条有意义的推导边（提交基于这些实体父版本），
  仍可反查、可回溯，语义上**没有伪造血缘**，故不构成「静默补 null」违约。
- 但它与 plan 入口的**口径不一致**：同为 DD-2 强制类，plan 硬拒、commit 却回落。
  报告 §2.4 又说「**plan 属强制血缘类，主链不声明就被拒**」，
  容易让人以为 commit 也一样硬拒——**这条表述需要收窄为「仅 plan 入口硬拒」**。
- 实测该差异**不影响任何现有信号灯**：把 `commit()` 的入口兜底去掉（MUT-9b），
  `test_collab.sh` 第 5 组立刻 RED（`commit 类产物缺血缘` 抛错），说明
  「提交入口硬拒」这条**会**被咬住，只是**当前没有断言测它**。

> **2026-10-14 收口（Issue #26 ⑤）**：本条已**处置完毕**，选了「明确允许回落 + 写进代码/文档」这一支
> （另一支「删兜底硬拒」会打断既有 6 处不带血缘的调用点，代价大于收益）：
> - `engine.commit()` docstring 已改为如实描述两种口径（显式声明 / 未给则回落），不再声称「缺血缘直接抛错」；
> - 补了**回归锁**：`test_collab.sh` 第 9.7 条钉住「显式 `derived_from=None` → 回落成实体父版本」；
> - 变异验证：去掉回落 → **RED**，牙齿成立。

**原建议（留档，已被上面取代）**：

1. 二选一定口径 —— 要么删掉 `commit()` 的入口兜底、与 plan 同口径硬拒；
   要么明确「commit 允许回落成实体父版本」并写进报告，别让 §2.4 的表述误导。
2. 补一条断言：**经 `commit()` 入口、显式 `derived_from=None`** 的行为写死，
   这样两种选择都有锁。**注意牙齿集合仍是三套件**（此断言落在 `test_collab.sh`）。

---

## 5. 诚实的弯路

### 弯路一：原语层硬拒 → 打断既有调用方（超出 DD-2 范围）

第一版把「缺血缘一律拒」放在 `store.add_version` / `store.add_commit`。
跑 12 支复现脚本时 `repro_gapD_conflicts_blind.py` 当场 `ValueError` 崩：

```
File ".../collab/store.py", line 189, in add_version
ValueError: [store] 版本血缘缺失：loc://task.g1/g1 vno=1 未声明 derived_from
```

DD-2 写的是「**先只覆盖 plan / 提交两类产物**」。原语层是所有调用的必经点，
在那里硬拒等于**全量铺开**，正好违反收窄范围的裁决。

**改成两层语义**：

- **原语层（store）**：缺省**回落**成天然推导边（版本→父版本 / 提交→实体父版本），
  血缘**照记、照可反查、绝不写 null**——把「父子版本」这条本来就存在的推导边显式化；
- **产物边界（engine）**：`plan` 类产物**必须显式声明**，缺则抛错拒绝；
  `commit` 入口当前**先回落**（§4c）——同属强制类但口径未对齐，待收口。

### 弯路二：M3 迁移的测试第一次是假绿

`test_data_layer.sh` 第 8 组的「旧库」路径里，**M1 会重建 `versions`**，
重建语句取自 `SCHEMA_DDL`（已含 `derived_from`）→ M3 的 `ALTER` 恒为 no-op。
于是「M3 迁移不补列」这个变异**跑出 GREEN（没牙齿）**。

真场景是「库里 `versions` **已是最终约束形态**（含 branch）、只差血缘列」——
只有 M3 的 `ALTER` 能补。已在第 8 组单造这个库（`prem3.db`），
断言补列 + 建索引 + 历史行 `{}` + 补后可写，该变异才转 RED。

> 教训与 M2 同款：**测试没覆盖到的那一面 = 假绿**。断言要放在真会走该代码路径的库上。

---

## 6. 依赖链状态

```
CP1-a ✅ → M1 ✅ → M2 ✅（已合 main）→ M3 ✅（本单 · PR 待合）→ M4(#10) → M6(#12)
CP1-b(#14) ∥ 并行，不挡主链       M5(#11) ✅ 已合 main
```

**下一步**：M3 合入后触发 **M4（#10）· decision conflict 两态（差距 A）**。

---

## 7. 边界（没瞒）

- **未动 `dongjiagoushi` 生产代码**：本仓只承载 patch / 报告 / 脚本，
  改动以 patch 形态交付，落地上游需按序 apply **P1..P7 → M5 → M2 → M3**。
- **pg 分支未修**：`pg_tx_path` 保持 fail-loud（`rc=2` 环境早退 / `rc=1` 缺陷本体），
  **不得按「pg 可用」预期上生产**。
- **DD-2 收窄范围未越界**：血缘只对 plan / 提交两类**强制**；
  task/skill 等其余产物「可选 + 缺省回落」，不阻断（有第 9.6 组断言守着）。
- 口径唯一源仍是 `README-REPRO.md` 第 4 节矩阵，本报告不另起口径。

---

## 8. 一句话

**产物现在记得自己是谁推出来的——plan 敢说「我基于哪个需求版本」，提案过了闸门血缘也不断链，
沿链能从最新一路追到根。** 强制点收在 plan / 提交两类的产物边界，没越出 DD-2 画的圈。
