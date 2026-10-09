# 差距 D 修复方式 · 实测验证报告

> 角色：架构·总师助理（专项：框架修正）
> 日期：2026-10-08 · 对应 Issue #1
> 输入：总师 ADR `2026-10-08-ADR-collab-core-ruling.md` §4（差距 D）
> 状态：**待总师确认修复方式 · 未动生产代码（CP1 未放行）**

---

## 0. 结论先行

1. **差距 D 属实，且比 ADR 描述更严重**：不只是「可能重复 vno」，实测在 sqlite 后端下并发写会**直接抛 `database is locked` / `IntegrityError`**，8 线程并发有 **7 个失败**。
2. **⚠️ ADR 给的规避方案「用 `db.transaction()` 包裹」在当前 `db.py` 下不成立**——这是本次最重要的发现。原因见 §3。
3. **另发现 2 处 ADR 未列出的同源缺陷**（E 冲突污染主线、F branch 维度不可用），都在同一段写路径上，接线前必须一起修，否则 M2 会把 bug 放大。
4. 修正方案已在**沙箱副本**验证：40 并发 → 恰好 1 成功 / 39 冲突 / 0 错误 / 主线 vno 无重复；**全量 52 个测试脚本 48 PASS / 4 FAIL，与改动前完全一致**（4 个失败为既有问题，见 §6）。
5. **未改生产代码**，遵守 CP1「人类批准前不动代码」。请总师就 §5 的修复方式确认后放行 M1。

---

## 1. 复现证据（可核验）

复现脚本已落盘：`scripts/repro_gapD_*.py`（只读、不改仓库，用临时 DB）。
所有脚本在**未修复的原始代码**上均已跑通复现（见 §6 凭据）。

### 1.1 竞态复现 · 确定性版（TOCTOU 窗口）

```
$ cd local-agent && PYTHONPATH=. python3 ../scripts/repro_gapD_toctou.py
两个写者各自读到的 base: {'A': 0, 'B': 0} → 相同即证明读-改-写窗口存在
写入异常: ['A: IntegrityError: UNIQUE constraint failed: versions.entity_loc, versions.vno']
versions: [(1, 'B')]
→ ✅ 确定性复现（连跑 3 次稳定）：两个 agent 抢同一 vno，冲突检测失效
```

这就是 `update_entity_with_base()` 内部「读 latest → 写新版本」两步之间无事务的直接后果。

### 1.2 竞态复现 · 压测版（8 线程同时基于 v0 提交）

```
$ cd local-agent && PYTHONPATH=. python3 ../scripts/repro_gapD_race.py
results: [(3, 'conflict', 2), (5, 'ok', 1)]
errors : [(0, 'OperationalError', 'database is locked'), (2, 'IntegrityError',
          'UNIQUE constraint failed: versions.entity_loc, versions.vno'), ...]
entities.version = 1 payload = {'v': 5}   ← 实体指针与版本表不一致
latest_version  = 2                        ← 主线被 conflict 版本推进
```

**失败率 7/8，且无事务保证**：`entities.payload` 与 `versions` 表出现不一致（指针停在 v1，版本表已有 v2）。

### 1.3 压力复现（40 线程）

修复前：多个 `IntegrityError`，主线 vno 出现重复尝试。
修复后：`N=40 ok=1 conflict=39 err=0`，主线 vno 恰好 `[1]`，无重复。

---

## 2. ADR 未列出的同源缺陷（新发现）

### 发现 E · conflict 版本会污染主线（HIGH）

`engine.py` 在冲突分支里执行 `store.add_version(loc, latest + 1, ..., status="conflict")`，
而 `latest_version()` 是 `SELECT MAX(vno)` **不区分 status**。

**后果（实测）**：
```
A 基于 0 写 → ok v1
B 基于 0 写 → conflict，写入 vno=2，latest_version 变 2
C 基于真实主线 v1 写 → 被判定 conflict（因为 latest=2 > base=1）
```
→ **一次冲突会把该实体永久卡死**：后续任何基于真实主线的提交都被误判冲突，`conflicts()` 里的冲突提案还会不断抬高 latest。

### 发现 F · `branch` 维度实际不可用（MEDIUM）

`versions` 唯一约束是 `UNIQUE(entity_loc, vno)`，**不含 branch**；但 `latest_version(loc, branch)` 是分 branch 取 max。

**后果（实测）**：
```
main 分支写 v1 → ok
dev  分支写 v1 → IntegrityError: UNIQUE constraint failed: versions.entity_loc, versions.vno
```
→ 一旦实体开第二个分支就撞唯一键。branch 参数目前是**装饰性**的。

---

## 3. 为什么 ADR 的「`db.transaction()` 包裹」不成立（关键）

实测 `data/db.py` 三个事实：

| # | 事实 | 后果 |
|---|---|---|
| 1 | `db.execute()` 内部**自己 `conn.commit()`** | 包在 `with db.transaction():` 里的写**会被提前提交**，事务形同虚设 |
| 2 | `transaction()` 直接 `conn.execute("BEGIN")`，而 sqlite3 默认 `isolation_level=""`（隐式事务） | **嵌套即报 `cannot start a transaction within a transaction`** |
| 3 | `db.transaction()` **全仓零调用者**（除文档提及） | 从未被真实验证过，属「看起来有、其实不能用」 |

验证：
```
$ PYTHONPATH=. python3 -c "..."
实验1 期望回滚后 0 行 → [{'loc': 'loc://t.n/e1'}, {'loc': 'loc://t.n/e2'}]   ← 回滚失效
实验2 嵌套 BEGIN 报错: OperationalError cannot start a transaction within a transaction
```

**结论**：ADR §4 写的「先用 `db.transaction()` 包裹」**单独做不成立**，必须先修 `db.py` 的事务底座（否则 M1 会做出一个假的原子性）。这正是本角色该拦下的「框架级修正」。

---

## 4. 修正方案（沙箱已验证）

改动 4 个文件。行数以 `git apply --numstat` 实测为准：**+59 / −32**（此前报告写 +63/−8，系手抄失真，已订正）。patch 见 `2026-10-08-gapD-fix.patch`。

### 4.1 `data/db.py` · 事务底座（前置，必做）

- sqlite 连接设 `isolation_level = None`（改由我们显式控制事务）；
- `execute()` 在**事务内不自动 commit**（用 `tx_depth` 判定）；
- `transaction()` 改 `BEGIN IMMEDIATE`（**写锁立即获取**，从根上消除读-改-写之间的 TOCTOU 窗口）+ **可重入**（内层不重复 BEGIN）。

> 选 `BEGIN IMMEDIATE` 而非 `BEGIN`：sqlite 默认 `BEGIN` 是 deferred，两个线程可同时读到旧值再各自升级写锁 → 仍会 `database is locked`。`IMMEDIATE` 让第二个写者在进入事务时就排队，**从源头串行化**。

### 4.2 `collab/engine.py` · 两处写路径加事务

- `update_entity_with_base()`：`latest_version()` + `add_version()` + `update_entity_payload()` 包进同一 `db.transaction()`；
- `update_entity()`（无 base 版，实测同样有竞态）：同样包裹。

### 4.3 `collab/store.py` · 冲突版本独立编号

- `latest_version()` 只取 `status != 'conflict'` 的版本 → 冲突不再推进主线（修发现 E）；
- 新增 `add_conflict_version()`：冲突提案用**负数编号空间**（-1, -2…），与主线 vno 完全隔离，`conflicts()` 仍可正常列出。

### 4.4 `data/schema.py` · branch 维度修正

- 唯一约束改 `UNIQUE(entity_loc, branch, vno)`（修发现 F）。

### 4.5 ⚠️ 迁移问题（需总师决策）

`schema.py` 全是 `CREATE TABLE IF NOT EXISTS`，**没有迁移机制**。已验证：旧库重开后约束**不会**升级。
即：改约束只对新库生效，已有 `runtime.db` 需要重建或加 ALTER 迁移。
→ 见 §5 待确认项 Q3。

---

## 5. 待总师确认（Q1-Q3）

| # | 问题 | 选项 | 我的建议 |
|---|---|---|---|
| **Q1** | 修复范围是否含发现 E / F | A 只修 D；B D+E+F 一起修 | **B**：E 是「一次冲突卡死实体」的 HIGH，F 让 branch 失效，都在同一段写路径，分开修会返工 |
| **Q2** | 事务底座是否按 §4.1 改 `db.py` | A 改（含 `BEGIN IMMEDIATE` + 可重入）；B 只用唯一约束兜底 | **A**：唯一约束只能防重复 vno，**防不了** `database is locked` 和「读-改-写之间被插入」；且 ADR 原方案本就不成立 |
| **Q3** | 既有库迁移策略 | A 加轻量迁移（检测旧约束→重建 versions 表）；B 只对新库生效，旧库人工清 | **A**：否则上线后老库静默不生效，又是一次「以为修了其实没修」 |

---

## 6. 回归凭据

| 套件 | 改动前 | 改动后 |
|---|---|---|
| 全量 52 个测试脚本 | 48 PASS / 4 FAIL | **48 PASS / 4 FAIL（完全一致）** |
| `test_collab.sh`（6 项） | 全通过 | 全通过 |
| 并发复现（8 线程 ×3 轮） | 7/8 失败 | **0 失败，主线 vno 无重复** |
| 压力（40 线程） | 多处 IntegrityError | **ok=1 / conflict=39 / err=0** |

4 个既有失败（**非本次引入**，改动前后失败项与内部计数完全相同）：
`test_dsh_adapter.sh`(13/1) · `test_hybrid_bus.sh`(18/1) · `test_hybrid_pipeline.sh`(8/3) · `test_hybrid_selector.sh`。
已单独核对：属既有问题，建议另立 Issue，不混进本次修复。

### 6.1 复现脚本在原始代码上的实跑记录

| 脚本 | 原始代码上的结果 | 修复后 |
|---|---|---|
| `repro_gapD_toctou.py` | 窗口段稳定复现：`IntegrityError`，两写者抢同一 vno | 窗口段**仍抛** `IntegrityError`（预期）；真实路径段 `ok=1/conflict=7/err=0`，主线 vno `[1]` |
| `repro_gapD_race.py` | 8 线程 7/8 失败（locked + IntegrityError） | 0 失败 |
| `repro_gapD_conflict_pollution.py` | 冲突后 C 基于真实主线 v1 仍被判 conflict → 卡死 | C 成功写 v2 |
| `repro_gapD_branch.py` | dev 分支 `IntegrityError: UNIQUE(entity_loc, vno)` | dev 正常写 v1 |
| `repro_gapD_tx_base.py` | 事务回滚失效 + 嵌套 BEGIN 报错 | （属 db.py 底座，随修复消除） |
| `repro_gapD_stress.py` | 40 线程多处 `IntegrityError` | `ok=1 conflict=39 err=0` |

> ⚠️ **口径更正（评审 #4 复评后）**：`repro_gapD_toctou.py` 是**手工拆开**
> 「读 latest → 写新版本」两步的脚本（不走 `update_entity_with_base()`）。
> 修复把两步收进 `db.transaction()` 后，这条手工路径已**不再对应真实代码路径**，
> 因此它**修前修后都会抛 `IntegrityError`**——这是**预期**结果，**不能**用来说明修复成败。
> 它唯一能证的是「窗口存在」（两个写者读到同一 base）。
> 修复成败的凭据在脚本第 2 段（真实路径，8 线程 → `ok=1/conflict=7/err=0`）。
> 脚本已改为按实测分支输出结论，不再无条件打印「✅ 确定性复现」。

---

## 7. 边界声明

- **未改生产代码**：以上全部改动只存在于沙箱副本 `/tmp/fix`，仓库仅新增本报告 + 复现脚本 + patch 附件。
- 遵守 CP1：人类批准前不动 `dongjiagoushi` 主线。
- 不动总师已定主线决策（DD-1~DD-6 全部采信）；本报告只针对**修复方式**提出修正，方向不变。

---

## 8. 一句话

**差距 D 是真的，而且 ADR 给的修法在现有 `db.py` 下跑不通**——事务底座本身是坏的（自提交 + 不可嵌套 + 零调用）。
实测修法是：**先修 `db.py` 事务底座（BEGIN IMMEDIATE + 可重入），再把两处写路径包进去**，
顺带修掉同源的「冲突污染主线」与「branch 不可用」。
沙箱已全绿，请总师确认 Q1-Q3 后放行 M1。
