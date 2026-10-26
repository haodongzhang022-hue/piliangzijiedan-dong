# M5 · 事件溯源 · 契约层（DD-5 渐进 B→A 的 A 段）— 实施与验证

> 来源：`docs/research/2026-10-08-ADR-collab-core-ruling.md` §3 DD-5 / §5
> Issue：[#11](https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong/-/issues/11)
> 前置：**M5 语义层（B 段）已合入 main**（PR #13 · `d348566`）
> 落点：上游 `dongjiagoushi@e087f5f` 的 `local-agent/`
> 计数口径：唯一源 = `README-REPRO.md` 第 4 节矩阵，本报告不另起口径

---

## 0. 先说清：M5 不是没做完，是**做到 B 段就停了**

DD-5 裁决原文是「**渐进 B→A**」——先 B（append-only 语义 + replay），**再 A（契约）**。
上一轮 M5 报告 §6 边界里写得很直白：

> 「只做语义，**未动 event 契约** —— 按 DD-5『渐进 B→A』，**契约留后续阶段**。」

所以本轮不是重做 M5，是**把 DD-5 欠的 A 段补上**。这与 `#11` 的触发方式（可并行、无前置）
一致：A 段只动 `data/repository.py` / `data/admin.py`（+ 新模块 `data/events.py`），
与 M2/M3/M4 主链**零代码耦合**。

---

## 1. 问题（B 段留的洞，动手前实测）

B 段把 `progress` 钉成 append-only：**改不动、删不掉**了。
但「**能写什么**」仍然没人管——事件名与 payload 是自由文本：

```
repo.record_progress("a1", "随便什么名字", {"随便什么字段": 1})   → 落库成功
repo.record_progress("a1", "entity_updated", {})                → 落库成功（该带 loc 却没带）
```

后果：流水**不可解释**。「`entity_updated`」这条事件到底改了哪个 `loc`？
审计/复盘点开发现 payload 是空的——append-only 保证了「没被改」，没保证「写的是有意义的东西」。

> 一句话：B 段锁住了**不能改**，A 段要锁住**写的得算数**。

---

## 2. 修法（`+239 / −5`，4 文件）

新增 `data/events.py`（契约本体，+138），并在**唯一写入咽喉**接线。

| 交付 | 文件 | 作用 |
|---|---|---|
| 契约登记表 `EVENT_CONTRACT` | `data/events.py` | 事件名 → **必填 payload 字段**。收自全仓 25 个真实 `record_event`/`record_progress` 调用点 |
| 契约版本 `CONTRACT_VERSION` | `data/events.py` | `2026-10-14-01`。改契约 = 加版本，**历史事件按当时版本解释，不回头改流水** |
| 校验 `validate_event()` | `data/events.py` | 空事件名硬拒；已登记类型缺必填字段硬拒（不静默补 null） |
| 前缀通配 `_PREFIX_RULES` | `data/events.py` | `commit_*` 同族事件走统一契约 |
| **写入咽喉接线** | `data/repository.py:record_progress()` | 校验前置；失败抛 `EventContractViolation`，**不落库** |
| 契约可观测面 | `data/repository.py` | `unregistered_events()`（逃生舱不静默）、`event_contract_version()` |
| 管理员路径钉紧 | `data/admin.py:record_event()` | 透传 `strict` 开关 |
| 回归锁 | `tests/test_data_layer.sh` **第 14 组** | 8 条断言 |

### 2.1 为什么要有「逃生舱」（这是本轮最关键的设计取舍）

2500 并发 agent 下，**新事件类型一定先于契约登记出现**。
若一律硬拒，会把没准备好的写路径打崩——**M3 踩过一模一样的坑**
（原语层硬拒 = DD-2 说的「全量铺开」，已返工）。

所以 `record` 默认 **permissive**：

- 已登记类型缺必填字段 → **硬拒**（这是真错误，不能放）
- 未登记类型 → **留痕放行**，并进 `unregistered_events()` 一眼可查
- `strict=True` → 未登记类型也硬拒（数据管理员自己的写入路径用它钉契约）

**默认不假装契约完备**——逃生舱不是「合法」，是「已知的、可观测的欠债」。

---

## 3. 变异测试（拆掉修法，看是否转红）

| 变异 | 手段 | 结果 |
|---|---|---|
| MUT-A | 去掉 `record_progress` 里的 `validate_event` | **RED** `AssertionError: 缺必填字段竟被接受（契约形同虚设）` |
| MUT-B | 缺字段时 `payload.setdefault(f, None)`（静默补 null） | **RED** 同上 |
| MUT-C | `unregistered_events()` 恒返回 `{}`（逃生舱静默） | **RED** `AssertionError: 未登记事件未被留痕（静默溜过 = 契约不可观测）` |

三发都有牙齿；变异已回滚，工作树复跑仍 GREEN。

---

## 4. 回归（本机实跑，非自述）

独立验证：fresh clone `dongjiagoushi@e087f5f` → apply P1..P7 → M5(B) → **M5-A**
（`git apply --check` **clean**，无 fuzz 无拒绝）：

```
test_data_layer.sh   RC=0   含新增第 14 组
test_collab.sh       RC=0
test_local_agent.sh  RC=0
test_dispatcher.sh   RC=0
test_peer_collab.sh  RC=0
test_engine.sh       RC=0
test_ops_sim.sh      RC=0
```

12 支复现脚本：**11 PASS + `pg_tx_path` fail-loud**（与 M5-A 无关，归 CP1-b / #14）。

---

## 5. 验收对照（本段自定，非 #11 原文）

| # | 标准 | 结果 |
|---|---|---|
| 1 | 事件类型**有登记表**，不是自由文本 | ✅ `EVENT_CONTRACT` 25 类 + `commit_*` 前缀族 |
| 2 | 已登记类型缺必填字段**硬拒**（不静默补 null） | ✅ 第 14 组断言 + MUT-A/B |
| 3 | 契约**版本化**，历史事件可追溯 | ✅ `CONTRACT_VERSION` + `event_contract_version()` |
| 4 | 契约外事件**不静默**（可观测） | ✅ `unregistered_events()` + MUT-C |
| 5 | 套件全绿 + 契约回归锁 | ✅ 7 套件 RC=0 + 第 14 组 |
| 6 | 不破坏既有写入（逃生舱兜底） | ✅ 7 套件全过，M2/M3 事件写路径无改动 |

---

## 6. 边界（没瞒）

- **默认 permissive，不是 strict**：未登记类型放行（留痕）。这是刻意的逃生舱，
  不假装契约一次到位。要全量硬拒需逐个登记存量事件名后再翻 `strict`。
- **只钉 `progress` 事件流的类型与必填字段**，payload **值的语义**（如 `loc` 格式）不管——
  那是实体层的事（`collab/engine.py` 已有 `loc://` 寻址）。
- **未动 event 表结构**：契约是写入侧校验，`progress` DDL 不变，纯向前兼容。
- **未动 `dongjiagoushi` 生产代码**：改动只在沙箱副本，以 patch 形态交付。
- pg 分支不挂 append-only 触发器（B 段既有边界），契约是 Python 层校验，**两侧一致**。

---

## 7. 复跑方式

```bash
git clone https://cnb.cool/dongdongxiaozu/dongjiagoushi.git && cd dongjiagoushi
git checkout e087f5f
for p in 2026-10-08-gapD-fix 2026-10-08-gapD-fix-addendum 2026-10-08-gapD-fix-rework \
         2026-10-08-gapD-fix-hotpath 2026-10-08-gapD-fix-registry-ddl \
         2026-10-09-gapD-fix-ddl-selfheal 2026-10-09-gapD-fix-selfheal-lock \
         2026-10-11-M5-event-sourcing; do
  git apply <本仓库>/docs/research/$p.patch
done
git apply <本仓库>/docs/research/2026-10-14-M5-event-contract.patch   # ← 本段
cd local-agent && PYTHONPATH=. bash tests/test_data_layer.sh          # 第 14 组
```

实测：M5-A patch 在 **P1..P7 → M5(B) → M2 → M3 → M4 → CP1-b → M6** 全链上 `git apply` **clean**，apply 后第 14 组全绿。

**顺序是硬约束**：`M5-A`（第 14 组）与 `CP1-b`（第 13 组）都往 `test_data_layer.sh` 尾部追加、
抢同一 EOF 锚点——`M5-A` 必须**最后** apply，物理组序保持 12 → 13 → 14。

**行数口径**：§2 的 `+239 / −5` 与 `git apply --numstat` 一致（收口后锚点改到 CP1-b 之后，
patch 不再吞并后续既有组作上下文，账目回到真实增量）：
`data/events.py`（新）138 行、`data/repository.py` +29/−2、`data/admin.py` +7/−3、
`tests/test_data_layer.sh` +65/−0 —— 合计 **+239 / −5**。
