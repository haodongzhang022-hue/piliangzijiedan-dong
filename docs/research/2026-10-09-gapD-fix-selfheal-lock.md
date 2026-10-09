# 差距 D 修复 · 第 3 轮返工 · P7：自愈回归锁（把「修法」钉成「信号灯」）

> 承接评审对 `31277cf` 的第 3 次打回（触上限）。
> 上一轮（P6）已把判据合流落到 patch 源；本轮补评审明确要求、但 P6 缺口的那一项：
> **「补一条『DROP 表/索引后 init_schema 自愈』回归锁」**。

---

## 一、P6 做了什么、缺了什么

| 项 | P6 状态 |
|---|---|
| 🔴 判据合流 `... or ddl_pending()` | ✅ 已修（`docs/research/2026-10-09-gapD-fix-ddl-selfheal.patch`） |
| 🟡 删恒真断言 `assert M3 not in ddl_pending()` | ✅ 已删 |
| **「DROP 表/索引后自愈」回归锁** | ❌ **未落** |

P6 的自愈验证只写在**报告里的临时实跑**（§1.3 / §1.4）。评审原文要的是
「补一条……回归锁」——**锁**意味着留在套件里、变异必转红、后续任何改动都得过它。
只写报告，等于这层防护**没进 CI**：谁把 `or ddl_pending()` 改回去，
套件仍旧全绿，没人拦。

这正是本轮 PR 里反复出现的同一种病（🔴1 假绿、🔴5 恒真断言）：
**「验证过」≠「锁住了」。**

---

## 二、P7 内容（+48 / −0，单文件）

`tests/test_data_layer.sh` 新增**第 11 组**：DDL 快路径必须自愈。

```
===== [data] 11. DDL 快路径必须自愈 · 对象级判据合流（信号灯） =====
  ✅ 健康库 ddl_pending() 为空（走快路径）
  ✅ DROP 索引后 ddl_pending() 报出（对象级探测没瞎）
  ✅ DROP 索引后 init_schema() 自愈（对象级判据生效）
  ✅ DROP 表后 init_schema() 自愈且不抛错
  ✅ 对象级探测未拖慢快路径：健康库 init_schema() 平均 0.51ms
```

四条断言分别锁四件事：

| 断言 | 锁住什么 | 去掉 P6 修法 |
|---|---|---|
| `ddl_pending() == []` | 健康库不走慢路径 | — |
| `idx_versions_branch in ddl_pending()` | 对象级探测没瞎 | — |
| 索引重建 | **对象级判据生效** | **RED** |
| 表重建且不抛错 | 下游不会 `no such table` | **RED** |
| 平均 <50ms | 不拖慢 🔴1 快路径 | — |

---

## 三、变异测试（有牙齿）

把 P6 的判据改回只看指纹（`if _materialized_ddl_version() != fp:`）：

```
===== [data] 11. ... =====
  ✅ 健康库 ddl_pending() 为空（走快路径）
  ✅ DROP 索引后 ddl_pending() 报出（对象级探测没瞎）
AssertionError: 健康库对象缺失时 init_schema() 不自愈（索引未重建）——判据只看指纹
(exit 1)
```

恢复 → **exit 0**。**信号灯非空转。**

---

## 四、为什么这不是「重复劳动」

上一轮的 P6 由另一条实例先落到分支，已含判据合流；本轮的 P7 **不与之重叠**：

- P6 = `data/schema.py` 的**修法**
- P7 = `tests/test_data_layer.sh` 的**回归锁**

两者是同一条打回要求的两个半句（「判据改……**」，****补一条……回归锁**」）。
P6 做了前半句，P7 补后半句。逐段 apply 后 P1..P7 链完整。

---

## 五、回归

| 项 | 结果 |
|---|---|
| P1..P7 依次 apply（`e087f5f`） | **7/7 干净** |
| `test_data_layer.sh`（P1..P7） | **exit 0**（第 8/9/10/11 组全绿） |
| 变异：判据回退只看指纹 | **exit 1** · 第 11 组 RED |
| `test_collab.sh` | **exit 0** |
| 全量 52 脚本 vs 基线 | **49 PASS / 3 FAIL，失败项逐项 diff 一致** |
| 12 个 `repro_gapD_*.py` | 11 PASS · `pg_tx_path` fail-loud（rc=2） |

基线同源 3 项失败（非本 PR 引入）：
`test_dsh_adapter.sh` · `test_hybrid_bus.sh` · `test_hybrid_pipeline.sh`

---

## 六、实测行数（`git apply --numstat`）

| patch | +/− |
|---|---|
| P1 `gapD-fix` | +59 / −32 |
| P2 `gapD-fix-addendum` | +165 / −16 |
| P3 `gapD-fix-rework` | +206 / −28 |
| P4 `gapD-fix-hotpath` | +94 / −7 |
| P5 `gapD-fix-registry-ddl` | +197 / −18 |
| P6 `gapD-fix-ddl-selfheal` | +4 / −2 |
| **P7 `gapD-fix-selfheal-lock`（本轮）** | **+48 / −0** |
| 累计 | **+773 / −103** |

---

## 七、边界声明

- 本 PR 仍**不含生产代码**：改动是 patch 形态的修法 + 回归锁，落点在上游
  `dongjiagoushi/local-agent/`。apply 顺序见 `README-REPRO.md`。
- **CP1 放行权在人类**：本 PR 只交付修法与证据，不等于生产环境已修。
- `pg_tx_path` 保持 fail-loud，归 M1；**不得按「pg 可用」预期上生产**。
- `goal_meters`：北极星不变。current **0.45** / 1.0 → distance **0.55**，delta **0**。
