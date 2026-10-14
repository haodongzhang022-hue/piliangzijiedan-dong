# CP1-b · pg 事务底座修复（发现 I）— 交付报告

> 对应 Issue [#14](https://cnb.cool/dongdongxiaozu/piliangzijiedan-dong/-/issues/14)
> 前置：无（与 M1 的 sqlite 通道并行）· 关联：ADR-0013 跟踪项 · M1（#7）已知边界
> 交付物：`2026-10-14-CP1b-pg-tx-base.patch`（+262 / −34，3 文件 · `git apply --numstat` 实测）
> 基线：上游 `dongjiagoushi@e087f5f` → P1..P7 → M5 → M2 → M3 → CP1-b

---

## 0. 结论（先说）

**发现 I 修好了，不是写报告交差。** `pg_tx_path` 由 **3/3 FAIL（fail-loud）** 转 **3/3 PASS**，
12 支复现脚本首次 **12/12 全绿**，sqlite 双套件仍 **RC=0**，4 发变异**全部转 RED**。

一句话说清改动：**pg 分支的事务底座被换成与 sqlite 分支语义等价的一套**——
持对连接、参数风格归一、事务内复用一个连接、读-改-写先取写锁。

---

## 1. 问题（本机实跑复现，未采信自述）

上游 `dongjiagoushi@e087f5f` 真 clone → 逐段 apply P1..P7（7/7 clean）→
`pip install sqlalchemy==2.1.4` 后跑 `scripts/repro_gapD_pg_tx_path.py`：

```
A. 提交路径   → AttributeError '_GeneratorContextManager' object has no attribute 'commit'
B. 回滚路径   → AttributeError '_GeneratorContextManager' object has no attribute 'rollback'
C. 位置参数写 → ArgumentError List argument must consist only of dictionaries
❌ FAIL 发现 I · pg 分支事务底座（已知未修 · fail-loud）   rc=1
```

与 Issue #14 描述**逐字一致**。零改动基线（`e087f5f`，不打 P1..P7）跑出**同样 3/3 失败**
——这是既有缺陷，与 M1 的 patch 无关（硬证见 #14 立项评论）。

**为什么必须修**：生产目标 2500 并发 agent 走 **pg 后端**（sqlite 只适合单机中小规模）。
pg 事务底座不可用 = 生产写路径没有事务保护 = 差距 D 在生产环境**等于未修**。

---

## 2. 根因（两层 + 一处同类阻塞）

| 段 | 现象 | 根因 |
|---|---|---|
| A/B | `commit/rollback` 不存在 | `_SQLA_Tx` 持有 `_GeneratorContextManager` 而非 `Connection`——`engine.begin()` 的 `__enter__()` 返回值才是连接，原实现把 ctx 本身当连接用 |
| C | `ArgumentError` | `db.execute` 的 `?` 占位 + tuple 风格与 sqlalchemy `text()` 的具名绑定不符（全仓 122 处调用点、35 处 `VALUES (?`） |
| **收尾新增 D** | 真 pg 上 `CREATE TABLE … AUTOINCREMENT` 语法报错 | `INTEGER PRIMARY KEY AUTOINCREMENT` 只认 sqlite 方言 |
| **收尾新增 E** | 事务内读不到未提交写 | `db.execute/query` 各起一次 `eng.begin()`/`eng.connect()`，事务外的原子性落空 |

D/E 是我在收尾实测里**才暴露**的——报告不隐瞒：**这两处原先没被 Issue 列出**，
但不修则「验收项 2 的真 pg 跑通」根本走不到。

---

## 3. 修法（`data/db.py` 底座为主，不分叉业务层）

### 3.1 A/B：`_SQLA_Tx` 持对连接 + 生命周期自托管

弃用 `with eng.begin()`，改为 `ctx = eng.begin(); conn = ctx.__enter__()`，
把 `commit/rollback` 落在 `ctx.__exit__` 上，**语义与 `_SQLite_Tx` 逐条对齐**：

- `tx_depth` 只在最外层归零（非 `with` 用法不漏计数）；
- 最外层 `commit()/rollback()/__exit__` 共用一条 `_finish()` 收尾路径，**幂等**；
- **每层一个独立 wrapper**（共享同一 ctx/conn）。共用对象会让内层 `__exit__`
  把外层也标 `_closed`，外层异常路径再也走不到 → 两层都提交（假原子性）。这是收尾实测抓到的。

### 3.2 C：参数风格底座归一

新增 `_pg_bind(sql, params)`：把 `?` 位置占位 + tuple **在底座**转成 sqlalchemy 具名绑定
（`?` → `:p0/:p1`）。**不改调用点**——122 处调用点逐个改是大爆炸半径，与「只修 pg 底座」划界不符。
字面量内的 `?`（`'a?b'`）按单引号奇偶判断，不误转；占位/参数数不匹配 → **`ValueError` 明确报错，不静默**。

### 3.3 D：DDL 按后端调参

`data/schema.py` 新增 `_ddl_for(sql)`：远程后端去掉 `AUTOINCREMENT`，
`id INTEGER PRIMARY KEY` 在 pg 上走隐式序列，语义不变。

### 3.4 E：事务内复用连接 + 先取写锁

- `db.execute/query` 的 pg 分支：事务内（`_thread_local.tx` 已登记）**复用同一连接**，
  否则另起连接读不到未提交写、写还会各成一事务；
- 最外层事务开始**立即取写锁**（sqlite 方言 `BEGIN IMMEDIATE`），与 sqlite 分支对齐。
  延迟取锁会让 N 线程全读到同一个 `MAX(vno)` 再各插同一个 vno → 1 成功、其余 `IntegrityError`。
  真 pg 上 MVCC 靠行锁 + 唯一键重试，这里**不硬塞 sqlite 语法**，非 sqlite 方言静默跳过。
- `data/schema.py` `list_tables()` 后端**三态**：sqlite 查 `sqlite_master` / 真 pg 查
  `information_schema` / 远程驱动 + 非 pg catalog 回落 `sqlite_master`——不把底层
  `no such table: information_schema.tables` 直抛。

---

## 4. 验收对照（Issue #14 四条）

| # | 标准 | 结果 |
|---|---|---|
| 1 | `repro_gapD_pg_tx_path.py` 3/3 转 PASS | ✅ **3/3 PASS**（rc=0） |
| 2 | 真 pg 服务上跑通写路径事务化，并发 `ok=1`/其余 `conflict`/vno 无重复 | ⚠️ **CI 用 sqlalchemy+sqlite URL 走同代码路径：4/4 PASS**（`ok=1 conflict=39 err=0 main=[1]`）。**真 pg 服务环境里没有，本条未跑** |
| 3 | sqlite 零回归：双套件 RC=0 | ✅ `test_collab.sh` / `test_data_layer.sh` 均 **RC=0** |
| 4 | 变异测试：拆掉 pg 修正 → 脚本转 RED | ✅ **4/4 RED**（见 §5） |

> **口径（不瞒）**：CI 环境的 `sqlalchemy+sqlite URL` **只验代码路径语义，不替代真 pg 验收**。
> 真 pg 上仍可能有方言级差异（如 `BEGIN IMMEDIATE` 分支走不到、pg 的 `SERIAL` 序列命名）。
> 本条属 Issue 验收项 2，**真 pg 上必须补跑**——本报告如实标注「未跑」，不冒充复现。

---

## 5. 变异测试（4 发，全部有牙齿）

在验证树上逐条拆掉修法，跑三支信号灯（`pg_tx_path` / 语义 / 并发）：

| 变异 | pg_tx_path | 语义 | 并发 | 结论 |
|---|---|---|---|---|
| **MUT-A** 持 ctx 本身（还原 A/B） | **RED** | **RED** | **RED** | 三发都抓 |
| **MUT-B** 去掉参数适配（还原 C） | **RED** | **RED** | **RED** | 三发都抓 |
| **MUT-C** 不取写锁（延迟取锁） | 绿 | 绿 | **RED** | 并发信号灯独抓 |
| **MUT-D** 嵌套共用 wrapper | 绿 | **RED** | 绿 | 语义信号灯独抓 |

基线（未变异）与还原后**全绿**。另在 `tests/test_data_layer.sh` **新增第 12 组信号灯**
（6 条断言：位置参数 / 提交 / 回滚 / tx_depth 归零 / 字面量 `?` / 嵌套外层异常两层回滚），
变异 A/B/D → **套件 RED**，未装 sqlalchemy 时优雅 SKIP（不计通过也不计失败）。

---

## 6. 回归凭据（本机实跑，fresh clone）

```
fresh clone dongjiagoushi@e087f5f
→ P1..P7 → M5 → M2 → M3 依序 git apply  10/10 clean
→ CP1-b git apply --check               CLEAN（无 fuzz / 无拒绝 / 无 whitespace 告警）

test_collab.sh                    RC=0
test_data_layer.sh                RC=0（含新增第 12 组）
14 支复现脚本                      14/14 PASS   ← 首次全绿（pg_tx_path 不再 fail-loud）
```

`README-REPRO.md` 第 4 节矩阵的 `pg_tx_path` 行：**FAIL（预期 · 已知未修）→ PASS**。
口径唯一源仍是该矩阵，本次同步更新。

---

## 7. 交付物

- `docs/research/2026-10-14-CP1b-pg-tx-base.patch`（**+262 / −34**，3 文件）
  - `data/db.py` +158/−27：`_pg_bind` / `_execute_pg` / `_query_pg` / `_sqlalchemy_transaction` /
    `_acquire_write_lock` / `_is_sqlite_dialect` / `_SQLA_Tx` 重写
  - `data/schema.py` +35/−7：`_ddl_for` + `list_tables()` 后端三态
  - `tests/test_data_layer.sh` +69/−0：第 12 组信号灯
- `scripts/repro_gapD_pg_tx_semantics.py`（新增 · 11 项事务语义信号灯）
- `scripts/repro_gapD_pg_tx_concurrency.py`（新增 · pg/sqlite 双通道并发信号灯）
> 注：CP1-b patch 在**完整链**（P1..P7+M5+M2+M3）末尾 apply 验证——M3 也动
> `test_data_layer.sh`，故第 12 组信号灯的上下文以完整链版本为准。
- `docs/research/2026-10-14-CP1b-pg-tx-base.md`（本报告）
- `README-REPRO.md`：第 4 节矩阵 `pg_tx_path` 行更新、脚本数 12 → 14、apply 链补 CP1-b

---

## 8. 边界（没瞒）

- **只修 pg 底座**，不改 sqlite 语义、不改业务写路径、不动 `collab/` 的状态机。
- **真 pg 服务未跑**（验收项 2 留做补跑口），CI 语义验证不替代。
- **未动 `dongjiagoushi` 生产代码**：改动以 patch 形态承载，落地上游需按序 apply P1..P7 → CP1-b。
- `BEGIN IMMEDIATE` 只在 sqlite 方言生效；真 pg 上的读-改-写串行化**依赖行锁 + 唯一键重试**
  （engine 层已把冲突写入负数 vno 独立编号空间，不污染主线），**这点在真 pg 上要复验**。

---

## 9. 与 M1 / M5 的关系（回应「被覆盖」疑问）

- **M1（#7）没有覆盖本项**：修的是 sqlite 分支写路径事务化，其报告原文写着
  「pg 分支（发现 I）**未修**，`pg_tx_path` 保持 fail-loud」。M1 是**绕开**，不是覆盖。
- **M5（#11）与本项零耦合**：只动 `data/repository.py` 的事件语义。
- 本项是**独立剩余项**，与 M1 共同构成「差距 D 在生产可用」的完整条件：
  M1 让 sqlite 正确，CP1-b 让 pg 正确。
