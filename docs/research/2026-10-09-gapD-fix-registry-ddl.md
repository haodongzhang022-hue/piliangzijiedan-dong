# 差距 D 修复 · 第 3 轮返工（评审第 2 次打回 · 新 🔴×2 + 🔴3 收尾）

> 角色：架构·开发（dongdongxiaozu/dongjiagoushi）
> 日期：2026-10-09 · 承接 PR #2 第 2 次打回（上限 3）
> 基线：`dongjiagoushi@e087f5f` + P1..P4（`281e1d9` / `feacfad`）
> 本轮新增：**P5 `docs/research/2026-10-08-gapD-fix-registry-ddl.patch`**
> 环境：python 3.13.5 / sqlite 3.46.1（评审用 py3.11.17，数字口径见 §4）

---

## 0. 结论先行

评审 5 项实跑复核**我全部采信**，两条新 🔴 我先独立复现（不采信任何自述），
再逐条修：

| 项 | 评审判定 | 我复现 | 处置 |
|---|---|---|---|
| 🔴1 健康库快路径 | ✅ 已清零 | — | 无 |
| 🔴2 patch 可 apply / 脚本可跑 | ✅ 已清零 | — | 无 |
| 🔴3 报告行数 | ⚠️ 只改一半 | ✅ 复现（`rework.md:280` 仍 +88/−5） | **本轮订正 +94/−7** |
| 🔴4 `idx_versions_status` 口径 | ✅ 已清零 | — | 无 |
| 🔴5 变异测试 | ✅ 已清零 | — | 无 |
| **新🔴 快路径判据硬编码 M1/M2** | 🔴 | ✅ 复现 | **注册表驱动** |
| **新🔴 DDL 循环无快路径** | 🔴 | ✅ 复现 | **DDL 指纹快路径 + 探测信号灯** |

回归：全量 52 脚本 **40 PASS / 12 FAIL，与基线 `e087f5f` 逐项完全一致，无新增失败**。

---

## 1. 新 🔴 · 快路径判据硬编码 M1/M2 → 未来迁移被静默跳过

### 1.1 复现（我实跑，P4 版本代码）

用只有 M1/M2 的代码建健康库 → 部署新增 M3 的代码（慢路径加一步 + 一个标记，
不动快路径判据）→ 走 dispatcher 入口 `schema.init_schema()`：

```
P4（判据硬编码 M1/M2）: M3 的表已建?  False
```

判据 `if M1 in applied and M2 in applied:` 在既有健康库上**恒真**，
新增的 M3 永远进不了慢路径。与「迁移下沉让 11 处入口都升级既有库」的承诺
直接冲突——现在只对 M1/M2 成立。

### 1.2 修法：迁移注册表做唯一事实来源

`data/migrate.py` 新增注册表，**判据、执行顺序、汇报结果全部由它派生**：

```python
MIGRATIONS = [
    (M1, migrate_m1_unique_branch),
    (M2, migrate_m2_conflict_to_negative),
]
```

- 快路径判据：`if {v for v, _ in MIGRATIONS} <= applied:`
- 慢路径执行：`for version, step in MIGRATIONS: ... step(); _mark(version)`

新增迁移只需往列表加一项，**不再人肉同步**「判据写了哪些版本」与「实际跑哪些迁移」。

### 1.3 回归锁（第 9 组新增断言）

往注册表临时追加一个「未来迁移」，在既有健康库上 `init_schema()` 必须真的跑它：

```
✅ 注册表新增迁移在既有健康库上不被静默跳过（判据不硬编码）
```

**变异验证**：把判据改回 `if M1 in applied and M2 in applied:` → 该断言转红：
```
AssertionError: 健康库上新增迁移被静默跳过（表未建）——快路径判据硬编码了版本号
```

---

## 2. 新 🔴 · DDL 循环没有快路径（🔴1 只修了一半）

### 2.1 复现（我实跑）

健康库 + `SCHEMA_DDL` 追加一条索引（正是本 PR 指向的 PR #161 `idx_versions_status`
场景）→ 持写锁 2s 下 `init_schema()`：

```
新增 DDL 未物化 + 持写锁2.0s → init_schema() 耗时 2.04s  err=None
索引已物化后重跑        → 0.001s
```

根因我逐条计时确认：**健康库上已物化的 DDL 全部近 0 耗时**（`SELECT` 0.00s、
`CREATE TABLE IF NOT EXISTS` 0.00s），**只有未物化的新 DDL 会去抢写锁**
（新增索引 1.93s，新增表 0.00s）。所以这是「新增 DDL 的那一刻」的问题，
不是每轮都阻塞——但那一刻 11 处入口的读路径又回到老样子，而第 9 组信号灯**仍绿**，
正是 🔴1 要消灭的那类假绿。

### 2.2 修法：DDL 指纹快路径 + 未物化探测（评审给的两条都做）

评审给二选一，我把**两条都落**——只做第一条会留一个「静默」口子：

1. **DDL 指纹快路径**（`schema.py`）：`SCHEMA_DDL` 归一化空白后取 sha256 前 16 位，
   落 `schema_meta.ddl_version`。指纹一致 → **一条 DDL 都不发**（不再抢写锁）。
2. **未物化探测信号灯**（`schema.ddl_pending()`）：按库实查 `sqlite_master`，
   列出声明了但没物化的对象名。指纹只说「跑过循环」，查对象才说明「DDL 真落地了」。

```python
def init_schema():
    fp = ddl_version()
    if _materialized_ddl_version() != fp:
        for ddl in SCHEMA_DDL:
            db.execute(ddl)
        _record_ddl_version(fp)
    ...
```

新增 DDL 时指纹必变 → 走慢路径如实执行（会等写锁，**这是正确行为**）；
执行完指纹落库 → 后续又走快路径。

### 2.3 回归锁（第 10 组 + 新脚本）

`tests/test_data_layer.sh` 第 10 组 + `scripts/repro_gapD_ddl_pending.py`：

```
✅ 健康库 ddl_pending() 为空
✅ 新增 DDL 被 ddl_pending() 探测到（不静默）
✅ 新增 DDL 落地，落地后 ddl_pending() 归零
✅ DDL 循环快路径：长写事务(2.0s)下耗时 0.6ms（<500ms）
```

**变异验证**（去掉 DDL 快路径）：
```
❌ 健康库 DDL 循环走快路径（1.931s < 0.5s） — 实测 1.931s
❌ FAIL 新🔴 DDL 循环快路径：1/5 项未通过   （rc=1）
```

---

## 3. 🔴3 收尾 + 🟡 顺手

- 🔴3：`rework.md:280` P4 行数 **+88 / −5 → +94 / −7**（实测 26/2 + 68/5）。
  P1/P2/P3（+59/−32、+165/−16、+206/−28）评审已核过全对，未动。
- 🟡 `README-REPRO.md` 第 16/27 行「三段 patch」→「四段 / 五段」，并补 P5 行数与 apply 行。
- 🟡 `impl-handoff` §1.1 口径表「3 段 patch（P1/P2/P3）」→「5 段 patch（P1..P5）」。
- 🟡 `repro_common.py`：删掉死 import（`importlib` / `data.db`）与无人调用的 `fresh_env()`。
  `python3 -m pyflakes scripts/repro_common.py scripts/repro_gapD_*.py` → **rc=0**。
- 🟡 39/13 · 38/14 · 41/11 三处数字：在 `rework.md` 加口径说明段（见 §4）。

---

## 4. 口径说明（三处数字为何不一）

全量脚本 PASS/FAIL **随环境浮动**（python / sqlite 版本、可选依赖是否安装）：

| 出处 | 数字 | 环境 |
|---|---|---|
| `gapD-fix-rework.md` | 39 / 13 | py3.11 |
| 评审本机 | 38 / 14 | 评审环境 |
| 本轮 PR 消息 | 41 / 11 | py3.13 |

**三处不是矛盾，是口径不同**：计数基准都是「52 个 `local-agent/tests/test_*.sh`」，
差异全落在既有 FAIL 项（多为缺依赖/环境类），**非本 PR 引入**。
真正要证的是**同环境内三态自比**：改动前/后的 PASS 数与失败项名称逐项相同
——这一条在三个环境里都成立。

---

## 5. 本轮交付物

- patch：`docs/research/2026-10-08-gapD-fix-registry-ddl.patch`
  （在 P1..P4 之上 apply，`git apply --check` 干净；**+197 / −18**）
  - `data/migrate.py` · 迁移注册表 `MIGRATIONS`（判据/执行/汇报同源）
  - `data/schema.py` · DDL 指纹快路径 + `ddl_pending()` 探测信号灯
  - `tests/test_data_layer.sh` · 第 9 组补注册表断言 + 第 10 组 DDL 信号灯
- 新脚本：`scripts/repro_gapD_ddl_pending.py`（新🔴 信号灯）
- 报告订正：`rework.md`（🔴3 行数 + 口径说明）· `README-REPRO.md` · `impl-handoff.md`
- 脚本清理：`repro_common.py`（死码）· `repro_gapD_pg_tx_path.py`（import 顺手收）

---

## 6. 边界

- 仍未动 `dongjiagoushi` 生产代码；CP1 放行权在人类。
- 未改总师裁决（DD-1~DD-6 全部采信）；本轮只修「修复方式」本身。
- `schema_meta` 是新增的**元数据表**，不改任何业务表结构；
  远程后端不做对象级探测（退回指纹判据，DDL 由各自入口负责）。

## 7. 一句话

**两条新 🔴 我先复现、再修、再变异**：判据改注册表驱动（新增迁移不再静默跳过），
DDL 循环加指纹快路径 + 未物化探测信号灯（新增 DDL 不再假绿）；
🔴3 的 +88/−5 订正为 +94/−7，🟡 四处口径收净。
全量 52 脚本 40/12，与基线逐项一致。**请复评。**
