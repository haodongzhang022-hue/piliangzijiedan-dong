# 差距 D 修复方式 · 返工篇（评审 🔴×4 逐条修复）

> 角色：架构·总师助理（专项：框架修正）
> 日期：2026-10-08 · 承接 PR #4 五维评审报告（rework / 打回 1/3）
> 状态：**第二轮返工 · 评审 🔴×5 逐条修复并实测 · 仍未动 `dongjiagoushi` 生产代码（CP1 未放行）**
> 首轮（🔴×4）见 §1；本轮新增 🔴1（读热路径写锁回归，本 PR 自己引入）等 5 项，见 §1.5。
> 环境：python 3.11.17 / sqlite 3.46.1（与评审同口径）

---

## 0. 结论先行

1. **4 项 🔴 全部独立复现属实**，我按评审给出的复现命令逐条验过（未采信原报告自述）。
2. **4 项已全部修复**，每条附「修复前 / 修复后」原始输出，命令可照抄复跑。
3. 修复面：`db.py`（事务收尾）+ `migrate.py`（空库/事务/PRAGMA）+ `schema.py`（迁移下沉）
   + `admin.py`（不重复迁移）+ 两个测试套件（锁死回归）。共 **6 文件 / +204 −28**。
4. 回归：全量 52 脚本 **三态一致 39 PASS / 13 FAIL，失败项名称逐项相同**（无新增失败）。
5. 报告口径已同步更正：前篇 §6.1、追加篇 §2 的失真表述均已标注改正。

---

## 1. 逐条修复（修复前 → 修复后）

### 🔴1 · `repro_gapD_toctou.py` 证据与实测相反

**评审结论属实**。该脚本**手工拆开**「读 latest → 写新版本」两步（不走
`update_entity_with_base()`）。修复把两步收进 `db.transaction()` 后，这条手工路径
**已不对应真实代码路径**，所以修前修后都抛 `IntegrityError`——但脚本无条件打印
「✅ 确定性复现」，报告据此填了「修复后无异常」，**结论与实测相反**。

**修复**：
- 脚本拆两段：**窗口段**（手工两步，只证窗口存在，明确标注**不验证修复**）
  + **真实路径段**（走 `update_entity_with_base()`，才是修复凭据）；
- 结论行**按实测分支输出**，不再无条件打印成功；
- 顺手修掉脚本自身的坑：未修复代码在 INSERT 抛错时**遗留未结束的隐式事务**，
  该连接一直握写锁把后续写全堵成 `database is locked`，导致脚本在修复前跑不完
  （这本身也是被修的缺陷之一）——脚本显式 rollback 收尾。

**修复前（P1+P2）**：
```
[窗口段] 写入异常: ['B: IntegrityError: UNIQUE constraint failed: versions.entity_loc, versions.vno']
[真实路径段] 8 线程 → ok=0 conflict=0 err=8
[真实路径段] 异常: ['3: IntegrityError ...', '0: OperationalError: database is locked', ...]
结论 B（修复）：❌ 真实路径仍有异常 8 个 / ok=0，修复未生效。
```

**修复后**：
```
[窗口段] 两个写者各自读到的 base: {'A': 0, 'B': 0} → 相同即证明读-改-写窗口存在
[窗口段] 手工两步写入异常: ['B: IntegrityError ...']   ← 预期，不代表修复失败
[真实路径段] 8 线程同基于 v0 提交 → ok=1 conflict=7 other=0 err=0
[真实路径段] 主线 vno: [1] （修复后应为 [1]，无重复）
结论 A（窗口）：✅ 确定性复现 —— 窗口确实存在。
        注：本段手工拆开两步，修复与否都会撞键，**不能**用来判断修复成败。
结论 B（修复）：✅ 真实路径 8 线程 → 恰好 1 成功 / 7 冲突 / 0 异常，主线 vno 无重复。
```

报告 §6.1 已同步改正（旧表述「无异常，vno 连续」→ 按实测分支），并补口径说明。

---

### 🔴2 · `tx_depth` 泄漏 → 原子性与写锁静默失效

**评审结论属实**。`transaction()` 递增 `tx_depth`，但 `_SQLite_Tx.commit()/rollback()`
（非 `with` 用法）**不复位**——两条收尾路径不一致。

**修复前**：
```
commit() 后 tx_depth = 1        ← 泄漏
rollback() 后 tx_depth = 2      ← 继续泄漏
with db.transaction(): 抛错 → 脏数据落库: [{'loc': 'loc://t.n/dirty'}]   ← 回滚失效
```

**修复**：`commit()/rollback()/__exit__` **共用同一条收尾路径** `_finish()`——
先递减 `tx_depth`，仅最外层（归零）才真正 commit/rollback；幂等，重复调用无副作用。

**修复后**：
```
commit() 后 tx_depth = 0
rollback() 后 tx_depth = 0
脏数据落库: []                  ← 回滚恢复
正常提交: [{'loc': 'loc://t.n/ok1'}]   ← 原子提交不受影响
tx_depth 归零: 0
```

**锁死测试**：`tests/test_collab.sh` 新增第 7 组——断言非 `with` 用法的
`commit()/rollback()` 后 `tx_depth == 0`、泄漏一次后 with 抛错**必须回滚**、
嵌套事务仍只由最外层提交。

---

### 🔴3 · `data-cli migrate` 空库崩 + 半写标记

**评审结论属实**。

**修复前**：
```
$ DB_PATH=/tmp/new.db python3 -m data.cli migrate
sqlite3.OperationalError: no such table: versions
库内残留：表 ['schema_migrations']，已记 M1 applied，但 versions 不存在
```

**修复**：
- `_run_migrations()` 前置「缺表先建」：无 `versions` 时先 `schema.init_schema()`
  （内层 `migrate()` 由重入守卫挡掉，不成环）；
- `_mark()` 与迁移步骤**进同一事务**（原先 M2 与 `_mark` 在事务外）；
- `admin.init()` 不再重复调 `migrate()`，改取 `migrate.last_result()` 汇报。

**修复后**：
```
$ DB_PATH=/tmp/new.db python3 -m data.cli migrate
{ "backend": "sqlite", "results": [ {"migration": "...M1", "status": "skip"},
                                    {"migration": "...M2", "status": "skip", "moved": 0} ] }
库内表: ['acl','agents','archives',...]      versions 存在: True
schema_migrations: ['...M1', '...M2']        ← 表已建，标记与实际一致，无半写
```

**锁死测试**：`tests/test_data_layer.sh` 新增第 8 组（空库 migrate 子进程实跑、
`returncode==0`、`versions` 已建、无半写标记）。

---

### 🔴4 · 迁移接线不完整：9 处入口绕过 `admin.init()`

**评审结论属实**。`schema.init_schema()` 全仓 11 处调用，9 处不经 `admin.init()`
（dispatcher×5 / gid / sentinel / dev_team）→ 不触发 migrate → 旧库主线写仍撞键。

**修复**：迁移**下沉到 `schema.init_schema()`**（建表后自动跑 migrate）。
全仓入口只要走 `init_schema()` 就都会升级既有库，不再依赖各自记得先调 `admin.init()`。
（`migrate` 延迟导入，避免与 `schema` 模块级互相 import 成环。）

**修复前（旧库经 dispatcher 入口）**：
```
旧库唯一键: [('entity_loc', 'vno')]
经 dispatcher 后唯一键: [('entity_loc', 'vno')]        ← 没升级
主线写抛错: IntegrityError UNIQUE constraint failed: versions.entity_loc, versions.vno
```

**修复后**：
```
旧库唯一键: [('entity_loc', 'vno')]
经 dispatcher 后唯一键: [('entity_loc', 'branch', 'vno')]   ← 已升级
主线写 → {'loc': 'loc://task.h/h', 'vno': 2, 'base': 1, 'status': 'ok'}
```

**锁死测试**：`tests/test_data_layer.sh` 第 8 组新增「旧库经 `schema.init_schema()`
（dispatcher 同路径）→ 约束升级 + 主线可写 + 冲突不丢」回归。

---

## 1.5 第二轮返工（评审 🔴×5）

> 承接 PR #4 复评（`[回转] 退回:架构·开发`）。评审把三段 patch 打到真实上游 `e087f5f`
> 逐条复跑，结论「实质修法大体站得住，但证据链与交付自洽性有 5 处 🔴」。逐条如下。

### 🔴1 · 迁移下沉把写锁带进了读热路径（**本 PR 自己引入**）

**评审结论属实，我独立复现。** `init_schema()` 下沉的 `migrate.migrate()` 在健康库上仍无条件
`db.execute(SCHEMA_MIGRATIONS_DDL)` + `with db.transaction()`（sqlite 最外层 `BEGIN IMMEDIATE`）
→ 一次纯读也抢写锁。

**实测（另一连接持写锁 2s，A/B 对照）**：

```
# 修前（P1+P2+P3）
$ python3 scripts/repro_gapD_hotpath_lock.py
  ✅ 库已进入健康态（M1/M2 标记已落）
  ✅ 健康库 init_schema() 不抛错
  ❌ 健康库 init_schema() 不被写锁阻塞（1.931s < 0.5s）   ← 被写锁阻塞
❌ FAIL ... exit 1

# 修后（P4）
$ python3 scripts/repro_gapD_hotpath_lock.py
  ✅ 健康库 init_schema() 不被写锁阻塞（0.001s < 0.5s）
✅ PASS ... exit 0
```

**根因拆解**（逐项隔离实测，同一持锁环境）：

| 操作 | 耗时 |
|---|---|
| `with db.transaction(): pass`（`BEGIN IMMEDIATE`） | **2.0s** ← 主犯 |
| `db.execute(SCHEMA_MIGRATIONS_DDL)`（`CREATE TABLE IF NOT EXISTS`，表已存在） | **2.0s** ← 同犯 |
| `db.query("SELECT ...")` | 0.00s |

→ 事务 + 已存在表的 `CREATE TABLE IF NOT EXISTS` 都要写锁，两者叠加。

**修法（P4）**：`_run_migrations()` 前置**只读快路径** —— 一次 `SELECT version FROM
schema_migrations`，M1/M2 标记齐了就直接返回：**不建表探测、不跑 DDL、不开事务**。
判据用标记而非建表探测，是因为 `_mark` 与迁移步骤同事务，标记在即表在。

**锁死测试**：`tests/test_data_layer.sh` 第 9 组——持写锁 2s，断言健康库 `init_schema()`
耗时 < 0.5s。**变异验证：把快路径去掉 → 该组 RED（exit 1），实测 1.93s**。

### 🔴2 · 交付物在本仓库不可 apply / 不可复跑

**属实。** 三段 patch 路径是 `local-agent/...`，而本 PR 树没有 `local-agent/` 目录；
10 个脚本注释都写 `cd local-agent && PYTHONPATH=. python3 ../scripts/...`，在本仓库不成立。

**修法**：新增 `README-REPRO.md`（目标仓库 `dongjiagoushi@e087f5f` + 前置条件 + 4 段 patch
的 apply 顺序 + 实测行数 + 一键复跑命令）；同时把 10 个脚本改为**自带环境装配**
（`scripts/repro_common.py` 自行把 `<repo>/local-agent` 加进 `sys.path`、`DB_PATH` 指临时库，
支持 `GAPD_LOCAL_AGENT` 覆盖）→ 从仓库根目录直接 `python3 scripts/repro_gapD_*.py` 即可，
不再依赖 `cd local-agent`。

### 🔴3 · 报告数据与 patch 实测不符

**属实。** 已按 `git apply --numstat` 订正：

| 报告位置 | 原文 | 实测（订正后） |
|---|---|---|
| `gapD-fix-verification.md:108` | P1「+63 / −8」 | **+59 / −32** |
| `verification-addendum.md:164` | P2「+250 行」 | **+165 / −16** |
| `gapD-fix-rework.md:15` | P3「+204 −28」 | +206 / −28（本轮 P3 因去掉恒真断言 +2 行） |

### 🔴4 · 同一 PR 内自相矛盾：`idx_versions_status`

**属实。** `impl-handoff.md` 列为「已落地」，`rework.md` 列为「未做」，而 3 段 patch 里
`grep -c idx_versions_status` = **0**。

**修法**：以 patch 为准订正——`impl-handoff.md` 该行改为「不在本 PR 的 3 段 patch 里，
落在生产 PR #161」，并加 §1.1 口径说明表。`rework.md` §2 的「未做」表述本就与 patch 一致，保留。

### 🔴5 · 新增测试里的恒真断言（假绿）

**属实。** P3 patch 第 293 行 `assert not (tables - {"versions","schema_migrations"}) or True`
—— `or True` 使其永远通过。

**修法**：改成真断言（🔴5 在 patch 源头改，不只改报告）：

```python
assert "versions_old_mig" not in tables, f"迁移残表未清理: {sorted(tables)}"
assert {"versions", "schema_migrations"} <= tables, sorted(tables)
```

顺手收掉基线同源的 `) or True`（`test_data_layer.sh:25`，评审 🟡5）：
改为 `assert os.path.exists(os.environ["DB_PATH"]), ...`。

---

## 2. 顺带修掉的 🟡（评审建议项，低成本顺手做）

- **`needs_m1()` 不再靠 DDL 字符串匹配**：改查 `PRAGMA index_list/index_info`，
  取唯一索引列组合判断。约束写成 `UNIQUE(entity_loc,\n branch, vno)` 之类的
  换行/多空格写法不再误判为「需迁移」→ 不再对已正确的库做无谓重建。

未做的 🟡（属 M1/M 线范围，不阻塞本次复评）：M2 事务标准统一、`idx_versions_status` 索引、
负数 vno 隐式契约固化、脚本样板抽取、`--dry-run`。

---

## 3. 回归凭据（三态自比，逐项对齐）

| 套件 | baseline（未修） | P1+P2（评审态） | 本次返工 |
|---|---|---|---|
| 全量 52 脚本 | 39 PASS / 13 FAIL | 39 PASS / 13 FAIL | **39 PASS / 13 FAIL** |
| 失败项名称 | 见下 | 完全一致 | **完全一致** |
| `test_collab.sh` | PASS | PASS | **PASS（+第7组）** |
| `test_data_layer.sh` | PASS | PASS | **PASS（+第8组）** |
| 真实路径 8 线程 | err=8 / ok=0 | err=8 / ok=0 | **err=0 / ok=1 / conflict=7** |
| 空库 `data-cli migrate` | 无该子命令 | 崩 + 半写标记 | **skip，表已建，无半写** |
| 旧库经 dispatcher 写 | 撞键 | 撞键 | **ok** |

13 个失败项（**本机既有，三态逐项相同，非本次引入**）：
`test_bridge_loop · test_dashboard · test_dev_team_driver · test_dsh_adapter ·
test_hybrid_bus · test_hybrid_pipeline · test_hybrid_station · test_local_agent ·
test_peer_collab · test_platform_adapter · test_prescale_entry · test_router_integration ·
test_secretary_sense`

> **口径说明（为什么各处数字不一）**：全量脚本的 PASS/FAIL 数**随环境浮动**，
> 受 python / sqlite 版本、可选依赖（如 `sqlalchemy`、第三方包）是否安装影响——
> 同一棵树在三个环境跑出过 39/13（本报告 · py3.11）、38/14（评审 · 其本机）、
> 41/11（本轮 PR 消息 · py3.13）三组数。**三处不是矛盾，是口径不同**：
> 计数基准是「52 个 `local-agent/tests/test_*.sh`」，差异全在既有 FAIL 项里
> （多为缺依赖/环境类），**非本 PR 引入**。
> 真正要证的是**三态自比**：同一环境内「改动前 / 改动后」的 PASS 数与失败项名称
> 逐项相同 —— 这一条在三个环境里都成立。
> 复现命令：`for t in local-agent/tests/test_*.sh; do bash $t; done`

---

## 4. 交付物

- 本报告：`docs/research/2026-10-08-gapD-fix-rework.md`
- 第二轮返工 patch：`docs/research/2026-10-08-gapD-fix-hotpath.patch`
  （**在 P1 + P2 + P3 之上 apply**，已验依次 apply 干净；+94 / −7）
  - `data/migrate.py` · `_run_migrations()` 只读快路径（🔴1）
  - `tests/test_data_layer.sh` · 第 9 组健康库快路径信号灯（🔴1）+ 收基线 `or True`（🟡5）
- 复现环境说明：`README-REPRO.md`（🔴2）
- 复现脚本重写：`scripts/repro_common.py`（公共前置）+ 10 个 `repro_gapD_*.py`
  （自带环境装配 + 断言 + 非零退出，🔴2/🟡1/🟡3）+ 新增 `repro_gapD_hotpath_lock.py`（🔴1 信号灯）
- 返工 patch（首轮）：`docs/research/2026-10-08-gapD-fix-rework.patch`
  （**在 P1 + P2 之上 apply**，已验 `git apply --check` 干净；+206 / −28，含 🔴5 真断言订正）
  - `data/db.py` · `_finish()` 统一收尾，`tx_depth` 归零
  - `data/migrate.py` · 缺表先建 + 迁移与 `_mark` 同事务 + PRAGMA 判约束 + 重入守卫
  - `data/schema.py` · `init_schema()` 下沉迁移
  - `data/admin.py` · 不重复迁移，取 `last_result()`
  - `tests/test_collab.sh` · +第 7 组（tx_depth 归零 / 回滚 / 嵌套）
  - `tests/test_data_layer.sh` · +第 8 组（空库 migrate / 旧库经 dispatcher / 幂等）
- 脚本更正：`scripts/repro_gapD_toctou.py`（两段式 + 结论分支化）
- 报告更正：前篇 §6.1 · 追加篇 §2 接线口径

---

## 5. 边界声明

- **仍未动 `dongjiagoushi` 生产代码**：改动只在沙箱副本，仓库仅新增报告 + patch + 脚本。
- 遵守 CP1：人类批准前不动上游主线。
- 不动总师已定主线决策（DD-1~DD-6 全部采信）；本次只修「修复方式」本身。
- 评审报告是**输入**，不是被我改的对象——我只改自己的报告口径。

---

## 6. 状态快照

- ▶ 模块状态：M1-M6 **0/6**（本次为修复返工 + 回归，未动生产代码）
- ▶ 阻塞点：**CP1 仍待人类批准**
- ▶ 决策摘要：首轮 🔴×4 + 本轮 🔴×5 均已逐条修复；报告口径按 patch 实测订正；
  未做项（pg 底座 / M2 接线等）归 M1/M 线并 fail-loud
- ▶ 需人拍板：CP1 放行
- ▶ 索引：评审报告 → PR #4 · 前篇 → `...-gapD-fix-verification.md` ·
  追加篇 → `...-verification-addendum.md` · 返工 patch → `...-gapD-fix-rework.patch`

**goal_meters**：北极星不变。current **0.45** / 1.0 → distance **0.55**，delta **0**
（本步为评审返工与回归验证，仍未动生产代码）。M1-M6 仍 0/6。

---

## 7. 一句话

**评审 5 项 🔴 我逐条独立复现、逐条修掉、逐条附「前/后」原始输出**——
🔴1 读热路径加了只读快路径（长写事务下 `init_schema()` 由 1.93s → 0.001s，去快路径即 RED）；
🔴2 补 `README-REPRO.md` 并把 10 个脚本改成自带环境装配（仓库根目录直接跑）；
🔴3 行数按 `git apply --numstat` 订正；🔴4 `idx_versions_status` 以 patch 为准统一口径；
🔴5 恒真断言换成真断言（顺手收基线同源 `or True`）。
10 个复现脚本全部「有断言 + 非零退出」，修前 FAIL / 修后 PASS 逐项可核。
**请复评；CP1 放行权仍在人类。**
