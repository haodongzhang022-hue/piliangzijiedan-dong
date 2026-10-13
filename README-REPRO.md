# 差距 D 复现环境说明（README-REPRO）

> 交付物：**报告 + 11 段 patch（P1..P7 差距 D 修法 · M5 · M2 写路径接线 · M3 血缘 · CP1-b pg 事务底座）+ 14 个复现脚本**，全部针对上游仓库
> `dongdongxiaozu/dongjiagoushi` 的 `local-agent/` 子树。**本仓库不含 `local-agent/`**，
> 所以 patch 与脚本不能直接在本仓库 apply/运行——这是设计如此，不是缺文件。
> 本文件把「目标仓库 + 前置条件 + 复跑命令」一次写清，消除「不可 apply / 不可复跑」的歧义。

---

## 1. 前置条件（必须先准备）

```bash
# 上游目标仓库（patch 的落点）
git clone https://cnb.cool/dongdongxiaozu/dongjiagoushi.git
cd dongjiagoushi
git checkout e087f5f          # 全部 patch 的基线 commit（P1..P7 依次 apply）

# 本仓库的交付物（报告 / patch / 脚本）
git clone https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong.git piliang
```

环境：`python3.11` + `sqlite3 ≥ 3.35`（用标准库 `sqlite3`，无第三方依赖）。
pg 分支脚本另需 `pip install sqlalchemy`。

---

## 2. patch 的 apply 顺序（在 `dongjiagoushi/` 内）

```bash
cd dongjiagoushi
git apply ../piliang/docs/research/2026-10-08-gapD-fix.patch            # P1 写路径事务化
git apply ../piliang/docs/research/2026-10-08-gapD-fix-addendum.patch   # P2 冲突独立编号 + 迁移
git apply ../piliang/docs/research/2026-10-08-gapD-fix-rework.patch     # P3 事务收尾 + 迁移下沉
git apply ../piliang/docs/research/2026-10-08-gapD-fix-hotpath.patch    # P4 读热路径快路径
git apply ../piliang/docs/research/2026-10-08-gapD-fix-registry-ddl.patch  # P5 迁移注册表 + DDL 指纹快路径
git apply ../piliang/docs/research/2026-10-09-gapD-fix-ddl-selfheal.patch      # P6 判据合流（对象级自愈）
git apply ../piliang/docs/research/2026-10-09-gapD-fix-selfheal-lock.patch     # P7 自愈回归锁（第 11 组信号灯）
git apply ../piliang/docs/research/2026-10-11-M5-event-sourcing.patch           # M5 事件溯源语义（第 12 组信号灯）
git apply ../piliang/docs/research/2026-10-13-M2-write-path-routing.patch       # M2 写路径接线（DD-4 · 改道 + 冲突闸门）
git apply ../piliang/docs/research/2026-10-13-M3-derived-from-lineage.patch    # M3 血缘字段 derived_from（DD-2 · 强制 + 反查 + 回溯）
git apply ../piliang/docs/research/2026-10-14-CP1b-pg-tx-base.patch            # CP1-b pg 事务底座（发现 I · 第 12 组信号灯）（本轮）
```

> 注：P1..P7 是**差距 D（M1）**的交付物；`M5` 是**独立旁链**（`data/repository.py`，
> 与主链无代码耦合）；**M2 是主链接线**（`collab/` + `orchestrator.py`）。
> 三者基线都是 **P1..P7**，`M2` → `M3` 依次**最后** apply（M3 基线 = P1..P7 + M5 + M2）。

实测行数（`git apply --numstat`，以 patch 为准）：

| patch | 目标文件 | +/− |
|---|---|---|
| P1 `gapD-fix` | `data/db.py` `data/schema.py` `collab/store.py` `collab/engine.py` | +59 / −32 |
| P2 `gapD-fix-addendum` | `collab/engine.py` `collab/store.py` `data/admin.py` `data/cli.py` `data/migrate.py` | +165 / −16 |
| P3 `gapD-fix-rework` | `data/admin.py` `data/db.py` `data/migrate.py` `data/schema.py` `tests/test_collab.sh` `tests/test_data_layer.sh` | +206 / −28 |
| P4 `gapD-fix-hotpath` | `data/migrate.py` `tests/test_data_layer.sh` | +94 / −7 |
| P5 `gapD-fix-registry-ddl` | `data/migrate.py` `data/schema.py` `tests/test_data_layer.sh` | +197 / −18 |
| P6 `gapD-fix-ddl-selfheal` | `data/schema.py` `tests/test_data_layer.sh` | +4 / −2 |
| P7 `gapD-fix-selfheal-lock` | `tests/test_data_layer.sh` | +48 / −0 |
| **M2** `M2-write-path-routing` | `collab/engine.py` `collab/store.py` `collab/peer.py` `data/schema.py` `orchestrator.py` `tests/test_collab.sh` | **+560 / −18** |
| M5 `2026-10-11-M5-event-sourcing` | `data/repository.py` `tests/test_data_layer.sh` | +199 / −1 |
| **M3** `2026-10-13-M3-derived-from-lineage` | `collab/engine.py` `collab/store.py` `data/schema.py` `data/migrate.py` `orchestrator.py` `tests/test_collab.sh` `tests/test_data_layer.sh` `tests/test_peer_collab.sh` | **+425 / −31** |
| **CP1-b** `2026-10-14-CP1b-pg-tx-base` | `data/db.py` `data/schema.py` `tests/test_data_layer.sh` | **+247 / −34** |

---

## 3. 复现脚本怎么跑（从 `piliang/` 根目录）

脚本**自带环境装配**：自行把 `<repo>/local-agent` 加进 `sys.path`、`DB_PATH` 指向临时库。
因此 **不再需要** 旧版注释里的 `cd local-agent && PYTHONPATH=. python3 ../scripts/...`。
只需把上游 `local-agent/` 放到脚本同级目录（或设 `GAPD_LOCAL_AGENT=/path/to/local-agent`）。

```bash
cd piliang
ln -s ../dongjiagoushi/local-agent local-agent     # 或直接 cp -r
python3 scripts/repro_gapD_stress.py               # 通过 → exit 0；失败 → exit 1
```

**每个脚本都有断言与非零退出码**（🐛 评审 🟡1）：`✅ PASS`/`exit 0` 或 `❌ FAIL`/`exit 1`，
可直接当 CI 信号灯。公共前置在 `scripts/repro_common.py`（🐛 评审 🟡3）。

一键跑全套：

```bash
for s in hotpath_lock stress race toctou conflict_pollution conflicts_blind \
         branch tx_base update_entity legacy_conflict ddl_pending pg_tx_path; do
  python3 scripts/repro_gapD_$s.py > /dev/null 2>&1 \
    && echo "PASS $s" || echo "FAIL $s"
done
```

---

> **口径唯一源**：本节矩阵是全部报告/ADR 的数字来源。报告里不再另起口径，
> 要改先改本节。**12 支 = 11 PASS + 1 支 `pg_tx_path` fail-loud。**
> 列口径：`P1..P5` 是三段返工后的中间态（历史列，保留），
> **`P1..P7` 才是本 PR 的结论列**——两列对本批 12 支结论相同，差异只在
> `hotpath_lock` / `ddl_pending` 的初值（它们分别随 P4 / P5 转 PASS）。

## 4. 脚本 × 修前/修后 矩阵（本机 python3.11 / sqlite ≥ 3.35 实跑）

| 脚本 | 基线 `e087f5f` | P1+P2+P3 | P1..P5 | P1..P7（本 PR） |
|---|---|---|---|---|
| `repro_gapD_hotpath_lock.py`（🔴1） | N/A（无 migrate） | **FAIL**（1.93s 阻塞） | **PASS**（0.001s） | **PASS**（0.001s） |
| `repro_gapD_stress.py` | FAIL | PASS | PASS | PASS |
| `repro_gapD_race.py` | FAIL | PASS | PASS | PASS |
| `repro_gapD_toctou.py` | FAIL | PASS | PASS | PASS |
| `repro_gapD_conflict_pollution.py` | FAIL | PASS | PASS | PASS |
| `repro_gapD_conflicts_blind.py` | FAIL | PASS | PASS | PASS |
| `repro_gapD_branch.py` | FAIL | PASS | PASS | PASS |
| `repro_gapD_tx_base.py` | FAIL | PASS | PASS | PASS |
| `repro_gapD_update_entity.py` | FAIL | PASS | PASS | PASS |
| `repro_gapD_legacy_conflict.py` | FAIL（无 migrate） | PASS | PASS | PASS |
| `repro_gapD_ddl_pending.py`（新🔴） | N/A（无 ddl_pending） | FAIL | **PASS**（0.000s） | **PASS**（0.000s） |
| `repro_gapD_pg_tx_path.py` | FAIL | FAIL | **FAIL（预期 · 已知未修）** | **FAIL（预期 · 已知未修）** |

> `pg_tx_path` 是 **fail-loud**：pg 分支事务底座缺陷（发现 I，旧报告里记作发现 J——
> 同一件事两个别名）归 M1 / ADR-0013 跟踪项，本 PR 未修，脚本故意保持 FAIL——不让
> 「pg 可用」的假象静默通过。**两个 rc 都是「预期失败」**：`rc=2` = 缺 `sqlalchemy`
> 时的环境早退（脚本 L20-26）；`rc=1` = 装了依赖后跑出的缺陷本体（属性错误 ×3）。
> 新增报告 `2026-10-13-CP1a-closeout-verification.md` 两种都实跑过。

---

## 5. 测试套件（在 `dongjiagoushi/local-agent/` 内）

```bash
PYTHONPATH=. bash tests/test_collab.sh        # 第 7 组 tx_depth 归零 / 第 8 组写路径接线（M2）/ 第 9 组血缘（M3）
PYTHONPATH=. bash tests/test_data_layer.sh    # 第 8 组迁移（含 M3 血缘补列）/ 第 9-11 组 DDL / 第 12 组事件溯源
PYTHONPATH=. bash tests/test_peer_collab.sh   # 主链分形开发 + **主链 plan 血缘**（M3 第 9 发变异的唯一牙齿）
```

> **M3 变异测试的「牙齿集合」= 上面三个套件，缺一不可。**
> 实测（2026-10-14 复核）：把 `orchestrator.py` 的主链 `derived_from` 拆掉后，
> `test_collab.sh` / `test_data_layer.sh` **双双仍 RC=0**（`orchestrator.py` 不在其覆盖内），
> **只有 `test_peer_collab.sh` 转 RED**。少跑主链套件，「主链不传血缘」这一发就是假 RED。

- 第 9 组是 🔴1 的回归锁：去掉 `migrate.py` 的只读快路径 → **RED**；
  把快路径判据改回硬编码 `M1/M2` → 新增的「注册表迁移不被静默跳过」断言 **RED**。
- 第 10 组是 DDL 循环的回归锁：去掉 `schema.py` 的 DDL 指纹快路径 → **RED**。
- 第 11 组是 DDL 自愈的回归锁：判据退回只看指纹 / `ddl_pending()` 变瞎 → **RED**。
- **第 8 组（M2）是写路径接线的回归锁**，10 条断言覆盖：改道有调用痕迹、
  同 base 并发不静默覆盖、**基线领先主线也判冲突**、冲突进闸门不落主线、
  `accept` 过 base 校验（**落后 / 领先两面**，过期 → stale）、越权写被拒、
  `peer.py` 无裸 `except: pass`。
  对应 8 发变异（判据 `!=` / 基线口径 / 闸门 / 闸门 accept 判据 / 权限 / 降级留痕）**全部 RED**。
- **第 9 组（M3）是血缘字段的回归锁**，6 条断言覆盖：写入带 `derived_from` 且可反查、
  plan/提交缺血缘被拒（**产物边界**，不静默补 null）、原语层缺省回落成推导边（不写 null）、
  plan 显式血缘优先、**可沿链回溯**、强制范围只覆盖 plan/提交（task/skill 不拒）。
  `test_data_layer.sh` 第 8 组另加 **M3 专属场景**：约束已是新版但**早于血缘**的库，
  经 `init_schema()` 补列 + 建索引，历史行血缘留 `{}`（不伪造）、补后可正常带血缘写入。
  对应 **9 发变异**（强制校验 / plan 边界 / 血缘落库 / 反查 / 回溯 / M3 迁移补列 /
  提交校验 / 血缘品类识别 / **主链血缘**）**全部 RED**。
  > M3 不动 12 支复现脚本的结论（那批是差距 D 的信号灯），矩阵数字不变。

---

## 6. 基线漂移说明（2026-10-14 补记）

`local-agent/` 子树的**实际工作基线不是 `e087f5f`**，而是
`../../local-agent` 这一行的落地版（monorepo 拆分前的状态）：

- 相对 `e087f5f`，它**没有** `data/migrate.py`，`data/db.py` 也没有 `BEGIN IMMEDIATE`；
- 因此 **P2..P7 需要 `data/migrate.py` 的补丁，直接打会 reject**；
  P1 可 clean apply，但打进的是「缺 migrate 的树」，语义与本文档不一致。

**复跑要拿到本文档第 4 节矩阵的结果，必须用 `e087f5f` 作基线**（见第 1 节）。
本仓库工作区当前不是 `e087f5f` 树，这点别踩：拿工作区当基线复跑，
会得到「P2..P7 打不上 / M1 修复不生效」的假失败。

> 结论不变：**口径唯一源仍是第 4 节矩阵**，它以 `e087f5f` + P1..P7 为准。