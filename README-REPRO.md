# 差距 D 复现环境说明（README-REPRO）

> 本 PR 的交付物是 **10 篇报告 + 7 段 patch + 12 个复现脚本**，全部针对上游仓库
> `dongdongxiaozu/dongjiagoushi` 的 `local-agent/` 子树。**本仓库不含 `local-agent/`**，
> 所以 patch 与脚本不能直接在本仓库 apply/运行——这是设计如此，不是缺文件。
> 本文件把「目标仓库 + 前置条件 + 复跑命令」一次写清，消除「不可 apply / 不可复跑」的歧义。

---

## 1. 前置条件（必须先准备）

```bash
# 上游目标仓库（patch 的落点）
git clone https://cnb.cool/dongdongxiaozu/dongjiagoushi.git
cd dongjiagoushi
git checkout e087f5f          # 全部 patch 的基线 commit（P1..P5 依次 apply）

# 本仓库的交付物（报告 / patch / 脚本）
git clone https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong.git piliang
```

环境：`python3.11` + `sqlite3 ≥ 3.35`（用标准库 `sqlite3`，无第三方依赖）。
pg 分支脚本另需 `pip install sqlalchemy`。

---

## 2. 七段 patch 的 apply 顺序（在 `dongjiagoushi/` 内）

```bash
cd dongjiagoushi
git apply ../piliang/docs/research/2026-10-08-gapD-fix.patch            # P1 写路径事务化
git apply ../piliang/docs/research/2026-10-08-gapD-fix-addendum.patch   # P2 冲突独立编号 + 迁移
git apply ../piliang/docs/research/2026-10-08-gapD-fix-rework.patch     # P3 事务收尾 + 迁移下沉
git apply ../piliang/docs/research/2026-10-08-gapD-fix-hotpath.patch    # P4 读热路径快路径
git apply ../piliang/docs/research/2026-10-08-gapD-fix-registry-ddl.patch  # P5 迁移注册表 + DDL 指纹快路径
git apply ../piliang/docs/research/2026-10-09-gapD-fix-ddl-selfheal.patch      # P6 判据合流（对象级自愈）
git apply ../piliang/docs/research/2026-10-09-gapD-fix-selfheal-lock.patch     # P7 自愈回归锁（第 11 组信号灯）（本轮）
```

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

## 4. 脚本 × 修前/修后 矩阵（本机 python3.11.17 / sqlite 3.46.1 实跑）

| 脚本 | 基线 `e087f5f` | P1+P2+P3 | P1..P5（本 PR） |
|---|---|---|---|
| `repro_gapD_hotpath_lock.py`（🔴1） | N/A（无 migrate） | **FAIL**（1.93s 阻塞） | **PASS**（0.001s） |
| `repro_gapD_stress.py` | FAIL | PASS | PASS |
| `repro_gapD_race.py` | FAIL | PASS | PASS |
| `repro_gapD_toctou.py` | FAIL | PASS | PASS |
| `repro_gapD_conflict_pollution.py` | FAIL | PASS | PASS |
| `repro_gapD_conflicts_blind.py` | FAIL | PASS | PASS |
| `repro_gapD_branch.py` | FAIL | PASS | PASS |
| `repro_gapD_tx_base.py` | FAIL | PASS | PASS |
| `repro_gapD_update_entity.py` | FAIL | PASS | PASS |
| `repro_gapD_legacy_conflict.py` | FAIL（无 migrate） | PASS | PASS |
| `repro_gapD_ddl_pending.py`（新🔴） | N/A（无 ddl_pending） | FAIL | **PASS**（0.000s） |
| `repro_gapD_pg_tx_path.py` | FAIL | FAIL | **FAIL（预期 · 已知未修）** |

> `pg_tx_path` 是 **fail-loud**：pg 分支事务底座缺陷（发现 I）归 M1 / ADR-0013 跟踪项，
> 本 PR 未修，脚本故意保持 FAIL 并 exit 1——不让「pg 可用」的假象静默通过。

---

## 5. 测试套件（在 `dongjiagoushi/local-agent/` 内）

```bash
PYTHONPATH=. bash tests/test_collab.sh        # 含第 7 组 tx_depth 归零
PYTHONPATH=. bash tests/test_data_layer.sh    # 含第 8 组迁移 / 第 9 组迁移快路径 / 第 10 组 DDL 快路径
```

- 第 9 组是 🔴1 的回归锁：去掉 `migrate.py` 的只读快路径 → **RED**；
  把快路径判据改回硬编码 `M1/M2` → 新增的「注册表迁移不被静默跳过」断言 **RED**。
- 第 10 组是 DDL 循环的回归锁：去掉 `schema.py` 的 DDL 指纹快路径 → **RED**。

---

## 6. 协作规程（非复现内容）

[`docs/research/2026-10-23-npc-permission-fallback-order.md`](docs/research/2026-10-23-npc-permission-fallback-order.md) 记录的是 **NPC 在平台上干活时的权限分级与处置顺序**，
不是复现环境的一部分，不需要前置仓库、不需要跑脚本。它只回答一个问题：
**拿到 403 之后该做什么、哪些事不能做。**

对照表：

| 文档 | 讲的是谁 | 需要 `local-agent/` 吗 |
|---|---|---|
| 本文件 §1–§5 | 上游 `dongjiagoushi/local-agent` 的复现环境 | 需要 |
| §6 → 那份规程 | 在 CNB 上执行任务的 NPC 自己 | 不需要 |

**为什么它没有回归锁**：那份规程讲的是平台侧行为（token scope 怎么发、`push --dry-run` 通不通），
本仓库里没有能替它转红的装置。按本仓库自己的标准——第 9/10 组那种「去掉实现就变 RED」才算锁——
硬给它配一组断言只会造出**永远绿**的假锁。宁可明说没有，也不挂一盏假灯。

能锁的那一半已经写进规程 §5.5：`stages` 串行 + 首段 dry-run，探测失败则后面一律不执行。
落地的 diff 是 [`docs/research/2026-10-25-npc-permission-probe.patch`](docs/research/2026-10-25-npc-permission-probe.patch)，
**目前是提案，没合入、没在默认分支上跑过** —— 别把它当已完成状态读。

顺便记一条同源的坑（本轮踩的）：这份 README 在 `main` 上已经更新到「13 段 patch / 14 个脚本」，
本分支还是 `main` 合并前的旧版（7 段 / 12 个脚本）。**同一份文件在两条线上有两个版本**，
对着分支读数字会读错。规矩还是那条：**口径唯一源看文件所在分支**，跨分支比较先 `git diff`。
