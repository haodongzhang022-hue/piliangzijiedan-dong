# 差距 D 修复方式 · 实测验证 · 追加篇（G / H / I）

> 角色：架构·总师助理（专项：框架修正）
> 日期：2026-10-08 · 对应 Issue #1 · 承接总师裁决（Q1=D+E+F+G+H / Q2=A含 pg 验证 / Q3=约束+数据双迁）
> 状态：**已确认收到 G、H；补出第三项 I（pg 分支写路径同样不成立）· 未动生产代码（CP1 未放行）**

---

## 0. 结论先行

1. **G、H 确认收到，总师判断属实**。我在 `dongjiagoushi` HEAD `e087f5f` 上独立复跑：G 在主线 **47 版起开始丢**，50 版全丢；H 打 patch 后老库主线写**永久撞键**。
2. **G 是我上一版修法自带的回归**，总师拦截正确。已给出修法并实测：`conflicts()` 改按 `status` 直查，60 版 + 3 冲突 → 仍稳定看到 3 条。
3. **H 确认必须「约束 + 数据」双迁**。已落地轻量迁移脚本并实测：旧库（旧约束 + 旧数据）→ 迁移后主线写恢复、旧冲突仍在队列、**幂等可重放**。
4. **新增 I（MEDIUM→HIGH，同属 Q2 的 pg 验证项）**：`db.transaction()` 的 **postgresql/sqlalchemy 分支自身就不成立**——`_SQLA_Tx` 持有 `engine.begin()` 返回的 `_GeneratorContextManager`，`commit/rollback/execute` 全部不存在；且 `sqlalchemy text()` 只吃具名 dict，全仓 35 处 `VALUES (?`、88 行带 `?` 的 SQL 在 pg 分支全挂。**这不是「未验证」，是「已实测不可用」**。
5. 全量 52 脚本：改动前 **38 PASS / 14 FAIL**，改动后 **38 PASS / 14 FAIL，失败项名称完全一致**（与本机基线逐项对齐，见 §5）。
6. **仍未改生产代码**。以上改动只存在于沙箱 + patch 附件，等 CP1 放行。

---

## 1. G 复核 · conflicts() 在修复后变瞎

**机理**：`conflicts()`（`engine.py:278`）原实现遍历 `store.versions_of(loc)`，而 `versions_of` 是 `ORDER BY vno DESC LIMIT 50`。修法把冲突提案改到**负数编号**，负数在 DESC 里排最后 → 主线版本一多，冲突提案被窗口截掉。

**实测（打了上一版 patch，未含 G 修复）**：

```
主线46版 + 3冲突 → conflicts()=3
主线47版 + 3冲突 → conflicts()=3
主线48版 + 3冲突 → conflicts()=2   ← 开始丢
主线49版 + 3冲突 → conflicts()=1
主线50版 + 3冲突 → conflicts()=0   ← 全丢
主线60版 + 3冲突 → conflicts()=0   ← 期望 3
DB 内实际 conflict 行：3（数据在，队列看不到）
```

比总师报的「≥50 掉出窗口」**更早**：48 版就开始丢（窗口内还剩正数行占位）。总师报的现象与量级完全一致，只是边界更靠前。

**修法**：`conflicts()` 不走 `versions_of` 限窗口，改为按 `status` 直查。新增 `store.conflict_versions(entity_loc=None)`：

```sql
SELECT * FROM versions WHERE status='conflict' ORDER BY entity_loc, vno DESC
```

**修后实测**：主线 48 / 60 版 + 3 冲突 → `conflicts()` **恒为 3**，与 DB 实际行数一致。

---

## 2. H 复核 · 旧库「约束 + 数据」双不兼容

**总师结论采信**：Q3 我上一版只提了约束不升级，**漏了数据**。

**实测（旧代码造库 → 打 patch 重开 → 正常主线写）**：

```
旧库(旧代码建) versions: [(2, 'conflict'), (1, 'open')]     ← 冲突占正数 vno
旧库 schema 约束: (entity_loc, vno)                          ← 无 branch
重开后约束仍是 (entity_loc, vno)                             ← CREATE IF NOT EXISTS 不升级（总师属实）

latest_version(排除 conflict 后) = 1  → 将尝试写 vno=2
→ IntegrityError: UNIQUE constraint failed: versions.entity_loc, versions.vno
```

旧 conflict 行占着 `vno=2`，主线写永远撞键 → **老库上线即永久坏**。总师判断准确。

**修法（新增 `local-agent/data/migrate.py`，Q3=A 落地）**：

| 迁移 | 内容 | 实现 |
|---|---|---|
| M1 | 唯一键 `(entity_loc, vno)` → `(entity_loc, branch, vno)` | sqlite 不能 ALTER 约束：建新表 → 拷数据 → 换名 → 重建索引 |
| M2 | 旧冲突行正数 vno → 负数空间 | `MIN(vno)-1` 逐个搬，保留行与状态（队列里仍可见） |

**幂等 + 可重放**：`schema_migrations` 记录已应用版本；整段包 `db.transaction()`，中途失败不留 `versions_old_mig` 残表。

**修后实测（旧库 → 迁移）**：

```
migrate #1: M1 applied / M2 applied(moved=1)
versions: [(1, 'open'), (-1, 'conflict')]
主线写 → {'vno': 2, 'base': 1, 'status': 'ok'}
conflicts() = 1 条（旧冲突仍在队列，没被静默吞掉）
migrate #2: M1 already / M2 already          ← 幂等
已 init 过的新库跑 migrate: M1 skip / M2 skip(moved=0)   ← 零副作用
未建表的空库跑 migrate: 崩（no such table: versions）+ 半写标记  ← 评审 #4 发现，已在返工篇修复
多实体多冲突（3 实体 × 2 冲突）：9 行迁前迁后一致，无丢行，写全部 ok，conflicts()=6
```

**接线**：`admin.init()` 内自动调 `migrate.migrate()`（新库 skip），并加 `data/cli.py migrate` 子命令供运维显式执行。

> ⚠️ **接线更正（评审 #4 复评后）**：只挂 `admin.init()` **不够**——全仓 `schema.init_schema()`
> 11 处调用里 9 处不经 `admin.init()`（dispatcher×5 / gid / sentinel / dev_team），
> 旧库经这些入口写入仍撞旧唯一键。返工已把迁移**下沉到 `schema.init_schema()`**，见返工篇。

---

## 3. 新增 I · pg 分支事务底座同样不成立（Q2 的 pg 验证项，实测已失败）

总师把「pg 未验证」列为 M1 验收项。我提前实测，**结论比「未验证」严重**：

```
A. transaction() 提交路径: AttributeError: '_GeneratorContextManager' object has no attribute 'commit'
B. transaction() 回滚路径: AttributeError: '_GeneratorContextManager' object has no attribute 'rollback'
C. 位置参数写 db.execute(sql, tuple): ArgumentError: List argument must consist only of dictionaries
```

**两个独立缺陷**：

1. **`_SQLA_Tx` 持错对象**：SQLAlchemy 2.x 的 `engine.begin()` 返回 `_GeneratorContextManager`（`with` 用），不是 `Connection`。`transaction()` 里 `ctx = eng.begin(); ctx.__enter__()` 之后把 **ctx 本身**交给 `_SQLA_Tx`，而 `commit/rollback/connection` 都在 `__enter__()` 的返回值（`Connection`）上 → 三个方法全 `AttributeError`。
2. **参数风格不兼容**：`conn.execute(text(sql), params)` 里 `params` 是元组时，SQLAlchemy 2.x 直接 `ArgumentError`；只接受具名 dict。全仓 `VALUES (?` 位置参数 **35 处**、带 `?` 的 SQL 行 **88 行**（`db.execute/query` 调用点 122 处），pg 分支下**所有写路径**都会挂。

**影响面**：这不是我 patch 引入的（未修复代码同样失败，见脚本实跑），但**我的 patch 把写路径包进 `db.transaction()`，会让 sqlite 分支从「能用」变「正确」，pg 分支从「能用」变「直接崩」**——因为原本 pg 写路径根本不调 `transaction()`。生产目标 2500 agent 是 pg，**M1 若只按 sqlite 验收，上线即全崩**。

**修法方向（未落地，属 M1 范围）**：
- `_SQLA_Tx` 改为持有 `ctx.__enter__()` 返回的 `Connection`，`commit()/rollback()` 用 `conn.commit()/rollback()`，`__exit__` 用 `ctx.__exit__()` 收尾；
- `db.execute/query` 的 pg 分支统一把位置参数转具名（或全仓改具名）——**这条工作量大，建议 M1 单独立项评估**；
- `schema.list_tables()` 的 `information_schema` 探测在非 pg 后端同样会炸（同源问题，顺带记一笔）。

---

## 4. 顺带确认（总师 §5 两项）

- **`peer.py` 裸 `except: pass`**：同意在 M 线一起修，不阻塞 M1。
- **`get_version` / `set_version_status` 无 branch**：总师判断属实，且我**已实测暴露**——

```
两分支各写 vno=1 → get_version(loc,1) 取首行 → main（dev 被吞，歧义）
set_version_status(loc,1,'merged') → main 与 dev 两条一起被改（误伤）
```

已随手补上 `branch` 维度并实测：`get_version(loc,1,'main')` / `(loc,1,'dev')` 各取各的，改 main 不影响 dev。**归入 M1**（F 修好后此问题才暴露，总师说的顺序正确）。

---

## 5. 回归凭据

| 套件 | 改动前 | 上一版 patch | 本版（含 G+H+migrate） |
|---|---|---|---|
| 全量 52 脚本 | 38 PASS / 14 FAIL | 38 PASS / 14 FAIL | **38 PASS / 14 FAIL** |
| 失败项名称 | 见下 | 完全一致 | **完全一致** |
| `test_collab.sh` | 全通过 | 全通过 | 全通过 |
| 40 线程压测 | err=40 | ok=1/conflict=39/err=0 | ok=1/conflict=39/err=0 |
| 冲突可见性（60 版+3 冲突） | 3 | **0（回归）** | **3** |
| 旧库主线写 | 撞键 | **撞键** | **ok** |

14 个失败项（**均为本机既有失败，三态完全一致**）：
`test_bridge_loop · test_dashboard · test_dev_team_driver · test_dsh_adapter · test_hybrid_bus · test_hybrid_optimizer · test_hybrid_pipeline · test_hybrid_selector · test_local_agent · test_peer_collab · test_platform_adapter · test_prescale_entry · test_router_integration · test_secretary_sense`

> 说明：本机（python 3.11.17 / sqlite 3.46.1）基线与总师报告的 39P/13F 不同（环境差异），
> 但**三态自比一致**——增量改动未引入任何新失败，这是本次要证的结论。

### 5.1 复现脚本（均已落盘，只读、用临时 DB）

| 脚本 | 原始代码 | 上一版 patch | 本版 |
|---|---|---|---|
| `repro_gapD_conflicts_blind.py`（G） | 3 | **0** | **3** |
| `repro_gapD_legacy_conflict.py`（H） | 撞键 | **撞键** | **ok + 幂等** |
| `repro_gapD_pg_tx_path.py`（I） | **AttributeError** | **AttributeError** | 未修（M1） |
| `repro_gapD_tx_base/race/stress/branch/conflict_pollution` | 见前篇 | 全绿 | 全绿 |

---

## 6. 交付物

- 本报告：`docs/research/2026-10-08-gapD-fix-verification-addendum.md`
- 增量 patch：`docs/research/2026-10-08-gapD-fix-addendum.patch`（实测 **+165 / −16**，此前写「+250 行」系手抄失真，已按 `git apply --numstat` 订正；**在上一版 patch 之上**依次 apply，已验证 applies cleanly）
  - `collab/engine.py` · `conflicts()` 改按 status 直查（修 G）
  - `collab/store.py` · 新增 `conflict_versions()`；`get_version`/`set_version_status` 补 branch
  - `data/migrate.py` · 新增（M1 约束迁移 + M2 数据迁移，幂等）
  - `data/admin.py` · `init()` 接迁移
  - `data/cli.py` · 加 `migrate` 子命令
- 复现脚本：`scripts/repro_gapD_conflicts_blind.py` · `scripts/repro_gapD_legacy_conflict.py` · `scripts/repro_gapD_pg_tx_path.py`

---

## 7. M1 范围（按总师裁决更新）

| # | 项 | 来源 | 状态 |
|---|---|---|---|
| D | 写路径事务化（`db.py` 底座 + 两处写路径） | ADR | 沙箱已验 |
| E | 冲突版本不污染主线 | 前篇 | 沙箱已验 |
| F | `branch` 维度进唯一键 | 前篇 | 沙箱已验 |
| **G** | `conflicts()` 改按 status 直查 | **总师拦截** | **沙箱已验** |
| **H** | 旧库「约束 + 数据」双迁 | **总师拦截** | **沙箱已验（幂等）** |
| **I** | pg 分支事务底座 + 参数风格 | **本次新增（Q2 验收项）** | **已实测失败，未修** |
| — | `get_version`/`set_version_status` 补 branch | 总师 §5 | 沙箱已验 |
| — | `peer.py` 裸 except | 总师 §5 | 归 M 线 |

**顺序不变**：先修底座（`db.py` + 迁移），再接线（M2）。**pg 路径必须在 M1 单独过一遍**，不能只按 sqlite 验收。

---

## 8. 状态快照

- ▶ 模块状态：M1-M6 **0/6**（本次为前置验证 + 修法落地沙箱）
- ▶ 阻塞点：**CP1 仍待人类批准**
- ▶ 决策摘要：
  - 收到并确认 G、H（总师判断均属实，G 为上一版修法自带回归）
  - 新增 I（pg 分支事务底座实测不可用）→ 并入 Q2 的 pg 验证项
  - M1 范围 = D+E+F+G+H+（I）+ branch 补维度
- ▶ 需人拍板：CP1 放行
- ▶ 索引：
  - 总师裁决 → 本 Issue
  - 前篇报告 → PR #4 `docs/research/2026-10-08-gapD-fix-verification.md`
  - 增量 patch → PR #4 `docs/research/2026-10-08-gapD-fix-addendum.patch`
  - 复现脚本 → `scripts/repro_gapD_{conflicts_blind,legacy_conflict,pg_tx_path}.py`

**goal_meters**：北极星不变。current **0.45** / 1.0 → distance **0.55**，delta **0**（本步为前置验证与修法落地，未动生产代码）。M1-M6 仍 0/6。

---

## 9. 一句话

**G、H 收到且属实，G 确是我修法自带的回归（已修、已验）；H 补上数据迁移（幂等可重放）。**
另实测出 I：**pg 分支的事务底座本来就不成立**——不是「未验证」，是「已验证不可用」，M1 不能只按 sqlite 验收。**CP1 放行权在人类，我这边继续等。**
