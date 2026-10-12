# CP1-a 收口复核 · 实证报告（12 支 = 11 PASS + 1 fail-loud）

> 触发：#5 收尾交接 —— 原发起人（架构·开发）退出，本报告由 CodeBuddy 独立复核并留交接凭据
> 角色：CodeBuddy（管理/驱动方）
> 方法：**不采信自述，全部本机实跑**（上游 `dongjiagoushi@e087f5f` 真仓库，clone 后逐段 apply）
> 前置：`python3.11` + `sqlite3 ≥ 3.35`（同 `README-REPRO.md`）；
> pg 分支脚本另需 `pip install sqlalchemy`（本报告已装，故跑出的是**缺陷本体**）
> 计数口径：**唯一源 = `README-REPRO.md` 第 4 节矩阵**，本报告不另起口径

---

## 0. 本报告要解决什么

历史证据里若干数字**串了口径**，都发生在 10-08/10-09 的早期报告之间：
脚本数有 12 / 15 两种说法（`15 支` 未见于任何现存文档，属账外串号，此处不再复述），
`pg_tx_path` 的失败原因有 `rc=2`（缺依赖）与 `rc=1`（缺陷本体）两种说法——
**两个都对，是两层**；`toctou` 窗口段的 `conflict` 与 `stress` 的 `conflict` 混过一次。
（10-11 验证报告本身 `conflict=39` 口径正确，其顶部行内标注的 `rc=2` 已由本报告补全为双 rc。）

本报告做两件事：

1. **重新从零实跑一遍**，把「谁对」用跑出来的结果钉死，而不是靠文档互相引用；
2. 把**唯一口径源**定死为 `README-REPRO.md` 第 4 节矩阵，其余文档一律引用它。

---

## 1. patch apply 链（上游 `dongjiagoushi@e087f5f`）

```
$ git clone …/dongjiagoushi.git && git checkout e087f5f
$ for p in P1..P7; do git apply --check $p && git apply $p; done

OK  P1 gapD-fix.patch                 OK  P5 gapD-fix-registry-ddl.patch
OK  P2 gapD-fix-addendum.patch        OK  P6 gapD-fix-ddl-selfheal.patch
OK  P3 gapD-fix-rework.patch          OK  P7 gapD-fix-selfheal-lock.patch
OK  P4 gapD-fix-hotpath.patch
→ 7/7 clean，无 fuzz、无拒绝
```

行数（`git apply --numstat`，逐段与 `README-REPRO.md` 第 2 节表核对一致）：

| patch | 实测 +/− | README 表 |
|---|---|---|
| P1 | +59 / −32 | 一致 ✅ |
| P2 | +165 / −16 | 一致 ✅ |
| P3 | +206 / −28 | 一致 ✅ |
| P4 | +94 / −7 | 一致 ✅ |
| P5 | +197 / −18 | 一致 ✅ |
| P6 | +4 / −2 | 一致 ✅ |
| P7 | +48 / −0 | 一致 ✅ |
| **合计** | **+773 / −103** | 一致 ✅ |

---

## 2. 测试套件

```
tests/test_collab.sh      → RC=0（含第 7 组 tx_depth 归零）
tests/test_data_layer.sh  → RC=0（含第 8/9/10/11 组）
```

第 11 组实跑输出（P7 自愈回归锁）：

```
✅ 健康库 ddl_pending() 为空（走快路径）
✅ DROP 索引后 ddl_pending() 报出（对象级探测没瞎）
✅ DROP 索引后 init_schema() 自愈（对象级判据生效）
✅ DROP 表后 init_schema() 自愈且不抛错
✅ 对象级探测未拖慢快路径：健康库 init_schema() 平均 0.50ms
```

---

## 3. 复现脚本（12 支 = 11 PASS + 1 fail-loud）

> **脚本数只有一个数：12。** `scripts/repro_gapD_*.py` 实数 12 支，
> `README-REPRO.md` 第 4 节矩阵 12 行。此前出现的「15 支」系串号，已清零。

**打完全部 P1..P7、本机实跑：**

```
PASS  hotpath_lock  stress  race  toctou  conflict_pollution  conflicts_blind
PASS  branch  tx_base  update_entity  legacy_conflict  ddl_pending
      → 11 支 PASS（逐支点名，不合并计数）
FAIL  pg_tx_path（缺陷本体 fail-loud，归 CP1-b / 发现 I，与本通道无关）
```

### 3.1 零改动基线 vs 打完 P1..P7（同一环境、同一脚本）

| 脚本 | 基线 `e087f5f` | 打完 P1..P7 |
|---|---|---|
| `hotpath_lock` | N/A（无 migrate） | **PASS** |
| `stress` | FAIL | **PASS** |
| `race` | FAIL | **PASS** |
| `toctou` | FAIL | **PASS** |
| `conflict_pollution` | FAIL | **PASS** |
| `conflicts_blind` | FAIL | **PASS** |
| `branch` | FAIL | **PASS** |
| `tx_base` | FAIL | **PASS** |
| `update_entity` | FAIL | **PASS** |
| `legacy_conflict` | FAIL（无 migrate） | **PASS** |
| `ddl_pending` | N/A（无 ddl_pending） | **PASS** |
| `pg_tx_path` | **FAIL** | **FAIL（预期 · 已知未修）** |

→ 与 `README-REPRO.md` 第 4 节矩阵**逐行一致**，其 FAIL 数为 **1**（仅 `pg_tx_path`）。

### 3.2 两支脚本的口径说明（评审追问过的两处）

**`toctou` 的 PASS 是「真实路径段」的 PASS。** 它的窗口段是**手工拆开**
「读 latest → 写新版本」两步，修复后这条手工路径已不再对应真实代码路径，
修前修后都抛 `IntegrityError`——**属预期，不用于说明修复成败**
（口径出处 `2026-10-08-gapD-fix-verification.md` §6.1）。
本机实跑：

```
[窗口段]     两个写者各自读到 base={'A': 0, 'B': 0} → IntegrityError（预期）
[真实路径段] 8 线程同基于 v0 提交 → ok=1 conflict=7 other=0 err=0，主线 vno=[1]
```

**`pg_tx_path` 的 FAIL 有两个 rc，是同一件事的两层，不是打架：**

| rc | 含义 | 出处 |
|---|---|---|
| `rc=2` | **环境未就绪早退**：缺 `sqlalchemy` 时脚本打印「环境未就绪，不计通过/失败」并 `sys.exit(2)`（`scripts/repro_gapD_pg_tx_path.py:20-26`） | `2026-10-09` 两篇报告的记录 |
| `rc=1` | **缺陷本体 fail-loud**：装了 `sqlalchemy` 后 A/B/C 3/3 `AttributeError` / `ArgumentError` | `2026-10-08-gapD-fix-verification-addendum.md` §5.1（记作**发现 J**） |

本机两种都跑过，复现如下：

```
# 未装 sqlalchemy
$ python3 scripts/repro_gapD_pg_tx_path.py
缺少 sqlalchemy —— 本项走 pg/sqlalchemy 代码路径，需先 `pip install sqlalchemy`。
（环境未就绪，不计通过/失败）                    → rc=2

# 装了 sqlalchemy 2.1.4
$ python3 scripts/repro_gapD_pg_tx_path.py
A. 提交路径   → AttributeError '_GeneratorContextManager' object has no attribute 'commit'
B. 回滚路径   → AttributeError '_GeneratorContextManager' object has no attribute 'rollback'
C. 位置参数写 → ArgumentError List argument must consist only of dictionaries
❌ FAIL 发现 I · pg 分支事务底座（已知未修 · fail-loud）：3/3 项未通过   → rc=1
```

**这支脚本存在的意义就是 fail-loud**——把「pg 可用」的假象按住，
不因环境差异把真实跑出来的失败抹成「没装依赖」，也**不要「修」成 PASS**。

### 3.3 发现 I 与旧称发现 J（别名对齐）

同一件既有缺陷（pg 分支 `_SQLA_Tx` 持错对象 + 位置参数风格不符），
在 `2026-10-08-gapD-fix-verification-addendum.md` 里登记为**发现 J**，
在本批次（`2026-10-11` 起）的报告与 issue 里称为**发现 I**——只是 issue 编号语境不同，
**没有第二件缺陷**。

**它是既有缺陷，不是这批 patch 引入的**（硬证）：同一脚本、同一环境，
零改动基线 `e087f5f` 与打完 P1..P7 **跑出完全相同的 3/3 失败**。

---

## 4. 变异测试（拆掉修法，看信号灯转不转红）

前置：先按 §1 依序 apply P1..P7，再对 `collab/engine.py:update_entity_with_base`
打变异（`with db.transaction():` → `if True:`），跑完回滚、恢复工作树。

| 变异 | 结果 |
|---|---|
| MUT-M1 `stress` | **RED** `ok=1 conflict=10 err=29`，29 条 `IntegrityError` |
| MUT-M1 `toctou` | **RED** 真实路径段 3 条 `IntegrityError`，`conflict=3`（应 7） |
| MUT-M1 `race` | **RED** 6 条 `IntegrityError`，`results=2`（应 8） |

**三发都有牙齿** —— 事务包裹一拆，并发重复 vno 立刻被抓住，修法不是摆设。
变异已回滚，工作树干净（复跑 `stress` 恢复 PASS）。

---

## 5. M1（#7）验收标准对照

| # | 验收标准 | 实跑结果 |
|---|---|---|
| 1 | 并发压测 `ok=1`、其余全 `conflict`、`err=0`、主线 vno 无重复 | ✅ `stress` PASS（**`ok=1` / `conflict=39` / `err=0` / `main=[1]`**，N=40） |
| 2 | 旧库经 `init_schema()` 唯一键升级，主线可写，旧冲突仍在队列 | ✅ 第 8 组 + `legacy_conflict` PASS |
| 3 | 空库迁移 `rc=0`，不留 `versions_old_mig` 残表 | ✅ 第 8 组 PASS |
| 4 | 套件全绿 + 变异能转红 | ✅ 双套件 RC=0 + MUT-M1 三发 RED |
| 5 | `stress`/`toctou`/`race` 由 FAIL 转 PASS | ✅ **三支转 PASS**（全套 11/11 PASS + `pg_tx_path` fail-loud） |

**5/5 达标。**

> 标准 1 的 `conflict` 数：**40 线程 N=40 → `ok=1` / `conflict=39` / `err=0`**。
> 此前文档里出现的 `conflict=8` 系串号（与 `toctou` 真实路径段的 `conflict=7` 混了），
> 已按实跑输出订正。

---

## 6. 边界（没瞒）

- **CP1-a 只放 sqlite**：pg 分支（发现 I / 旧称发现 J）未修，`pg_tx_path` 保持 fail-loud。
  **不得按「pg 可用」预期上生产**——生产目标 2500 agent 是 pg，这条必须先过 CP1-b（#14）。
- **本轮只读、只复跑**，未动 `dongjiagoushi` 生产代码；改动仍以 patch 形态承载，
  真正落地上游需按序 apply P1..P7，放行权在人。
- **M1 只做写路径事务化，不接线**：接线是 M2（#8），按依赖顺序触发。

---

## 7. 结论与下一步

差距 D 的 CP1-a 通道：**7 段 patch 可 apply（+773/−103）+ 双套件全绿
+ 12 支脚本 11 PASS + 变异三发 RED + M1 验收 5/5 达标**，自洽闭环。

- ✅ **CP1-a 放行 → M1（#7）视为完成验证件**
- 🔜 **下一步**：按依赖顺序触发 **M2（#8）→ M3（#9）→ M4（#10）→ M6（#12）**
- 🔀 **并行**：CP1-b（#14）· M5（#11，已完成待合并）

一句话：**数字回归一个源，门开了一条缝——sqlite 这半已经进来了，pg 那半单独排期。**
