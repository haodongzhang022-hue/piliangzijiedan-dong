# 差距 D 复现环境说明（README-REPRO）

> 交付物：**报告 + 13 段 patch（P1..P7 差距 D 修法 · M5 独立旁链 · M2 写路径接线 · M3 血缘 · M4 冲突两态 · CP1-b pg 事务底座 · M6 并发回归锁）+ 14 个复现脚本**，全部针对上游仓库
> `dongdongxiaozu/dongjiagoushi` 的 `local-agent/` 子树。**本仓库不含 `local-agent/`**，
> 所以 patch 与脚本不能直接在本仓库 apply/运行——这是设计如此，不是缺文件。
> 本文件把「目标仓库 + 前置条件 + 复跑命令」一次写清，消除「不可 apply / 不可复跑」的歧义。

> **只想看「拉到本地是不是好的」**：跑 `bash tests/test_all.sh`（见仓库 [README](README.md#拉到本地怎么测)）。
> 它会把本节这套脚本和三套信号灯一起跑、给退出码。**注意**：未打批次的上游跑出 FAIL 是
> 本节第 4 节矩阵里的**预期列**，不是环境坏了。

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
git apply ../piliang/docs/research/2026-10-13-M3-derived-from-lineage.patch      # M3 血缘字段 derived_from（DD-2 · 强制 + 反查 + 回溯）
git apply ../piliang/docs/research/2026-10-13-M4-decision-conflict.patch         # M4 decision conflict 两态（DD-3 · 内容级/血缘级 + 阻断·重规划）
git apply ../piliang/docs/research/2026-10-14-CP1b-pg-tx-base.patch              # CP1-b pg 事务底座（发现 I · 第 13 组信号灯）
git apply ../piliang/docs/research/2026-10-14-M6-concurrent-vno-lock.patch       # M6 并发写入不产生重复 vno（第 11 组收口回归锁）
git apply ../piliang/docs/research/2026-10-14-M5-event-contract.patch            # M5-A 事件契约层（DD-5 的 A 段 · 第 14 组信号灯 · 须最后 apply）
```

> 注：P1..P7 是**差距 D（M1）**的交付物（7 段）；`M5`（语义）/ `M5-A`（契约）是**独立旁链**
> （`data/`，与主链无代码耦合，DD-5 渐进 B→A 的两段）；**M2 是主链接线**（`collab/` + `orchestrator.py`）；
> `M3` / `M4` / `CP1-b` / `M6` 依次叠在主链上。
> **14 段 = P1..P7（7） + M5（1） + M2/M3/M4（3） + CP1-b（1） + M6（1） + M5-A（1）**。
> 基线：`M2`、`CP1-b` 都是 **P1..P7**；`M3` 基线 = P1..P7 + M5 + M2；
> **`M4` 基线 = P1..P7 + M5 + M2 + M3**；`CP1-b` 与 `M4` **互不依赖**（两者都只叠在 P1..P7 主链上，
> 顺序可换），故 apply 顺序按上图 **M4 → CP1-b** 排列即可，两边都 clean。
> **`M6` 基线 = P1..P7 + M5 + M2 + M3 + M4 + CP1-b**；只改 `tests/test_collab.sh` 单文件、
> 在**文件末尾追加**第 11 组，与前置各段无交叉。
> **`M5-A` 基线 = 上面全部 13 段**：它往 `tests/test_data_layer.sh` 追加**第 14 组**，
> 锚在 **CP1-b 第 13 组之后**。⚠️ 顺序要求是硬的——`M5-A`（第 14 组）与 `CP1-b`（第 13 组）
> 都追加在 `test_data_layer.sh` 尾部，`M5-A` 必须**最后** apply，否则双侧 append 抢同一 EOF 锚点会 reject
> （M5-A 组号原为「第 13 组」、与 CP1-b 撞号，本轮已订正为第 14 组并把锚点移到 CP1-b 之后）。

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
| **M4** `2026-10-13-M4-decision-conflict` | `collab/engine.py` `collab/store.py` `data/schema.py` `data/migrate.py` `tests/test_collab.sh` `tests/test_data_layer.sh` | **+432 / −21** |
| **CP1-b** `2026-10-14-CP1b-pg-tx-base` | `data/db.py` `data/schema.py` `tests/test_data_layer.sh` | **+262 / −34** |
| **M6** `2026-10-14-M6-concurrent-vno-lock` | `tests/test_collab.sh` | **+96 / −0** |
| **M5-A** `2026-10-14-M5-event-contract` | `data/events.py`(新·138 行) `data/repository.py` `data/admin.py` `tests/test_data_layer.sh` | **+239 / −5** |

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
         branch tx_base update_entity legacy_conflict ddl_pending \
         pg_tx_path pg_tx_semantics pg_tx_concurrency; do
  python3 scripts/repro_gapD_$s.py > /dev/null 2>&1
  # rc: 0=PASS · 1=FAIL（缺陷还在）· 2=环境未就绪（如缺 sqlalchemy，不计通过也不计失败）
  case $? in 0) echo "PASS $s";; 2) echo "SKIP $s";; *) echo "FAIL $s";; esac
done
```

同样的清单也在 `tests/test_all.sh` 里（不带 `pg_*` 的 `sqlalchemy` 依赖差异会自动判 SKIP）。
**脚本可移植性**：全部脚本自带 `sys.path` 装配，从任意目录跑都行——
`repro_common.py` 按脚本自身位置找同级目录，不再依赖写死的绝对路径。

---

> **口径唯一源**：本节矩阵是全部报告/ADR 的数字来源。报告里不再另起口径，
> 要改先改本节。**14 支复现脚本 = 14/14 PASS**（CP1-b 修好后 `pg_tx_path` 不再 fail-loud；
> `repro_common.py` 是公共装配模块，不计入脚本支数）。
> 列口径：`P1..P5` 是三段返工后的中间态（历史列，保留），
> **`P1..P7` 才是差距 D（M1）的结论列**——两列对差距 D 那批结论相同，差异只在
> `hotpath_lock` / `ddl_pending` 的初值（它们分别随 P4 / P5 转 PASS）；
> 主链段（`M2`/`M3`/`M4`/`CP1-b`）**不改这批脚本的结论**，矩阵数字不变。

## 4. 脚本 × 修前/修后 矩阵（本机 python3.11 / sqlite ≥ 3.35 实跑）

| 脚本 | 基线 `e087f5f` | P1+P2+P3 | P1..P5 | P1..P7 | 全链 + CP1-b |
|---|---|---|---|---|
| `repro_gapD_hotpath_lock.py`（🔴1） | N/A（无 migrate） | **FAIL**（1.93s 阻塞） | **PASS**（0.001s） | **PASS**（0.001s） | PASS |
| `repro_gapD_stress.py` | FAIL | PASS | PASS | PASS | PASS |
| `repro_gapD_race.py` | FAIL | PASS | PASS | PASS | PASS |
| `repro_gapD_toctou.py` | FAIL | PASS | PASS | PASS | PASS |
| `repro_gapD_conflict_pollution.py` | FAIL | PASS | PASS | PASS | PASS |
| `repro_gapD_conflicts_blind.py` | FAIL | PASS | PASS | PASS | PASS |
| `repro_gapD_branch.py` | FAIL | PASS | PASS | PASS | PASS |
| `repro_gapD_tx_base.py` | FAIL | PASS | PASS | PASS | PASS |
| `repro_gapD_update_entity.py` | FAIL | PASS | PASS | PASS | PASS |
| `repro_gapD_legacy_conflict.py` | FAIL（无 migrate） | PASS | PASS | PASS | PASS |
| `repro_gapD_ddl_pending.py`（新🔴） | N/A（无 ddl_pending） | FAIL | **PASS**（0.000s） | **PASS**（0.000s） | PASS |
| `repro_gapD_pg_tx_path.py` | FAIL | FAIL | FAIL | **FAIL**（CP1-b 前）| **PASS**（CP1-b · 3/3） |
| `repro_gapD_pg_tx_semantics.py`（新 · CP1-b） | N/A | N/A | N/A | N/A | **PASS**（11 项语义信号灯） |
| `repro_gapD_pg_tx_concurrency.py`（新 · CP1-b） | N/A | N/A | N/A | N/A | **PASS**（双通道并发） |

> `pg_tx_path` 曾 **fail-loud**（pg 分支事务底座缺陷 · 发现 I，旧报告记作发现 J——
> 同一件事两个别名）：M1 阶段**绕开**它、脚本故意保持 FAIL，不让「pg 可用」的假象静默通过。
> **CP1-b 已从根上修好**（`data/db.py` 事务底座重写）：`pg_tx_path` 由 **3/3 FAIL 转 3/3 PASS**，
> 全链 **14 支一次全绿**。凭据 → `docs/research/2026-10-14-CP1b-pg-tx-base.md` §6。
> 注：`pg_*` 三支需 `pip install sqlalchemy`；未装时脚本**优雅早退**（`rc=2`，不计通过也不计失败）。

---

## 5. 测试套件（在 `dongjiagoushi/local-agent/` 内）

```bash
PYTHONPATH=. bash tests/test_collab.sh        # 第 7 组 tx_depth / 第 8 组 M2 / 第 9 组 M3 血缘 / 第 10 组 M4 冲突两态 / 第 11 组 M6 并发 vno
PYTHONPATH=. bash tests/test_data_layer.sh    # 第 8 组迁移（含 M3 补列 + M4 补列）/ 第 9-11 组 DDL / 第 12 组事件溯源（M5）/ 第 13 组 pg 事务底座（CP1-b）/ 第 14 组事件契约（M5-A）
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
  > M3 不动复现脚本的结论（那批是差距 D 的信号灯），矩阵数字不变。
- **第 10 组（M4）是冲突两态的回归锁**，8 条断言覆盖：结果全集（`block`/`replan` 生效、
  预留位未启用）、阻断态（版本号竞态 → `outcome=block`）、重规划态（血缘过期 → `outcome=replan`，
  与 block 队列不混）、**内容级识别**（同键不同值 → block；同值不误报）、
  **血缘级识别**（受管输入 currency 落后被识别；外部输入不计）、
  **两态牙齿**（`replan` 不可 accept 强合、主线未动；`block` 可正常合入）、
  **契约牙齿**（分类器出口受 `assert` 约束，违规 fail-loud；归类桶为闭集；
  `content_conflict` 无死参数）。
  `test_data_layer.sh` 第 8 组另加 **M4 专属场景**：早于两态的库（缺 `outcome` 列）
  经 `init_schema()` 补列 + 建索引，历史行 `outcome` 留空（不伪造）、补后可正常产出带 outcome 的冲突。
  对应 **8 发变异**（拆血缘级 / 拆内容级 / replan 可强合 / 冲突一态化 / 预留位误启用 /
  闸门 outcome 不落库 / M4 迁移未注册 / 分类器契约断言移除）**全部 RED**。
  > M4 复用 M3 血缘做**消费面**（`lineage_stale`），不新增平行核心层；不动复现脚本的结论。
- **第 14 组（M5-A）是事件契约的回归锁**，8 条断言覆盖：契约内事件正常写、已登记类型缺必填字段**硬拒**（不静默补 null）、
  空事件名硬拒、未登记类型**留痕可查**（逃生舱不静默）、`strict=True` 硬拒未登记、契约版本可查、
  `commit_*` 前缀通配族命中、**校验失败不落库**（拒绝是原子拒绝）。
  对应 **3 发变异 RED**（去 `validate_event` 调用 / 必填字段静默放行 / `unregistered_events()` 恒空），本轮逐个注入实跑确认。
  > ⚠️ **本组必须最后 apply**：`M5-A`（第 14 组）与 `CP1-b`（第 13 组）都往文件尾部追加、
> 抢同一 EOF 锚点——顺序错了就 reject（`patch does not apply`）。物理组序也保持 12 → 13 → 14。
  > 凭据 → `docs/research/2026-10-14-M5-event-contract.md`。

- **第 11 组（M6）是并发写入的收口回归锁**（`test_collab.sh`：M6 前 10 组 · 32 条 → M6 后 11 组 · 38 条），5 条断言覆盖：真并发 40 线程同 base
  **零异常** + 恰 1 ok + 其余全 conflict、版本号全库唯一（主线恰 `[1]`）、
  **base 领先主线判 conflict**（`>` 判据的漏网面）、提交/冲突版本均带可反查血缘、
  冲突落闸门带 `outcome` 且两态队列互不串。
  > **11.1 断言「零异常」而非「无重复 vno」**：后者被唯一约束单独兜住，写锁拆掉也不转红。
  > 对应 **4 发变异 RED**（去写锁 / 判据改 `>` / 拆**两层**血缘兜底 / 闸门不落 outcome）；
  > 2 处**双保险**（M1 写锁×唯一约束、M3 engine×store 血缘）单独拆不红，已如实标注，不充数。
  > 凭据 → `docs/research/2026-10-14-M6-concurrent-vno-lock.md`。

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

---

## 7. 协作规程（非复现内容）

[`docs/research/2026-10-23-npc-permission-fallback-order.md`](docs/research/2026-10-23-npc-permission-fallback-order.md) 记录的是 **NPC 在平台上干活时的权限分级与处置顺序**，
不是复现环境的一部分，不需要前置仓库、不需要跑脚本。它只回答一个问题：
**拿到 403 之后该做什么、哪些事不能做。**

对照表：

| 文档 | 讲的是谁 | 需要 `local-agent/` 吗 |
|---|---|---|
| 本文件 §1–§6 | 上游 `dongjiagoushi/local-agent` 的复现环境 | 需要 |
| §7 → 那份规程 | 在 CNB 上执行任务的 NPC 自己 | 不需要 |

**为什么它没有回归锁**：那份规程讲的是平台侧行为（token scope 怎么发、`push --dry-run` 通不通），
本仓库里没有能替它转红的装置。按本仓库自己的标准——第 9/10 组那种「去掉实现就变 RED」才算锁——
硬给它配一组断言只会造出**永远绿**的假锁。宁可明说没有，也不挂一盏假灯。

能锁的那一半已经写进规程 §5.5：`stages` 串行 + 首段 dry-run，探测失败则后面一律不执行。
落地的 diff 是 [`docs/research/2026-10-25-npc-permission-probe.patch`](docs/research/2026-10-25-npc-permission-probe.patch)，
**目前是提案，没合入、没在默认分支上跑过** —— 别把它当已完成状态读。

顺便记一条同源的坑（本轮踩的）：这份 README 一度在两条线上各有一个版本——
本分支写作时还是「7 段 patch / 12 个脚本」，`main` 那条已到「13 段 / 14 个脚本」。
冲突已在本次合并里收口：**沿用本仓库基线版（§1–§6）**，本节只保留规程，数字不再两套。
规矩还是那条：**口径唯一源看文件所在分支**，跨分支比较先 `git diff`。
