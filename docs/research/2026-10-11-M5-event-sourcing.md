# M5 · 事件溯源语义（DD-5）— 实施与验证

> 来源：`docs/research/2026-10-08-ADR-collab-core-ruling.md` §5
> Issue：[#11](https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong/-/issues/11)
> 前置：**无**（与 M1-M4 主链无代码耦合）
> 落点：上游 `dongjiagoushi@e087f5f` 的 `local-agent/`

## 1. 裁决口径回顾

ADR §5 / DD-5：**渐进 B→A** —— 先 append-only 语义 + replay 校验，**再**谈契约。
本步**不改 event 契约**（留后续阶段），只把语义做实。

## 2. 问题（动手前实测）

`local-agent/data/repository.py` 里 `progress` 是**普通表**：`UPDATE` / `DELETE` 一样能改。
`record_progress()` 只负责 `INSERT`，「只增不改不删」是**调用方自觉**，不是约束。

实测（基线 `e087f5f`，未改动）：

```
直连 db.execute("UPDATE progress SET event='HACKED' ...")  → 成功改写   ❌
直连 db.execute("DELETE FROM progress ...")                → 成功删除   ❌
```

事件流水可被任意改写 = 审计/复盘不可信。这正是「口头约定冒充约束」。

## 3. 修法（`+146 / −1`，单文件 `data/repository.py`）

四件事，都落在 `repository.py`，**不碰 M1-M4 主链代码**：

1. **append-only 触发器**（`_ensure_append_only_triggers`）
   `BEFORE UPDATE` / `BEFORE DELETE ON progress` → `RAISE(ABORT, ...)`。
   用触发器而非 Python 层拦截：**绕过 `repository` 直连 `db.execute` 的写法同样被按住**。
   幂等（`CREATE TRIGGER IF NOT EXISTS`），随 `record_progress` 自动挂载。

2. **信号灯 `assert_append_only()`**
   主动探针：拿真实行试 `UPDATE` / `DELETE` 后回滚，**拦不住就抛 `AppendOnlyViolation`**。
   ⚠️ 探针必须命中真实行 —— `WHERE 0=1` 是**假绿**（一行都没碰，触发器不 fire）。
   空表时退回「触发器已登记」检查并返回 `triggers-present(unverified-empty-table)`，
   **不假装验证通过**。

3. **replay 校验 `replay_progress(state)`**
   按 `id` 升序重放（事件序 = 写入序，append-only 保证其不可变），
   与落库状态比对：条数、末态、以及「落库有流水无 / 流水有落库无」双向漂移。
   **不一致就抛 `AppendOnlyViolation`，不吞异常**。

4. **`progress_state()`**：落库状态对照面，供校验使用。

## 4. 变异测试（拆掉修法，看是否转红）

| 变异 | 手段 | 结果 |
|---|---|---|
| MUT-A | 去掉 `_ensure_append_only_triggers`（不挂触发器） | **RED** `AssertionError: append-only 未生效：直连 db.execute 有 2 条写未被拦截` |
| MUT-B | `replay_progress` 漂移时 `return rebuilt`（静默吞掉） | **RED** `AssertionError: replay 漂移未被报出（校验形同虚设）` |

两发都有牙齿 —— 第 12 组不是摆设。

## 5. 回归（本机实跑，非自述）

```
test_data_layer.sh   RC=0   含新增第 12 组
test_collab.sh       RC=0
test_local_agent.sh  RC=0
test_dispatcher.sh   RC=0
test_peer_collab.sh  RC=0
test_ops_sim.sh      RC=0
```

**基线对照**（未改 M5 的 `e087f5f` + P1..P7）：同样 6 个套件全 RC=0 —— **未引入新回归**。

12 个差距 D 复现脚本在 M5 改动后复跑：**10 PASS**（`pg_tx_path` 保持 fail-loud，与 M5 无关）。

## 6. 边界（没瞒）

- **只做语义，未动 event 契约** —— 按 DD-5「渐进 B→A」，契约留后续阶段。
- **pg/mysql 分支不挂触发器**：`db.is_remote()` 时 `_ensure_append_only_triggers` 返回 `False`，
  此时 append-only 退化为 Python 层校验，`assert_append_only()` 返回 `"python-guard"`
  而**不假装有数据库级约束**。pg 侧的完整追齐归发现 I / M1 的 pg 事务底座。
- 覆盖范围：只钉 `progress`（事件流水）。若后续其它表也要 append-only，复用同一套触发器模式。
- **未动 `dongjiagoushi` 生产代码**：改动只在沙箱副本，以 patch 形态交付。

## 7. 复跑方式

```bash
git clone https://cnb.cool/dongdongxiaozu/dongjiagoushi.git && cd dongjiagoushi
git checkout e087f5f
git apply <本仓库>/docs/research/2026-10-08-gapD-fix.patch              # P1..P7 先打到基线
git apply <本仓库>/docs/research/2026-10-08-gapD-fix-addendum.patch
git apply <本仓库>/docs/research/2026-10-08-gapD-fix-rework.patch
git apply <本仓库>/docs/research/2026-10-08-gapD-fix-hotpath.patch
git apply <本仓库>/docs/research/2026-10-08-gapD-fix-registry-ddl.patch
git apply <本仓库>/docs/research/2026-10-09-gapD-fix-ddl-selfheal.patch
git apply <本仓库>/docs/research/2026-10-09-gapD-fix-selfheal-lock.patch
git apply <本仓库>/docs/research/2026-10-11-M5-event-sourcing.patch      # ← 本步
cd local-agent && PYTHONPATH=. bash tests/test_data_layer.sh              # 第 12 组
```

实测：M5 patch 在 P1..P7 基线上 `git apply --check` **clean**，apply 后第 12 组全绿。
