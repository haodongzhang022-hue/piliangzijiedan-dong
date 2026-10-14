# M4 收尾 · Issue #24 四条口径收口

> 触发：Issue #10「M1 到 M6 已完成的不再开单；能合的 PR 合掉」+ Issue #24 遗留 4 条
> 执行：CodeBuddy · 2026-10-14
> 方法：**不采信自述**——`git apply --numstat` 实测数字，全链实跑

---

## 一句话

M1→M6 主链代码全部落地（含 M5-A 已合 `fc7b16c`）。本轮把 **#24 的四条遗留逐条修掉**，
并把 M4 交付物里那处**死代码**清掉——修的都是「说得清 + 对得上」，没碰任何已合并实现。

---

## 逐条处置

### ① `test_data_layer.sh` 组号撞号 —— 已正修（跨单改动）

Issue #24 ① 指出：`CP1-b` 与 `M5(B)` 都编「第 12 组」，README 说的「归位成第 13 组」**代码里不存在**。

- 实测确认：`2026-10-14-CP1b-pg-tx-base.patch` 原输出 `[data] 12. pg 事务底座`，与 M5(B) 第 12 组实打实撞号。
- **处置选了 ①b（正修）**：把 `CP1-b` patch 内组号改为 **第 13 组**；`M5-A` 原「第 13 组」改为 **第 14 组**，
  锚点从「EOF 追加」改到「CP1-b 第 13 组之后」。
- 全链 apply 后组号实测：`10 / 11 / 12(M5) / 13(CP1-b) / 14(M5-A)`，**无重复**。

### ② M4 行数 `+393 / −21` 对不上 —— 已订正

`git apply --numstat` 实测（M4 patch 相对其基线）：

```
collab/engine.py      +229 / −16
collab/store.py        +10 /  −5
data/migrate.py        +22 /  −0
data/schema.py          +1 /  −0
tests/test_collab.sh  +135 /  −0
tests/test_data_layer.sh +35 / −0
──────────────────────────────
合计                  +432 / −21
```

- README-REPRO 第 2 节行数表：M4 `+393/−21` → **`+432/−21`**；`engine.py` `+219/−16` → **`+229/−16`**。
- M4 报告 §2 / §2.1 同步订正。
- **自相矛盾一并修**：报告 §2 与 §4 现在统一写「第 10 组 **8 条**断言」（原 §2 写 7 条）。
- 顺带（非本单引入）：`CP1-b` 声称 `+247/−34`，实测 **`+262/−34`**，README 与 CP1-b 报告同步订正。

### ③ `test_collab.sh` 死代码 `if False else` —— 已删，注释说清「为什么」

原文：

```python
rep = engine.submit_entity_write(plan, {"step": 2}, principal="agent_b",
                                 derived_from={f"{src}@main": 1}) if False else \
      engine.update_entity_with_base(plan, {"step": 2}, 0, principal="agent_b",
                                     derived_from={f"{src}@main": 1})
```

- 恒取 `else` 分支；注释称「经改道写路径制造」，实际调的是 `update_entity_with_base` —— 注释与代码打架。
- **处置：删掉假分支**，并把「为什么不能走 `submit_entity_write`」写进注释：
  本组要钉的是「**过期 base + 血缘**」的交叉面，而 `submit_entity_write` 只带血缘、不带 base，
  落不到「版本号竞态 × 血缘过期」的交叉点上——这是**选 `update_entity_with_base` 的理由**，不是笔误。
- 修正落在 `2026-10-13-M4-decision-conflict.patch` 内（M4 已合并，patch 是交付物本体）。
- 实跑：删后 14 段链仍 `test_collab.sh` **RC=0**。

### ④ 口径唯一源复核 —— 已对齐

- 段数口径：**14 段 = P1..P7(7) + M5(1) + M2/M3/M4(3) + CP1-b(1) + M6(1) + M5-A(1)**
  （README 第 2 节已补 M5-A 段，顺序排最后）。
- 脚本口径：**14 支**（`repro_common.py` 为公共装配，不计支）。
- README 第 2 节 apply 顺序与 patch 实际落地一致；**M5-A 必须最后 apply** 已写明为硬约束。

---

## 实跑凭据（本机 python3.11，fresh clone `dongjiagoushi@e087f5f`）

```
P1..P7 → M5(B) → M2 → M3 → M4 → CP1-b → M6 → M5-A   → 14/14 git apply clean
test_data_layer.sh   RC=0   （组号 1..12 + 14，无重复）
test_collab.sh       RC=0   （第 10 组 8 条 + 第 11 组 5 条）
test_peer_collab.sh  RC=0
test_local_agent.sh / test_dispatcher.sh / test_engine.sh / test_ops_sim.sh  全 RC=0
test_collab.sh 死代码：0 处
```

---

## 边界（没瞒）

- **只动交付物（patch 内注释 + 文档数字），未动任何已合并实现**：
  M4 判据 / 两态 / 牙齿一行没碰，`CP1-b` hunk 与行为零变化（只改组号字符串）。
- `CP1-b` 组号属于**跨单改动**（#24 ①b 要求「先评再动」）：本轮评过 → 它不改行为、
  只让「文档描述的第 13 组」在代码里真实存在，正是 #24 要的「文档不再出现代码里不存在的东西」。
- 本轮**未跑 pg 信号灯**（未装 sqlalchemy，脚本优雅早退 `rc=2`），与上述改动无关。

---

## 附：Issue #26 ⑤ `commit()` 入口血缘口径（本轮一并收口）

M3（#9）复核 §4c 留的「口径不一致」：`plan` 硬拒、`commit()` 却先回落。

**选了「明确允许回落」这一支**（另一支会打断既有 **6 处**不带血缘的 `engine.commit()` 调用点）：

| 改动 | 内容 |
|---|---|
| `engine.commit()` docstring | 改为如实描述两种口径；删掉「缺血缘直接抛错拒绝」这句与实现打架的话 |
| 回归锁（第 9.7 条） | 经 `commit()` 入口、显式 `derived_from=None` → 断言回落成 `{loc@main: 父版本}` |
| 变异验证 | 去掉回落 → **RED**（`test_collab.sh` 转红），牙齿成立 |
| M3 报告 §4c | 原建议段标注「已收口」，保留原文留档 |

口径写死的结论：**提交的输入语义上就是它覆盖的实体基线**，回落这条边有意义、可反查、可回溯，
**不写 null、不伪造血缘**——故不构成「静默补 null」违约，但必须**说清**，不能让人以为 commit 也硬拒。

### ⑥ DD-3 全量结果位（非缺陷）
`CONFLICT_OUTCOMES` 中 `defer`/`escalate`/`vote` 仍以 `enabled=False` 预留，属**扩位单**，
不在本轮范围 —— 要扩位另行开单。
