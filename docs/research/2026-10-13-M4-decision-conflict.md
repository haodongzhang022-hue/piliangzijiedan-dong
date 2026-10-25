# M4 · decision conflict 两态（差距 A · DD-3）—— 实跑交付报告

> 对应 Issue：[#10](https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong/-/issues/10)（实现）
> 角色：CodeBuddy（驱动/交付方）
> 方法：**不采信自述，全部本机实跑**（上游 `dongjiagoushi@e087f5f` 真 clone → 逐段 apply **P1..P7 → M5 → M2 → M3** → 本 M4）
> 前置：`python3.11` + `sqlite3 ≥ 3.35`；patch 落在 **P1..P7 + M5 + M2 + M3** 基线之上
> 计数口径：脚本数/矩阵数字**唯一源 = `README-REPRO.md` 第 4 节**，本报告不另起口径

---

## 0. 结论先说

M4 交付 **+432 / −21**（6 文件，`git apply --numstat` 实测），在 **P1..P7 + M5 + M2 + M3** 基线上 `git apply` **clean**。

`test_collab.sh`（新增**第 10 组**，8 条断言）/`test_data_layer.sh`（第 8 组加 **M4 专属场景**）**双 RC=0**；
主链 `test_peer_collab.sh` 及 local-agent / dispatcher / ops_sim / engine / dispatch_engine **全 RC=0**；
**7 发变异全 RED**（有牙齿）。12 支复现脚本 **11 PASS + `pg_tx_path` fail-loud**（口径与第 4 节矩阵一致，未回退）。

差距 A 从「`if latest > base_vno` **仅比版本号**」变成：
**冲突不止识别出「是冲突」，还分类到「阻断 / 重规划」两态之一**——内容级（同键分叉）与
血缘级（derivation currency 落后）两个新判据接入，两态**有可观测分支**，且**预留全量位**（不引 DATS）。

> **DD-3 收窄口径**：先做 `block`（阻断）/ `replan`（重规划）两态；`defer`/`escalate`/`vote`
> 以 `enabled=False` **预留**在唯一规范表里，后续扩位只改表 + 分类器，不重构调用方。

---

## 1. 目标（DD-3）：冲突不止「比版本号」，且给出确定的两态处置

ADR §2 复核：`collab/engine.py:204` 的 `if latest > base_vno` **仅比版本号**，冲突检测过弱。

M3 合入后现状（本机复核，非自述）：该判据已在 M2 改道时收敛为 `_baseline_mismatch()`（`!=`，三处同源）。
所以 M4 不是「修一个 `>` 的 typo」，而是在**已修正的版本号判据之上**，再加两层识别 + 两态分流：

| 层 | 判据 | M4 之前 | M4 之后 |
|---|---|---|---|
| 版本号级 | `latest != base_vno` | ✅ 已有（M1/M2） | ✅ 保留 |
| **内容级** | 与在途提案**同键不同值** | ❌ 无 | ✅ `content_conflict()` |
| **血缘级** | `derived_from` 引用的受管输入**当前头 ≠ 声明版本** | ❌ 无 | ✅ `lineage_stale()`（复用 M3 血缘） |

---

## 2. 改了什么

### 2.1 `collab/engine.py` —— 冲突分类器 + 两态分流（+229/−16）

| 新增 | 作用 |
|---|---|
| `CONFLICT_OUTCOMES` | **唯一规范来源**：`block`/`replan` 生效；`defer`/`escalate`/`vote` **预留**（`enabled=False`） |
| `CONFLICT_ACTIVE_OUTCOMES` | 当下生效两态（分类器只会落到这里，预留位不可被产出） |
| `_conflict_diff(a, b)` | 内容级最小判据：**双方都出现、值不同**的键（单侧增删不算分叉，避免误报） |
| `content_conflict(loc, payload)` | 与**在途冲突提案**比内容 → 同键分叉 → 内容级冲突 |
| `lineage_stale(derived_from)` | 血缘级：受管输入当前头 ≠ 声明版本 → derivation currency 落后（**只认 `loc://` 受管输入**） |
| `classify_conflict(...)` | 分类器：**血缘级 > 内容级 > 版本号级**，落到两态之一，返回 `reasons` 证据 |
| `outcome_meta(outcome)` | 结果元信息（预留位缺省回落，防御性） |
| `conflicts_by_outcome(loc)` | **可观测分支**：按两态归类未决冲突（`unclassified` = 早于机制的旧闸门，不臆造）；桶为闭集，闭集外 outcome `fail-loud` |

**关键设计**：`classify_conflict` **只对调用方显式声明的血缘**做过期判定——
缺省回落出来的 `{loc@main: base_vno}` 是**自指边**，与 `base_vno` 天然同源，
拿它比当前主线会把**任何版本号竞态**误判成「血缘过期」。故不做回落，无显式血缘即落版本号级（block）。

`update_entity_with_base()` / `submit_entity_write()` 的冲突分支串上分类器；
`_open_gate()` 把 `outcome` 落到闸门；`_apply_gate()` 做**两态分流的牙齿**：
`replan` 态提案**不可被 accept 强合**（返回 `rejected-replan`，主线不动）——
它的输入已前进，硬合入就是把「基于旧输入推导」的产物落进主线（DD-2 要防的 stale plan）。

### 2.2 `collab/store.py` —— 闸门 outcome 列（+10/−5）

`add_gate()` 加 `outcome` 参数 + 列；历史/未分类记录留空串（**不臆造成 block/replan**）。

### 2.3 `data/schema.py` + `data/migrate.py` —— DDL 与迁移（+1/+22）

`conflict_gates` 建表带 `outcome`；新增迁移 **M4 `2026-10-13-04_conflict_outcome`**：
`ALTER TABLE conflict_gates ADD COLUMN outcome TEXT DEFAULT ''`（历史行留空，不伪造）；
索引 `idx_gates_outcome` 由 M4 迁移在补列之后建立。

> 迁移注册表 `MIGRATIONS` 由「唯一事实来源」列表派生——M4 只需追加一项，
> 快路径判据、执行顺序、汇报结果全部随之派生，不会出现「判据写 M1..M3、实际漏跑 M4」的静默跳过。

### 2.4 测试（+106/+35）

- `tests/test_collab.sh` **新增第 10 组**（8 条断言，见 §4）
- `tests/test_data_layer.sh` 第 8 组加 **M4 专属场景**：构造「早于两态」的库（削掉 `outcome` 列 + 抹迁移标记）→ `init_schema()` 补列 + 建索引，补后冲突可带 `outcome` 落闸门

---

## 3. 两态判定表（分类器优先级）

| 输入 | 判定 | outcome | 处置路由 |
|---|---|---|---|
| 显式血缘引用的受管输入已前进 | 血缘级 | **replan** 重规划 | `replan_from_latest`：按新输入重新推导后再提交（**不可强合**） |
| 与在途提案同键不同值 | 内容级 | **block** 阻断 | `conflict_gate`：受理方裁决（accept 合入 / 打回） |
| 仅 base ≠ latest（版本号竞态） | 版本号级 | **block** 阻断 | `conflict_gate`：受理方裁决 |

---

## 4. 回归锁（第 10 组 8 条断言）

1. **结果全集**：`block`/`replan` 生效；`defer`/`escalate`/`vote` 预留且**未启用**
2. **阻断态**：版本号竞态 → `outcome=block`，落 `block` 队列可观测
3. **重规划态**：血缘过期 → `outcome=replan`，落 `replan` 队列可观测（与 block 队列**不混**）
4. **内容级识别**：同键不同值 → `block`（带内容分叉证据）；**同值不误报**
5. **血缘级识别**：受管输入 currency 落后被识别；已对齐/外部输入**不计**
6. **两态牙齿**：`replan` 态**不可 accept 强合**，主线未动（防 stale 落主线）
7. **两态牙齿**：`block` 态经 base 校验后**正常合入**（`outcome=block`）
8. **契约牙齿**：分类器出口受 `assert` 约束（违规 `fail-loud`）；归类桶为**闭集**；
   `content_conflict` 签名为 `(loc, payload)`（无死参数）

`test_data_layer.sh` 另加 **M4 专属场景**：早于两态的库经 `init_schema()` 补列 + 建索引，
历史闸门 `outcome` 留空（不伪造），补后可正常产出带 `outcome` 的冲突。

---

## 5. 变异测试（8 发全 RED，有牙齿）

| # | 变异 | 期望 | 实测 |
|---|---|---|---|
| MUT-1 | 拆掉血缘级识别（`lineage_stale` 恒空） | replan 判定失效 → RED | ✅ RED |
| MUT-2 | 拆掉内容级识别（`content_conflict` 恒空） | 内容分叉看不见 → RED | ✅ RED |
| MUT-3 | 拆掉「replan 不可强合」（允许 accept） | stale 产物可强合 → RED | ✅ RED |
| MUT-4 | 冲突一态化（全 block，无 replan 分流） | 丢失两态 → RED | ✅ RED |
| MUT-5 | 预留位被误启用（`defer.enabled=True`） | 全集断言失效 → RED | ✅ RED |
| MUT-6 | 闸门 `outcome` 不落库 | 队列不可观测 → RED | ✅ RED |
| MUT-7 | M4 迁移未注册（从 `MIGRATIONS` 移除） | 旧库不补列 → RED | ✅ RED |
| MUT-8 | 移除分类器出口契约 `assert` | 预留位可被产出 → RED | ✅ RED |

**牙齿集合**：`test_collab.sh`（第 10 组）+ `test_data_layer.sh`（M4 专属场景），缺一不可。

---

## 6. 验证方式（复跑命令）

```bash
# 上游真 clone → 逐段 apply P1..P7 → M5 → M2 → M3 → M4
git clone https://cnb.cool/dongdongxiaozu/dongjiagoushi.git && cd dongjiagoushi
git checkout e087f5f
for p in 2026-10-08-gapD-fix 2026-10-08-gapD-fix-addendum 2026-10-08-gapD-fix-rework \
         2026-10-08-gapD-fix-hotpath 2026-10-08-gapD-fix-registry-ddl \
         2026-10-09-gapD-fix-ddl-selfheal 2026-10-09-gapD-fix-selfheal-lock \
         2026-10-11-M5-event-sourcing 2026-10-13-M2-write-path-routing \
         2026-10-13-M3-derived-from-lineage 2026-10-13-M4-decision-conflict; do
  git apply ../piliang/docs/research/$p.patch || echo "FAIL $p"
done

# 套件（在 local-agent/ 内）
bash tests/test_collab.sh        # 第 7 组 tx_depth / 第 8 组 M2 / 第 9 组 M3 / 第 10 组 M4
bash tests/test_data_layer.sh    # 第 8 组迁移（含 M3 血缘补列 + M4 两态补列）
bash tests/test_peer_collab.sh   # 主链分形开发 + 主链 plan 血缘

# 12 支复现脚本（从 piliang/ 根目录，脚本自带环境装配）
for s in hotpath_lock stress race toctou conflict_pollution conflicts_blind branch \
         tx_base update_entity legacy_conflict ddl_pending pg_tx_path; do
  python3 scripts/repro_gapD_$s.py >/dev/null 2>&1 && echo "PASS $s" || echo "FAIL $s"
done
```

**本机实跑结果**（python3.11.2 / sqlite 3.46）：

```
test_collab.sh（10 组）  RC=0     test_data_layer.sh（12 组 + M4 场景）  RC=0
test_peer_collab.sh      RC=0     test_local_agent / dispatcher / ops_sim / engine / dispatch_engine  RC=0
12 支复现脚本            11 PASS + pg_tx_path fail-loud（rc=2 缺 sqlalchemy 早退，预期 · 已知未修）
7 发变异                 全 RED（MUT-1..7）        baseline 复原 GREEN
```

---

## 7. 边界（诚实备注）

- **未动 `dongjiagoushi` 生产代码**：改动以 patch 形态承载；落地上游需按序 apply `P1..P7 → M5 → M2 → M3 → M4`。
- **M4 不新增平行核心层**（ADR §3 划界）：全部落进既有 `local-agent/collab/`，血缘复用 M3，档位不引 DATS。
- **pg 分支未修**：`pg_tx_path` 保持 fail-loud，不得按「pg 可用」预期上生产（属 M1 / ADR-0013 跟踪项）。
- **口径唯一源**仍是 `README-REPRO.md` 第 4 节矩阵；本报告不另起口径。
- **未覆盖「全量结果」**：`defer`/`escalate`/`vote` 仅**预留位**（DD-3 收窄），不在本单交付范围。
