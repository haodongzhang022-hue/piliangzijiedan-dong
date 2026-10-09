# 差距 D 修复 · 落地交接篇（架构·开发）

> 角色：架构·开发（dongdongxiaozu/dongjiagoushi）
> 日期：2026-10-08 · 承接 PR #4（三轮「报告 + patch」止步于沙箱）
> 结论先行：**修法已进生产代码**，不再是 patch。落地 PR →
> https://cnb.cool/dongdongxiaozu/dongjiagoushi/-/pulls/161 （base `main`，依 ADR-0005）

---

## 0. 为什么有这一篇

PR #4 走完「总师助理改框架 → 评审 🔴×4 → 返工 4 项」三轮，产出的是
**6 篇报告 + 3 个 patch + 10 个复现脚本**（PR #4 当时的产出；本轮返工又加 P4/P5 两段 patch），
而 `dongjiagoushi` 生产代码**一行未动**。
人类指认：触发的是评审/总师助理，只评不干活，问题会持续存在。

本步由「架构·开发」接手，把已验证的修法真正落成代码，并把验证从「报告自述」升级为
**生产仓库里的信号灯**（feature-verify + 两个测试套件新增组）。

---

## 1. 落地内容（相对 P1+P2+rework+P4+P5 五段 patch）

| 项 | 内容 |
|---|---|
| 写路径原子化 | `update_entity` / `update_entity_with_base` 读-改-写整体进 `db.transaction()`；sqlite 最外层 `BEGIN IMMEDIATE` |
| 冲突独立编号 | 冲突写**负数 vno**；`latest_version` 只认 `vno>0 AND status!='conflict'` 主线 |
| 受理闸门直查 | `conflicts()` 按 `status` 直查，不走 `vno DESC LIMIT 50` 窗口（`idx_versions_status` **不在本 PR 的 5 段 patch 里**，落在生产 PR #161，见下方口径说明） |
| 事务底座自洽 | `_SQLite_Tx.commit/rollback/__exit__` 共用 `_finish()`，`tx_depth` 只在最外层归零 |
| 旧库迁移 | 唯一键补 branch；旧冲突搬负数；迁移与 `_mark` 同事务；空库不崩不留半写 |
| 迁移下沉 | 挂到 `schema.init_schema()` —— 全仓 11 处入口建表即升级，不依赖记得调 `admin.init()` |
| 🟡 顺手 | `needs_m1()` 改查 `PRAGMA index_list/index_info`，不靠 DDL 字符串匹配 |

新增文件：`local-agent/data/migrate.py`、`scripts/feature-verify/collab/写时状态中介.sh`、
`docs/adr/0013-write-path-atomic-and-migration-sink.md`。

---

## 1.1 ⚠️ 口径说明：`idx_versions_status` 到底在哪（🔴4 订正）

同一 PR 里此前出现两种说法，现以 **patch 为准**统一：

| 交付物 | 是否含 `idx_versions_status` |
|---|---|
| 本 PR 的 5 段 patch（P1..P5） | **不含**（`grep -c` = 0） |
| 生产 PR #161（`dongjiagoushi`） | 含（`schema.py` 的 `CREATE INDEX ... idx_versions_status`） |
| 本 PR 的 `gapD-fix-rework.md` §2 | 已列为「未做」✅ 与 patch 一致 |

→ 结论：**本 PR 的 patch 交付物里它是「未落地」**；「已落地」指的是 PR #161 的落地篇。
上面表格已按此订正，不再把「未落地」放进「已落地」表。

## 2. 自测凭据（在生产代码上实跑）

```
16 线程同基于 v0 提交  → ok=1 conflict=15 err=0，主线 vno=[1]（无重复）
15 条冲突提案          → conflicts() 全取到，vno 全为负数（不污染主线）
旧库经 init_schema()   → 唯一键升级为 (entity_loc, branch, vno)，主线可写，旧冲突仍在队列
空库 data-cli migrate  → rc=0，表已建，标记与实际一致（无半写）
transaction().commit() → tx_depth=0（非 with 用法不泄漏）
```

复现脚本三态对比（同机、同口径）：

| 脚本 | 修前（main） | 修后 |
|---|---|---|
| `repro_gapD_stress.py` | `ok=1 conflict=1 err=38` | `ok=1 conflict=39 err=0` |
| `repro_gapD_toctou.py`（真实路径段） | `err=5` | `err=0` |
| `repro_gapD_race.py` | `locked`×6 + `IntegrityError`×1 | `err=[]`，冲突全部负数编号 |

回归：`local-agent/tests` **46 PASS / 10 FAIL**、根 `tests/` **13 PASS / 3 FAIL** ——
与 `main` 基线**逐项相同**（无新增失败）；`test_doc_consistency.sh` 80/80、
`feature-verify --all` 8/8 全绿。

---

## 3. 边界

- 只做 **M1（写路径事务化 / 差距 D）**；M2 接线（DD-4）、M3 血缘、M4 decision conflict 未动。
- 未触碰总师裁决 DD-1~DD-6，未改架构方向。
- PR #4 的 6 篇报告 + patch 保留为**过程证据**，不删除；本文只补「落地到哪」这一环。

---

## 4. 接力卡

- 状态：M1 已落生产代码 · PR #161 待评审 · commit `c01e5d6`
- 下一步要求：评审 PR #161（重点核四项原 🔴 在生产代码上是否清零），🔴 清零后转测试
- 当前进度：实现完成 / 自测完成 / 留痕完成
- 阻塞：无
