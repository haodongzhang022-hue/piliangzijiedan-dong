# 分支收束审计：为什么「看着像丢了很多」其实是视觉错觉

> 回答 Issue #29 的疑问。结论先行：**没有分支带 `main` 里不存在的内容，
> M1–M6 全部在 `main` 上，不是「被放弃」，是「分支没删」。**
>
> 结论不用记，自己跑：`bash scripts/audit_branch_convergence.sh`（退出码说了算）。
> 下面第 2、4 节的数字是**某一次实跑的存档**，标明时间点；分支数会变，判据不变。

---

## 1. 疑问从哪来

三个现象叠在一起，看着就像「开发白干了」：

| 你看到的 | 直觉解读 | 实际 |
|---|---|---|
| branch 列表里一堆 `auto/* feat/* fix/*` | 一堆没合的分支 | 分工载体，产物已入园 |
| PR 列表里 `state: closed` | 一大批被放弃 | merged 的 PR 也显示 closed |
| 本地代码「就 2 个文件夹、还 4 天前」 | 代码没动过 | 本地 worktree 停在上次 fetch 的点 |

**「分工当成了分支」这个判断，方向是对的，但结论反了。**
对的是：这些分支确实只是「一人一份产物」的临时载体，本该合完即删。
反的是：它们**不是没合进 main**，而是**合了、但分支一直没删**，
于是 `main` 看着「干净得像没干过活」。

---

## 2. 硬证据：逐分支、逐文件核对

判据不认 PR 的 `state`，只认字节，三条：

1. `git merge-base --is-ancestor <branch> main` —— 是否已在主干历史里
2. 分支上每个文件，`main` 里有没有同名文件（没有 = 真·残留）
3. 同名文件 blob sha 是否相同；不同则看 `main` 在分叉点之后有没有改过该文件
   —— 改过 = 主干较新、分支是旧稿；没改过 = 分支的修订没进主干，算残留

只做前两条会漏掉第 3 类：**分支没带新文件，但改了已有文件**。
本仓真发生过（`m5-event-contract` 曾 behind 5，却带着对
`2026-10-14-M5-event-contract.md` 的收尾修订，后来由 PR #31 才补进 `main`），
所以第 3 条是必需的，不是加法。

结果存档（某个时间点的一次实跑，当时 `main` @ `46e5d11`）：

```
主干：origin/main  @ 46e5d11 2026-10-14
分支来源：git ls-remote origin

✅ 已并入 main（祖先关系成立）—— 11 个
   auto/agent-collab-m5-event-sourcing    auto/m2-write-path-routing-45c9
   auto/agent-collab-research-3843        auto/m3-derived-from-lineage
   auto/m4-conflict-outcomes-549f        auto/m6-concurrent-vno-lock-c927
   chore/closeout-m1-issue-7             feat/cp1a-closeout-management
   feat/m1-cp1a-verification             fix/issue-24-doc-reconcile
   fix/issue-26-m3-commit-lineage

⚠️ 非祖先，但文件集与内容都是 main 的子集（无新内容，纯陈旧分支）—— 5 个
   auto/agent-collab-baseline-review   可安全删除
   auto/gapD-fix-verification          可安全删除
   auto/m5-event-contract              可安全删除
   feat/cp1b-pg-tx-base                可安全删除
   pr6-fix-verify                      可安全删除

❌ 带独有内容 —— 0 个
```

> 这张表是当时的一次实跑存档。分支是会被删的，`behind` 数也会变，
> 别拿它当基线核对，跑脚本看当场输出。

那 5 个「非祖先」的是怎么回事：它们当初的 PR base 指向**别的功能分支**
（比如 PR #4 base = `auto/agent-collab-research-3843`），
所以 commit 谱系上没并进 `main` 的血缘线。
但逐个 blob 比对后，**文件集是 `main` 的严格子集**——
同名文件要么字节相同，要么 `main` 版本更新。举例：

```
docs/research/2026-10-08-ADR-collab-core-ruling.md
  main   51aa5d7  16204 B
  分支   d315fd3   8453 B      ← main 是分支的 1.9 倍，分支是旧稿
```

`main` 版本多出的第 10 节是「CP1 放行记录」「M1-M6 全部已落地」，
**分支上还写着 `todo` / `0/6`**。陈旧的是分支，不是主干。

---

## 3. 那 M1–M6 到底在不在

在。用文件说，不用心情说。核对命令：

```bash
git ls-tree -r --name-only origin/main | wc -l          # 当时 = 53
git ls-tree -r --name-only origin/main docs/research | wc -l   # 当时 = 36
git ls-tree -r --name-only origin/main scripts | wc -l         # 当时 = 15
```

（`main` @ `5a7f864` 时的落点清单，文件数会随 PR 增减，以命令输出为准）

| 交付物 | main 里的落点 |
|---|---|
| M2 写路径改道 | `2026-10-13-M2-write-path-routing.md` + `.patch` |
| M3 血缘 derived_from | `2026-10-13-M3-derived-from-lineage.md` + `.patch` |
| M4 decision conflict | `2026-10-13-M4-decision-conflict.md` + `.patch` |
| M5 事件溯源 | `2026-10-11-M5-event-sourcing.md` + `.patch` |
| M5-A 事件契约 | `2026-10-14-M5-event-contract.md` + `.patch` |
| M6 并发 vno 锁 | `2026-10-14-M6-concurrent-vno-lock.md` + `.patch` |
| CP1-a 放行 | `2026-10-11-CP1-split-and-M1-cp1a-verification.md` |
| CP1-b pg 事务底座 | `2026-10-14-CP1b-pg-tx-base.md` + `.patch` |
| M1 收尾 | `2026-10-14-M1-closeout.md` |
| gapD P1–P7 | `2026-10-08/09-gapD-fix*.{md,patch}` 共 12 个 |

落地验证看 `README-REPRO.md`：14 段 patch 在 virgin clone
`dongjiagoushi@e087f5f` 上 `git apply` 全绿，两套套件跑通。

---

## 4. 真正该修的是什么

不是代码，是两件事：

**a. 陈旧分支该删。** 已并入的、以及纯陈旧（文件集与内容 ⊂ main）的，
都不再承载新内容，留着只会继续误导「看看像没干活」。
本仓是交付物仓，保留 `main` 一条线即可。

**b. 交付物缺索引。** 报告和 patch 都在 `docs/research/`，
但没有一张「M1..M6 ↔ PR ↔ 落点 ↔ 验证命令」的表，
所以一看到 `state: closed` 就以为全废。这就是本文档存在的理由。

---

## 5. 复跑

```bash
bash scripts/audit_branch_convergence.sh
# 退出码 0 = 主干无缺口；1 = 拿不到分支列表（环境问题，结论不可信）；2 = 有分支带独有内容
```

脚本自己会做 `git fetch origin "+refs/heads/*:refs/remotes/origin/*"`，
所以**不必先手动 fetch，也不必担心本机 ref 只 fetch 过 `main`**
—— 分支名单一律以 `git ls-remote` 的远端实况为准，
而不是「本机碰巧能看到的 ref」。这是让它可信的关键一步：
拿不到远端分支列表时脚本以退出码 1 失败，而不是输出「0 个分支，无缺口」假装通过。

同一时刻、同一远端跑，结论就一致；分支删掉或新增后结论会变，
这正是审计该有的样子 —— 认现状，不认存档数字。
