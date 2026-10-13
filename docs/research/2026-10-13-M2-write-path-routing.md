# M2 · 写路径接线（差距 C · DD-4）—— 实跑交付报告

> 对应 Issue：[#8](https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong/-/issues/8)（实现）· [#17](https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong/-/issues/17)（管理单）
> 角色：CodeBuddy（驱动/交付方）
> 方法：**不采信自述，全部本机实跑**（上游 `dongjiagoushi@e087f5f` 真 clone → 逐段 apply P1..P7 → 再打 M2）
> 前置：`python3.11` + `sqlite3 ≥ 3.35`；patch 落在 **P1..P7 基线**上
> 计数口径：脚本数/矩阵数字**唯一源 = `README-REPRO.md` 第 4 节**，本报告不另起口径

---

## 0. 结论先说

M2 交付 **+560 / −18**（6 文件），在 P1..P7 基线上 `git apply` **clean**。
`test_collab.sh`（含新增第 8 组）/`test_data_layer.sh` **双 RC=0**；
7 发变异测试**全部 RED**（有牙齿）；11 支复现脚本无回退。

**顺带修掉一个 M1 遗留的真缺陷**：`update_entity_with_base` 的冲突判据
`latest > base_vno` 漏掉「基线**领先**主线」这一面 —— 会**静默覆盖**主线。
详见 §3，这条是 M2 接线时才暴露的，M1 的并发回归没覆盖到。

---

## 1. 目标（DD-4）：写路径从「直接写 payload」改道到状态中介

现状（ADR §2 复核）：`orchestrator.py` 只 `from collab import peer`；
`update_entity_with_base` / `merge_commit` / `check_access` 三函数
**在 engine 之外零调用者** —— 状态中介的写入是**被绕开的**。

M2 把真实写入路径改道为：

```
checkout → update_entity_with_base → commit → merge_commit
                                     ↓
                          conflicts() 产物 → 受理闸门（不静默落盘）
```

---

## 2. 改了什么

### 2.1 `collab/engine.py` —— 改道入口 + 受理闸门（+209/−9）

| 新增 | 作用 |
|---|---|
| `submit_entity_write(loc, payload, principal, branch)` | **唯一写入入口**：checkout 取基线 → update 写版本（带冲突检测）→ commit+merge 整合进主线；冲突则开闸门 |
| `conflict_gate(action, loc/gate_id, principal)` | 受理闸门裁决：`accept`（经 base 校验合入，判据复用 `_baseline_mismatch`）/ `replan`（打回，主线不动） |
| `pending_conflicts(loc)` | 未决冲突队列（受理方工作台数据源） |
| `_current_baseline(loc, branch)` | **基线唯一定义**，`checkout` 与 `update` 共用（杜绝两处口径分歧） |
| `_baseline_mismatch(latest, base)` | 冲突判据 `!=`（见 §3） |
| `_brand` / `_open_gate` / `_apply_gate` | 内部辅助 |

**关键设计**：`submit_entity_write` 一次调用即产生真实可观测痕迹 ——
版本行、commit 行（`status=merged`）、`admin.record_event` 事件流，
不再是「写个 payload 就完事」。

### 2.2 `collab/store.py` —— 闸门表 CRUD（+69/−0）

`conflict_gates` 七件套：`add_gate` / `get_gate` / `pending_gates` /
`list_gates` / `set_gate_status`。

### 2.3 `data/schema.py` —— `conflict_gates` 表 + 两索引（+20/−0）

`payload` 存提案内容（采纳时合入）；`status` ∈ `pending/accepted/replanned/stale`。

### 2.4 `orchestrator.py` —— 分形开发接入改道（+23/−0）

`_fractal_develop` 的小组交付不再只写 relay card：
登记为协作实体（`loc` 可寻址）→ 经 `submit_entity_write` 写入；
冲突在交付卡里**显式报出**（`⚠️ N 条小组交付被判冲突，已进闸门未落主线`），
不静默。

### 2.5 `collab/peer.py` —— 裸 `except: pass` 清零（+53/−9）

原 4 处降级路径全部改为经 `_degraded()` 留痕：

```
_gid_for（gid 降级哈希） / spawn_cohort（未登记状态中介）
peer_message（消息未落库） / _agent_opinion（LLM 故障降级占位）
```

`_degraded()` 三路可见：`_DEGRADED` 表（测试断言）、`stderr`（进程）、
`admin.record_event`（数据层可用时落库）。**不抛异常**（同岗协作是尽力而为），
但**绝不静默**。

### 2.6 `tests/test_collab.sh` —— 新增第 8 组

**10 条断言**，见 §4。

---

## 3. 顺带修掉的 M1 遗留缺陷（**这是本轮最要紧的发现**）

### 现象

`collab/engine.py: update_entity_with_base()` 的冲突判据是：

```python
if latest > base_vno:      # ← 漏
```

它只能抓「基线**落后**主线」，抓不住「基线**领先**主线」——
而后者恰恰**静默覆盖**：

```python
base = 5; latest = 0
latest > base  →  0 > 5  →  False  →  判 ok  →  主线被推进并覆盖
```

### 为什么 M1 没抓住

M1（#7）的并发回归跑的是「N 写者同基于 vN」——彼时各写者 base 都**等于或落后**主线，
`>` 恰好够用。**没有一条用例构造「base 领先主线」**，所以这个面一直裸着。
M2 把它暴露出来，因为改道后 `checkout` 与 `update` 必须共用同一条基线定义，
两处口径一旦不同就立刻表现为假冲突/静默覆盖。

### 修法

```python
return int(latest or 0) != int(base_vno or 0)   # base 必须恰好等于主线
```

同时把 `checkout()` 的基线口径收敛到 `_current_baseline()`（只认版本表主线，
新实体 base=0），`merge_commit()` 的 base 校验也统一为 `!=`。

**四处判据同源**（`update` / `checkout` / `merge_commit` / **闸门 `accept`**），
M2 的改道链路才自洽。

> **复审补齐（本 PR 内第二次返工）**：`_apply_gate()` 的 accept 校验最初**没跟上**
> `!=`，仍是 `latest > base` —— 这是同一漏洞的**第三处现场**。代码评审实跑抓到：
> 走真实公开入口（`update_entity_with_base(base=5)` → `conflict` → `_open_gate`
> → `conflict_gate(accept)`）得到 **`accepted`，主线 payload 从 `{'v':1}` 被覆盖成
> `{'v':7}`**。已改为复用 `_baseline_mismatch()`（与 `update` 逐字同源），
> 并补 8.4b 断言钉死。**教训复用 §7：只覆盖判据一面 = 假绿；这次多覆盖了「领先」面。**

---

## 4. 第 8 组回归（10 条断言，逐条都有实跑）

```
✅ 改道 checkout→update→merge 有真实调用痕迹（commit 真进了 merged 队列）
✅ 同 base 三写者：1 ok + 2 conflict，主线不被静默覆盖
✅ 基线领先主线时判 conflict，不静默覆盖            ← §3 缺陷的回归锁
✅ 冲突进闸门不落主线；replan 后主线仍未动
✅ accept 过 base 校验：主线已前进则 stale，不覆盖他人提交   （判据「落后」面）
✅ accept 过 base 校验：base 领先主线也 stale，不覆盖主线    ← 复审补钉（判据「领先」面）
✅ accept 过 base 校验：未 rebase → stale；rebase 后 → 合入并置 closed
✅ 无写权限写入被拒，未产生落盘
✅ merge_commit 的 base 校验与 update 同口径：落后/领先都 conflict，相等才 merged
✅ peer.py 无裸 except: pass；失败路径必留降级痕迹（不静默吞）
```

---

## 5. 变异测试（拆掉修法，看转不转红）—— 8 发全部 RED

前置：P1..P7 → 再打 M2 → 对生产代码注入变异 → 跑第 8 组。

| # | 变异 | 结果 |
|---|---|---|
| MUT-A | 判据退回 `latest > base` | **RED** `base(5) 领先主线(0) 被判 ok —— 静默覆盖（判据漏网）` |
| MUT-B | `checkout` 退回 `ent["version"]` 单取 | **RED** 首写者落成假冲突，改道链路卡死 |
| MUT-C | 冲突直接落主线（闸门失效） | **RED** 过期 base 写入判 ok，主线被推 |
| MUT-D | `accept` 去掉 base 校验 | **RED** 过期提案 `accepted`，抢覆盖他人提交 |
| MUT-E | `peer.py` 恢复裸 `except: pass` | **RED** `失败被静默吞掉，未登记降级：[]` |
| MUT-F | `merge_commit` 口径退回 `>` | **RED** `声明 base=2 领先主线=1 却 merged` |
| MUT-G | 改道绕过写权限校验 | **RED** 越权写进了库 |
| MUT-H | 闸门 `accept` 判据退回 `>` | **RED** `base(5) 领先主线(1) 的提案被 accepted —— 判据漏网，覆盖主线` |

> **8 发全 RED**（复审补 MUT-H：把 `_apply_gate` 改回 `latest > base` → 8.4b 立刻转红）。

> 变异已全部回滚，工作树干净（复跑第 8 组恢复全绿）。

**诚实备注**：MUT-A / MUT-E / MUT-F 我**第一次跑时是假绿**（测试有洞）。
补了三条断言才转红 —— 过程与原因记在下方 §7「诚实的弯路」。

---

## 6. 回归（本机实跑）

```
test_collab.sh        RC=0   ← 8 组全绿（含新增第 8 组）
test_data_layer.sh    RC=0   ← 11 组全绿
test_local_agent.sh   RC=0   (22 通过 / 0 失败)
test_dispatcher.sh    RC=0
test_peer_collab.sh   RC=0
test_ops_sim.sh       RC=0
test_engine.sh        RC=0
test_dispatch_engine.sh RC=0
```

复现脚本（12 支，口径见 `README-REPRO.md` §4）：

```
11 支 PASS + pg_tx_path fail-loud（rc=1，缺陷本体；归 CP1-b / #14）
```

**M2 未引入任何回退** —— 与 P1..P7 基线逐支一致。

> **复审口径（本次返工后重跑）**：全新 `git clone` → `e087f5f` → **9 段 patch 逐段
> `git apply` clean**（P1..P7 → M5 → M2）→ 8 套测试全 `RC=0`（第 8 组 10 条断言）
> → 12 支脚本 11 PASS + `pg_tx_path` rc=2（环境早退，归 CP1-b）。数字无变化。

---

## 7. 诚实的弯路（没瞒）

1. **MUT-A 第一次假绿**。我最初写的「同 base 三写者」用例，
   在 `>` 判据下**依然**能判出冲突（因为 base=0、latest 递增，`>` 也成立），
   所以它根本没鉴别力。加 `base=5 > latest=0` 这条用例后才转红。
2. **MUT-E 第一次假绿**。我原来只断言「源码里没有 `except: pass`」＋
   「正常路径无降级」——这只证明**没坏**，不证明**坏了会说**。
   补「把 `register_gid` 打成必抛，断言 `_DEGRADED` 记到」后才转红。
3. **MUT-F 第一次假绿**。我用的是「声明 base 落后主线」（`>`/`!=` 结论相同）。
   换成「声明 base **领先**主线（2 > 1）」才区分出两种口径。
4. **一条用例我写错过两次**（8.5 accept 路径）：
   误以为「主线停在 base 就能采纳」——实际要把提案 base **rebase 到主线**才可采纳，
   否则按设计就该 `stale`。改对了，且顺手把 `stale` 也变成断言。

5. **闸门 `accept` 判据漏网（第三处现场）**。我在 PR 里高调宣布「三处判据已统一为
   `!=`」，但**闸门里那处没改**。更糟的是 8.4/8.5 只覆盖了「落后」面，
   所以漏网**又被自己的测试放过一次** —— 直到代码评审走真实公开入口实跑才暴露。
   补法：`_apply_gate` 直接复用 `_baseline_mismatch()`（不再抄判据），并加 8.4b 钉「领先」面。

教训写进第 8 组注释：**回归锁要构造「判据两面都对不上」的用例才有牙齿**，
只覆盖正确路径=假绿。**同一条判据有 N 处现场时，光看「我改了几处」不算数 —— 要看「还有几处能漂移」。**

---

## 8. 边界（没瞒）

- **未动 `dongjiagoushi` 生产代码**：改动以 patch 形态承载，
  落地上游需**按序 apply P1..P7 → 再 apply M2**。
- **pg 分支未修**：`pg_tx_path` 保持 fail-loud（`rc=2` 环境早退 / `rc=1` 缺陷本体），
  归 CP1-b（#14）。**不得按「pg 可用」预期上生产**。
- **M2 只接线**：不动 `data/db.py` 事务底座（属 M1）、不动 pg（属 CP1-b）。
- **M3/M4 仍未启动**：`derived_from` 血缘（#9）、冲突两态（#10）按依赖顺序等本单落地。

---

## 9. 下一步

```
CP1-a ✅ → M1 ✅ → M2 ✅（本报告）→ M3(#9) → M4(#10) → M6(#12)
CP1-b(#14) ∥ 并行，不挡主链
```

一句话：**写路径这次是真接上了 —— 有调用痕迹、冲突有闸门、失败会喊。
顺手揪出 M1 漏掉的一面：基线领先也会静默覆盖；复审又揪出闸门里那处判据没跟上
同一修的第三处现场 —— 两处都已钉成回归锁（8.2b / 8.4b）。**
