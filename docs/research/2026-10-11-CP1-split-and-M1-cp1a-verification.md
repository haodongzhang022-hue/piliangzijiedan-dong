# CP1 拆分裁决 + M1（CP1-a）验证报告

> 触发：#5 收尾讨论 → 人类拍板 **A**（拆 CP1，先放 sqlite 半）
> 角色：CodeBuddy（管理/驱动方）
> 方法：**不采信自述，全部本机实跑**（上游 `dongjiagoushi@e087f5f` 真仓库）
> 结论：**CP1-a 证据充分，M1 可放行**；CP1-b（pg 事务底座）独立立项

---

## 1. 为什么拆 CP1（问题陈述）

原 CP1 要求「M1 必须连 pg 一起过」。但实测证明：pg 分支事务底座缺陷
（发现 I）是**既有缺陷**，与 M1 的 patch 无关，且体量约等于 M1 本身。
把它捆进 M1 放行条件 = **M1 永远放不出来**，整条主链 M2→M3→M4 陪冻。

拆法：

| 通道 | 内容 | 依赖 | 处置 |
|---|---|---|---|
| **CP1-a** | sqlite 写路径事务化（D/E/F/G/H） | 无 | **本轮放行** |
| **CP1-b** | pg 事务底座（发现 I：`_SQLA_Tx` + 88 行 SQL 参数风格） | 无 | **独立 issue** |

理由：pg 不修 ≠ sqlite 白修。sqlite 那半是 M2 改道写路径的**必要地基**，
不落 M2 启动不了。为一个独立工程冻住整条链，代价不成比例。

---

## 2. CP1-b 的证据：发现 I 是既有缺陷（硬证）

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

### 3.3 复现脚本（12 支）

```
PASS hotpath_lock  stress  race  toctou  conflict_pollution  conflicts_blind
PASS branch  tx_base  update_entity  legacy_conflict  ddl_pending
     → 11/11 PASS
FAIL pg_tx_path（rc=2，fail-loud，归 CP1-b / 发现 I，与本通道无关）
```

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
变异已回滚，工作树干净。

### 3.5 M1 验收标准对照（issue #7）

| # | 验收标准 | 实跑结果 |
|---|---|---|
| 1 | 并发压测 `ok=1`、其余全 `conflict`、`err=0`、主线 vno 无重复 | ✅ `stress` PASS（ok=1 / conflict=8 / main=[1]） |
| 2 | 旧库经 `init_schema()` 唯一键升级，主线可写，旧冲突仍在队列 | ✅ 第 8 组 + `legacy_conflict` PASS |
| 3 | 空库迁移 `rc=0`，不留 `versions_old_mig` 残表 | ✅ 第 8 组 PASS |
| 4 | 套件全绿 + 变异能转红 | ✅ 双套件 RC=0 + MUT-M1 三发 RED |
| 5 | `stress`/`toctou`/`race` 由 FAIL 转 PASS | ✅ 11/11 PASS |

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

差距 D 的 CP1-a 通道：**7 段 patch 可 apply + 双套件全绿 + 15 支脚本 11 PASS
+ 变异三发 RED + 5/5 验收达标**，自洽闭环。

- ✅ **CP1-a 放行 → M1（#7）视为完成验证件**
- 🔜 **下一步**：按依赖顺序触发 **M2（#8）→ M3（#9）→ M4（#10）→ M6（#12）**
- 🆕 **CP1-b 独立立项**：pg 事务底座（发现 I），见新建 issue

一句话：**门开了一条缝——sqlite 这半已经进来了，pg 那半单独排期。**
