# M4 收尾 · 全链收口与 apply 链修正

> 触发：Issue #10 收尾指令「M1 到 M6 已完成的不再开单；能合的 PR 合掉」
> 执行：CodeBuddy · 2026-10-14
> 方法：**不采信自述**——上游 `dongjiagoushi@e087f5f` 真 clone，14 段依序 apply 后跑全套件 + 变异

---

## 1. 结论先说

M1→M6 主链**代码面全部落地且已合入 `main`**（M1 `#7`、M2 `#8`、M3 `#9`、M4 `#23`、M6 `#25` 均已 merged）。
唯一**未合**的是 **M5-A（#21）**，而它合不进去**不是代码问题，是交付物打包问题**：

> `PR #21` 的 `mergeable_state = conflict`。原因是 `M5-A` 与 `CP1-b` 在
> `tests/test_data_layer.sh` 上**都往文件尾部追加，且都自称「第 13 组」**——
> 双侧 append 抢同一 EOF 锚点，**任何顺序都进不去 14 段**。

本轮把这条链**真正拉通**：14 段在 `e087f5f` 上**逐段 clean**，7 套件 RC=0，变异有牙齿。

---

## 2. 为什么之前合不了（实测复现）

按 `README-REPRO.md` 原第 2 节顺序 apply（M5-A 排在 M5 之后、M2 之前）：

```
✔ M5-A 在 M5(B) 后 clean
✘ M3        不 clean
✘ M4        不 clean
✘ CP1-b     不 clean   ← 卡在这
```

反过来把 `M5-A` 放最后（CP1-b 先进树）：

```
✘ M5-A 不 clean   ← 卡在这（锚点行号被 CP1-b 顶掉了）
```

根因两条，都不是逻辑冲突：

1. **锚点碰撞**：`M5-A` 与 `CP1-b` 的 `tests/test_data_layer.sh` hunk 都锚在
   `append-only 探针未污染事件流水` **之后紧接 EOF**。谁先进树，谁的 EOF 就变了。
2. **组号撞号**：`M5(B)` 已占「第 12 组」，`CP1-b` 又写「第 12 组」，`M5-A` 再写「第 13 组」——
   纸面上三处口径互相打架（`README` 曾描述「CP1-b 归位成第 13 组」，**代码里并不存在**）。

---

## 3. 本轮改了什么

### 3.1 `M5-A` patch（`2026-10-14-M5-event-contract.patch`）

| 项 | 改前 | 改后 |
|---|---|---|
| 组号 | `[data] 13. 事件契约` | **`[data] 14. 事件契约`** |
| hunk 锚点 | `@@ -447,4 +447,69 @@`（M5(B) 之后） | **`@@ -525,6 +558,71 @@`（CP1-b 第 13 组之后）** |
| apply 位置 | 链中间（M5 之后） | **链尾（必须最后 apply）** |

### 3.2 `CP1-b` patch（`2026-10-14-CP1b-pg-tx-base.patch`）

| 项 | 改前 | 改后 |
|---|---|---|
| 组号 | `[data] 12. pg 事务底座`（与 M5(B) 撞号） | **`[data] 13. pg 事务底座`** |

> 注：`CP1-b` 的 hunk 锚点（`@@ -491,4 @@`）**没变**，只改注释里的组号字符串，
> 所以它在链上的位置与 `--check` 结果都不受影响。

### 3.3 `README-REPRO.md`

- 第 2 节 apply 链补 `M5-A` 段（排最后），段数 **13 → 14**；
- 行数表补 `M5-A = +239 / −5`；
- 第 5 节补「第 14 组（M5-A）」回归锁说明；
- 写下**顺序硬约束**：`M5-A` 必须最后 apply。

### 3.4 `M5-A` 报告（`2026-10-14-M5-event-contract.md`）

- 组号「第 13 组」→「第 14 组」逐处订正；
- §7 复跑基线改为全链 13 段 + M5-A。

---

## 4. 实跑凭据（本机 python3.11）

### 4.1 apply 链

```
git clone …/dongjiagoushi.git && git checkout e087f5f
P1..P7 → M5(B) → M2 → M3 → M4 → CP1-b → M6 → M5-A
→ 14/14 clean（无 fuzz、无 reject）
```

组号落位（apply 后实测）：

```
第 10 组 新增 DDL 不得静默（P5）
第 11 组 DDL 快路径必须自愈（P6/P7）
第 12 组 事件溯源语义（M5 · B 段）
第 13 组 pg 事务底座（CP1-b）
第 14 组 事件契约（M5-A）
```

### 4.2 测试套件（全链 14 段树）

```
test_data_layer.sh   RC=0   （含第 14 组 8 条断言全绿）
test_collab.sh       RC=0   （含第 11 组 M6）
test_peer_collab.sh  RC=0
test_local_agent.sh  RC=0
test_dispatcher.sh   RC=0
test_engine.sh       RC=0
test_ops_sim.sh      RC=0
```

### 4.3 变异测试（第 14 组，逐个注入实跑）

| 变异 | 结果 |
|---|---|
| MUT-A 去掉 `events.validate_event()` 调用 | **RED** `缺必填字段竟被接受（契约形同虚设）` |
| MUT-B 必填字段校验前 early return（静默放行） | **RED** 同上 |
| MUT-C `unregistered_events()` 恒空（逃生舱静默） | **RED** `未登记事件未被留痕（静默溜过 = 契约不可观测）` |

三发全部转红，变异已回滚，工作树干净。

---

## 5. 边界（没瞒）

- **只动交付物（patch / 文档），未动任何已合并的实现代码**。M4 的判据、两态、牙齿一行没碰。
- `CP1-b` 只改了 patch 注释里的组号字符串，**hunk 与行为零变化**——属于「文档 ≠ 代码」那类口径修正，
  是 Issue #24 ① 要求的（原 README 描述的「第 13 组」在代码里不存在，本轮让代码与文档对齐）。
- `M5-A` 的**契约代码本体**（`data/events.py`）一字未改，只改了它在套件里的落位。
- 本轮**未跑** pg 相关信号灯（未装 sqlalchemy，脚本优雅早退 `rc=2`），与 M5-A 无关。
