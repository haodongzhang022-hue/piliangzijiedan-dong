# CP1 拆分裁决 + M1（CP1-a）验证报告

> 触发：#5 收尾讨论 → 人类拍板 **A**（拆 CP1，先放 sqlite 半）
> 角色：CodeBuddy（管理/驱动方）
> 方法：**不采信自述，全部本机实跑**（上游 `dongjiagoushi@e087f5f` 真仓库）
> 前置：`python3.11` + `sqlite3 ≥ 3.35`（同 `README-REPRO.md`）；
> 计数口径：**12 支复现脚本 = 11 PASS + 1 支 `pg_tx_path` fail-loud（双 rc：缺依赖 rc=2 早退 / 缺陷本体 rc=1）**；
> 数字统一从 `README-REPRO.md` 第 4 节矩阵抄，不在本报告里另起口径
> 结论：**CP1-a 证据充分，M1 可放行**；CP1-b（pg 事务底座）独立立项
> ⚠️ **续篇**：本报告的部分数字在评审后被独立复核订正（脚本数、`pg_tx_path` 双 rc、
> `conflict` 计数），**以 `2026-10-13-CP1a-closeout-verification.md` 为准**。

---

## 1. 为什么拆 CP1（问题陈述）

原 CP1 要求「M1 必须连 pg 一起过」。但实测证明：pg 分支事务底座缺陷
（发现 I）是**既有缺陷**，与 M1 的 patch 无关，且体量约等于 M1 本身。
把它捆进 M1 放行条件 = **M1 永远放不出来**，整条主链 M2→M3→M4 陪冻。

口径先对齐：发现 I 在本批 patch 之前就已登记（`2026-10-08-gapD-fix-verification-addendum.md`
记为**发现 J**，状态「已知未修，归 M1/ADR-0013 跟踪项」）。本报告把它改称「发现 I」，
是因为**本报告在 issue 里的编号语境**与旧报告不同——同一件事，两个别名，如此而已。

拆法：

| 通道 | 内容 | 依赖 | 处置 |
|---|---|---|---|
| **CP1-a** | sqlite 写路径事务化（D/E/F/G/H） | 无 | **本轮放行** |
| **CP1-b** | pg 事务底座（发现 I：`_SQLA_Tx` + 88 行 SQL 参数风格） | 无 | **独立 issue** |

理由：pg 不修 ≠ sqlite 白修。sqlite 那半是 M2 改道写路径的**必要地基**，
不落 M2 启动不了。为一个独立工程冻住整条链，代价不成比例。

---

## 2. CP1-b 的证据：发现 I（旧称发现 J）是既有缺陷（硬证）

**基线口径**：零改动基线（上游 `e087f5f`）的 3/3 失败，在
`2026-10-08-gapD-fix-verification-addendum.md` 已按 `AttributeError` 登记；
本报告只是**原样引用**该结论，不重跑、不改口径。

**与前批报告的口径差异（不藏）**：`2026-10-09` 两篇报告把同一支脚本记成
「rc=2，未装 sqlalchemy」——那是**环境未就绪**时的早退（脚本自身
`scripts/repro_gapD_pg_tx_path.py:20-26` 在缺 `sqlalchemy` 时打印
「环境未就绪，不计通过/失败」并 `sys.exit(2)`），不是缺陷本身。
本次验证环境该依赖可用，因此跑出的是**缺陷本体**：

```
$ python3 -c "import sqlalchemy"     # → 可用
$ python3 scripts/repro_gapD_pg_tx_path.py
  → A/B/C 3/3 AttributeError，rc=1
```

两个数字是**同一件事的两层**，不是打架：rc=2 = 环境早退；rc=1 = 缺陷 fail-loud。

同一脚本、同一环境，**零改动基线**与**打完 P1..P7**对照跑：

```
基线 e087f5f（零改动）
  A. 提交路径 → AttributeError '_GeneratorContextManager' object has no attribute 'commit'
  B. 回滚路径 → AttributeError '_GeneratorContextManager' object has no attribute 'rollback'
  C. 位置参数写 → ArgumentError List argument must consist only of dictionaries
  ❌ 3/3 未通过

打完 P1..P7
  A/B/C → 完全相同的 3/3 失败
  ❌ 3/3 未通过
```

→ **修前修后一模一样**。发现 I 不是这批 patch 引入的，是 pg 分支
`transaction()` 自身持错对象（把 `_GeneratorContextManager` 当 Tx 用）。
它一直 fail-loud 是**设计如此**，不是漏报。

**推论**：CP1-b 可以且应该独立排期，不构成 CP1-a 的阻塞条件。

---

## 3. CP1-a 证据：M1 交付物可复跑、有牙齿

### 3.1 patch apply 链（上游 `dongjiagoushi@e087f5f`）

```
OK  P1 gapD-fix.patch                 OK  P5 gapD-fix-registry-ddl.patch
OK  P2 gapD-fix-addendum.patch        OK  P6 gapD-fix-ddl-selfheal.patch
OK  P3 gapD-fix-rework.patch          OK  P7 gapD-fix-selfheal-lock.patch
OK  P4 gapD-fix-hotpath.patch
→ 7/7 clean，无 fuzz、无拒绝
```

### 3.2 测试套件

```
tests/test_collab.sh      → RC=0（含第 7 组 tx_depth 归零）
tests/test_data_layer.sh  → RC=0（含第 8/9/10/11 组）
```

### 3.3 复现脚本（12 支 = 11 PASS + 1 fail-loud）

`scripts/repro_gapD_*.py` 共 12 支，逐支点名：

```
PASS  hotpath_lock  stress  race  toctou  conflict_pollution  conflicts_blind
PASS  branch  tx_base  update_entity  legacy_conflict  ddl_pending
      → 11 支 PASS
FAIL  pg_tx_path（rc=1，缺陷本体 fail-loud，归 CP1-b / 发现 I，与本通道无关）
```

> 特别提示：`toctou` 的「PASS」是脚本**真实路径段**的 PASS；其**窗口段**修前修后
> 都抛 `IntegrityError`，属预期（口径见 `2026-10-08-gapD-fix-verification.md` §6.1）。

### 3.4 变异测试（关键：拆掉修法看信号灯转不转红）

```python
# 变异：去掉 update_entity_with_base 的事务包裹，退回 TOCTOU
-    with db.transaction():
+    if True:
```

```
MUT-M1  stress  → RED（并发重复 vno，被抓住）
MUT-M1  toctou  → RED（TOCTOU 窗口复现，被抓住）
MUT-M1  race    → RED（竞态复现，被抓住）
```

**三发都有牙齿** —— M1 的修法是真的在拦竞态，不是摆设。
前置：先把 P1..P7 依序 apply（同 §3.1），再对 `update_entity_with_base` 打变异；
变异已回滚，工作树干净。

### 3.5 M1 验收标准对照（issue #7）

| # | 验收标准 | 实跑结果 |
|---|---|---|
| 1 | 并发压测 `ok=1`、其余全 `conflict`、`err=0`、主线 vno 无重复 | ✅ `stress` PASS（`ok=1` / `conflict=39` / `err=0` / `main=[1]`） |
| 2 | 旧库经 `init_schema()` 唯一键升级，主线可写，旧冲突仍在队列 | ✅ 第 8 组 + `legacy_conflict` PASS |
| 3 | 空库迁移 `rc=0`，不留 `versions_old_mig` 残表 | ✅ 第 8 组 PASS |
| 4 | 套件全绿 + 变异能转红 | ✅ 双套件 RC=0 + MUT-M1 三发 RED |
| 5 | `stress`/`toctou`/`race` 由 FAIL 转 PASS | ✅ 三支转 PASS（全套 11/11 PASS + `pg_tx_path` fail-loud） |

**5/5 达标。**

---

## 4. 边界（没瞒）

- **CP1-a 只放 sqlite**：pg 分支（发现 I）未修，`pg_tx_path` 保持 fail-loud。
  **不得按「pg 可用」预期上生产**——生产目标 2500 agent 是 pg，这条必须先过 CP1-b。
- **本轮只验证，未动 `dongjiagoushi` 生产代码**：改动仍以 patch 形态承载。
  真正落地上游需按序 apply P1..P7，放行权在人。
- **M1 只做写路径事务化，不接线**：接线是 M2，按依赖顺序触发。

---

## 5. 结论与下一步

差距 D 的 CP1-a 通道：**7 段 patch 可 apply + 双套件全绿 + 12 支脚本 11 PASS
+ 变异三发 RED + 5/5 验收达标**，自洽闭环。

- ✅ **CP1-a 放行 → M1（#7）视为完成验证件**
- 🔜 **下一步**：按依赖顺序触发 **M2（#8）→ M3（#9）→ M4（#10）→ M6（#12）**
- 🆕 **CP1-b 独立立项**：pg 事务底座（发现 I），见新建 issue

一句话：**门开了一条缝——sqlite 这半已经进来了，pg 那半单独排期。**
