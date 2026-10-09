# 差距 D 修复 · 第 4 轮收尾 — DDL 快路径判据合流 + 自愈回归锁

> 角色：CodeBuddy（本仓 NPC，代 架构·开发 收尾）
> 日期：2026-10-09 · 承接评审第 3 次打回（触上限）
> 基线：`dongjiagoushi@e087f5f` + P1..P5
> 本轮新增：**P6 `docs/research/2026-10-09-gapD-fix-ddl-selfheal.patch`（+4 / −2）**

---

## 0. 结论先行

评审第 3 次打回给的修法是**一行**，我先独立复现，再落到生产代码：

| 项 | 评审判定 | 我复现 | 处置 |
|---|---|---|---|
| 🔴 DDL 快路径只信标记、不查对象 → 不自愈且可崩 | 🔴 必修 | ✅ 复现（`ddl_pending()` 报得出却没人修；索引缺失不自愈） | **判据合流，本轮修** |
| 🟡1 第 9 组 `assert M3 not in ddl_pending()` 恒真 | 🟡 | ✅ 确认 `M3` 是迁移版本名，与 DDL 对象名不同域 | **删除（假信心）** |
| 🟡2 `_DDL_OBJ_RE` 只匹配 `IF NOT EXISTS` | 🟡 | 当前 86/86 命中 | **接受现状，风险已知（见 §3）** |
| 🟡3 `README-REPRO` 写「7 篇报告」实际 8 篇 | 🟡 | ✅ | **订正为 8 篇 / 6 段 patch** |
| 🟡4 `init_schema()` 返回值新增 `schema_meta` | 🟡 | 无下游按表集校验 | **仅提示，本轮不动** |

回归：`test_data_layer.sh` RC=0（第 8/9/10 组全绿）；`test_collab.sh` RC=0；
12 个复现脚本 **11 PASS + `pg_tx_path` fail-loud（rc=2，未装 sqlalchemy）**。

---

## 1. 🔴 必修 · DDL 快路径判据合流（对象级自愈）

### 1.1 复现（我实跑，P1..P5 版本代码）

```
健康库 → ddl_pending()              → []
健康库 → DROP INDEX idx_versions_branch
       → ddl_pending()              → ['idx_versions_branch']   ← 信号灯看得见
       → init_schema()              → RESULT OK
       → 索引回来了吗?              → None                      ← 快路径跳过，没人修
```

台账里 `ddl_version` 指纹没变 → 快路径直接返回，`CREATE INDEX IF NOT EXISTS`
一条都不发。**信号灯会亮，但没人修**——`ddl_pending()` 只被测试引用，
生产代码里零引用（`grep` 只命中定义处）。

### 1.2 修法：判据合流（一行）

`data/schema.py` `init_schema()`：

```python
fp = ddl_version()
# 指纹只说「跑过 DDL 循环」，ddl_pending() 才说明「对象真在」
if _materialized_ddl_version() != fp or ddl_pending():
    for ddl in SCHEMA_DDL:
        db.execute(ddl)
    _record_ddl_version(fp)
```

指纹一致但对象缺失 → 仍走慢路径，DDL 幂等，重建缺失对象。
`ddl_pending()` 由此真正接进生产路径，不再是死码。

### 1.3 修复后实测

```
健康库 + DROP INDEX idx_versions_branch → init_schema() → 索引已重建 ✅
健康库 + DROP TABLE versions            → init_schema() → RESULT OK ✅
健康库常态（无缺失）                     → 仍走快路径，长写事务下 1.0ms（<500ms）✅
```

### 1.4 变异测试（拆掉修法看信号灯是否转红）

```
MUT1: if _materialized_ddl_version() != fp:      （去掉 ddl_pending() 合流）
  → 索引自愈: False → RED（不自愈被抓住）

MUT2（沿用第 8 组回归锁）: DROP TABLE versions_old_mig → pass
  → AssertionError: 迁移残表未清理: [... 'versions_old_mig'] → RED
无变异 → 两组全绿
```

---

## 2. 🟡 顺手收

- `tests/test_data_layer.sh` 第 9 组删掉 `assert M3 not in schema.ddl_pending()`：
  `M3` 是**迁移版本名**，`ddl_pending()` 返回的是 **DDL 对象名**，两者不同域，
  该断言恒真。真正的覆盖由同组 `made` / `marked` 断言 + 本轮自愈断言承担。
- `README-REPRO.md`：交付物计数 `7 篇报告 + 5 段 patch` → **`8 篇报告 + 6 段 patch`**。

---

## 3. 🟡 未改（已知边界，显式声明）

- `_DDL_OBJ_RE` 只匹配带 `IF NOT EXISTS` 的 DDL。当前 `SCHEMA_DDL` **86/86 命中**，
  但若将来加一条不带该子句的 DDL，对象探测会静默漏掉。
  处置：接受现状并把边界写进这里——`SCHEMA_DDL` 的 `CREATE` 必须带
  `IF NOT EXISTS`（同时满足幂等与可探测两条要求）。
- `init_schema()` 返回值新增 `schema_meta`（表数 33→35）。当前无下游按表集校验，
  仅提示，留待接线（M2）时统一。

---

## 4. 行数实测（`git apply --numstat`）

| patch | 实测 |
|---|---|
| P1 `gapD-fix` | +59 / −32 |
| P2 `gapD-fix-addendum` | +165 / −16 |
| P3 `gapD-fix-rework` | +206 / −28 |
| P4 `gapD-fix-hotpath` | +94 / −7 |
| P5 `gapD-fix-registry-ddl` | +197 / −18 |
| **P6 `gapD-fix-ddl-selfheal`（本轮）** | **+4 / −2** |

累计 P1..P6 = **+725 / −103**。

apply 顺序：P1 → P2 → P3 → P4 → P5 → P6，逐段 `git apply --check` 干净。

---

## 5. 边界说明

本轮只改**交付物内的 patch 源**（P6）与报告/README；本仓库仍不含 `local-agent/`，
patch 的落点仍是上游 `dongjiagoushi@e087f5f`（见 `README-REPRO.md`）。
`pg_tx_path` 保持 fail-loud（归 M1 / ADR-0013 跟踪项），不得按「pg 可用」预期上生产。
