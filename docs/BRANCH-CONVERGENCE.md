# 分支收束审计：为什么「看着像丢了很多」其实是视觉错觉

> 回答 Issue #29 的疑问。
>
> **先读 §0（2026-10-26 追记）** —— 本文初版的结论「M1–M6 全部在 `main` 上」
> 只对了一半：在的是 `auto/agent-collab-research-3843`，不是仓库默认分支 `main`。
> 下面的“硬证据”判据没错，错在**只查了「分支有没有丢东西」，没查「东西到没到默认分支」**。
>
> 结论不用记，自己跑（两行，退出码说了算）：
>
> ```bash
> bash tests/test_branch_convergence.sh     # 5 组 24 条：默认分支落点 / 独有内容 / PR 合并真相（含 SKIP 口径，见 §0.1）
> bash scripts/audit_branch_convergence.sh  # 逐文件比对（本文 §2 的口径）
> ```
>
> 第 2、4 节的数字是**某一次实跑的存档**，标明时间点；分支数会变，判据不变。


---

## 0.5 2026-11-10 追记：**「读不到」不许长得像「丢了」**

`4.3` 的两档判定是「有独有内容 → 有开着的 PR 兜着吗？没有就是真丢了」。
第二问的数据来自 `cnb pulls list-pulls`，而它**读不到时返回空** ——
于是「不知道有没有在途 PR」被当成了「没有在途 PR」，
在途分支当场被报成丢件。

实测过一次，很难看：CI 上 `cnb` 未登录跑出来的结果是

```
❌ 4.3 2 个分支里 1 个带主干没有的内容且没有开着的 PR —— 这些才是「真丢了」
```

而被点名的 `auto/work-pool-7415` 当时**正开着 PR #47**。
同一次运行里第 5 组已经老老实实 SKIP 了（「拿不到 PR 列表」），
说明脚本自己知道读不到 —— 只有 4.3 不知道，还把「读不到」当成了「没有」。

修法：拉 PR 列表时先看 `status: 200`。读不到就置 `OPEN_HEADS_UNKNOWN=1`，
4.3 在「有独有内容但判不了」时 **SKIP 并说清为什么**；
一个独有内容都没有时照常绿（这个结论不依赖 PR 列表）。

> 这条与 §0 那三种形状是同一个家族的第四种：
> **把「不知道」编码成「否」**。它在输出上和「真的没有」一模一样，
> 而修法不是加断言，是把**三态**（有 / 没有 / 不知道）里的第三态真的表达出来。

---

## 0.6 2026-11-13 追记：**合完 PR 不等于收尾，落点还会再跑到分支外去**

PR #47 合完之后，`main` 停在 `74d3339`，而 PR 的 base 是
`auto/agent-collab-research-3843` —— 于是**同一条病又发作了一次**：

```
main                              74d3339  ← 打开仓库看到的就是它
auto/agent-collab-research-3843   1ec0731  ← PR #46 / #47 都落在这一头上
```

差 8 个提交，接单池整套（`store.py` / `handlers.py` / `api.py` / `work.py` /
`docs/WORK-POOL.md` / `tests/test_work_pool.sh`）**一个都不在主干上**。
信号灯当时如实报了 3 条红：4.2 落点不同、4.3 两个分支带独有内容、5.1 一个 PR 头不在主干历史。

这一条值得单列，因为它说明：**4.2 不是「装一次就完」的判据，它每次合完都得跑。**
只要默认分支还是 `auto/…-3843`、只要平台按钮默认把 PR 合到那上面，
落点就会在「合完那一刻」重新跑偏 —— 而 PR 页面上全绿，谁都不会觉得有问题。

这一轮的处置（就是 §0 那三行的实跑）：

```bash
git merge-base --is-ancestor origin/main origin/auto/agent-collab-research-3843 && echo FF-OK   # → FF-OK
git push origin origin/auto/agent-collab-research-3843:refs/heads/main                          # 74d3339 → 1ec0731
git push origin --delete auto/work-pool-7415                                                     # 已并入，删分支不删提交
bash tests/test_branch_convergence.sh && echo 收齐了                                              # 22/0（1 条 4.1 + 1 条 4.3b SKIP）
```

删完只剩 2 个 ref、同一个 sha：`main` 与 `auto/agent-collab-research-3843` 都是 `1ec0731`。
`scripts/audit_branch_convergence.sh`：2 个分支、0 个带独有内容。

**唯一还没做的仍是那件 NPC 做不到的事**：把「默认分支」这个名字从
`auto/agent-collab-research-3843` 改成 `main`。`cnb repositories update-repo` 里
没有默认分支字段（本轮实测：带 `default_branch` 提交直接被 403 / scope 挡掉），
所以这条路本来就不通 —— 得人在「仓库设置 → 默认分支」点一下。
不点也能干活，代价是**每次合 PR 都要再跑一次上面第 2 行**，否则落点又会跑偏。

---

## 0. 2026-10-26 追记：上一版的结论**对了一半**

上一版写「没有分支带 `main` 里不存在的内容，M1–M6 全部在 `main` 上，不是被放弃」。
那句在它自己的判据下是真的，但**判据漏了一个方向**：

> 它只问「分支里的东西丢没丢」，没问「那些东西**到没到默认分支**」。

本仓的实际情况是两条线并行：

```
main                                51c7c91  2026-10-18  ← 仓库默认分支
auto/agent-collab-research-3843     63a2052  2026-10-26  ← PR #35 / #36 的基底
```

PR #35、#36 都显示 `mergeable_state: merged` —— 因为它们真的合了，
只是合进了 `auto/agent-collab-research-3843`，**那颗头不是 `main` 的祖先**。
所以「打开仓库看到的代码还是 10-18 的」，正是 Issue #29 说的「代码那边就 2 文件夹、还 4 天前」。

这不是平台的错，也不是谁偷懒：**A 合进 B、B 合进 A，在平台上两次都叫 merged**。
`merged` 是「这两头合过」的记录，不是「主干收到了」的记录。只认 `state` 或
`mergeable_state` 的审计，结论必然是「都收尾了」—— 而现象是反的。

### 新增的判据（可跑，不靠读文档）

```bash
bash tests/test_branch_convergence.sh    # 5 组 24 条，读远端；退出码 0 = 收齐
```

| 组 | 锁什么 | 为什么这一条不能省 |
|---|---|---|
| 1–3 | 夹具：A↔B 互合、主干不动 → 必须判「没并入」 | 判据得先能分辨已知答案，否则「恰好绿」和「真绿」是同一条输出 |
| 4.1 | 默认分支比主干多几个提交 | 落后 ≠ 空仓，但打开仓库看到的就是旧代码 |
| 4.2 | **默认分支头 == 主干头** | 数量会被合并拓扑带偏（本仓分支一路往后跑，4.1 其实是 0），身份不会 |
| 4.2b/c/d | 上面两条判据在夹具上的**正反面** | 判据坏了没人知道，是这套东西最容易烂掉的地方（4.2 就这样恒真过一轮，见 §0.4） |
| 4.3 | 每个分支有没有主干没有的内容，且**没有开着的 PR 兜着** | 这条才是「活真的丢了」；有 PR 的叫「在途」 |
| 4.3b | 「在途」分类器的正反面 | 恒真 = 真丢件被洗白（最糟）；恒假 = 误报 |
| 4.4/a | 与 `scripts/audit_branch_convergence.sh` 同结论 | 两条口径不许各说各的；且先证明「打架会被抓住」 |
| 5.1 | 已关闭 PR 的分支头在不在主干历史里 | `mergeable_state: merged` 会骗人，分支头不会 |

第 4.2 条是这轮新加的，也是最能解释「看着像没干活」的那一条。
它和 4.1 的区别值得记住：**4.1 答「有没有落后」，4.2 答「合并落哪了」**。

### 0.1 2026-10-27 追记：4.1/4.2 那两条「绿」是自己的 bug

上一版写「4.1 与 4.2 绿」——**这两条当时根本不可能红**。

`$TRUNK` 的默认值就是 `main`，而基准取自 `$REMOTE/$TRUNK`，于是
`git rev-list A..A` 恒等于 0、`same_head A A` 恒等于真。
**判据拿自己跟自己比，怎么比都绿。**

更难看的是：这套脚本自己第 3 组就在验「主干较新的同名文件不该被误报成缺口」，
第 4 组却留了一条恒真断言 —— 而 4.2b 的鉴别力自检只验了**函数**（`trend_str` /
`same_head` 拿夹具比是对的），没验**接线**（生产那一行把什么喂给了函数）。
**函数对 ≠ 接线对。** 这是本仓 §9 那条「断言正确 ≠ 断言在断言」的第四种形状：
前三种是「读返回值」「没走路由」「令牌与库」，这一种是「参数两边同源」。

现在的写法：

| 条件 | 行为 |
|---|---|
| 不给第二参数 | 4.1 / 4.2 都 **SKIP** 并说明原因（默认分支头可读，但不假装回答了「落后几个」） |
| 给第二参数（另一条为主线） | 4.1 回答「默认分支落后它几个提交」，4.2 仍 SKIP（$TRUNK 不是默认分支时「落点」无从谈起） |

默认分支名不再假设叫 `main`：从 `git ls-remote --symref $REMOTE HEAD` 取。
本仓的默认分支此刻是 `auto/agent-collab-research-3843` —— 这一条以前写在文档里，
现在脚本自己也知道了。

### 0.2 5.1 的误报：`merged` 其实有三种，不是两种

上一版把「PR 头不在主干历史里」一律算红，实测 8 条里有 5 条是**假红灯**：

| 种类 | 判据 | 处置 |
|---|---|---|
| 真·合进主干 | PR 头是主干历史的一部分 | 无事 |
| **已被后续提交取代** | PR 头不是了，但它碰过的文件主干**全都有** | 不算丢件（合过了，头被后来的提交顶掉） |
| 真·丢件 | PR 碰过的文件主干里**找不到** | 要么合、要么删分支 |

假红灯的代价和假绿灯不一样但一样致命：**它教人「这条不用看」**。
所以第二档现在单独报一行（`↪ … 已被后续提交取代`），红的那几条还会点名**缺哪个文件** ——
比如 `PR #35 …（缺 2 个文件，如 admin/gateway/safety.py）`，
人一眼就知道丢的是那道 SSRF 闸门，而不是又得去读一遍 PR 列表。

### 0.3 判据第三次改：从「头 sha」换成「内容」

上一版把 5.1 从「只认 merged」改成「三种」，但第二档还是拿**头 sha** 判的。
跑出来 9 条红，其中至少 4 条是假的：

| PR | 报告 | 真相 |
|---|---|---|
| #39 | 缺 6 个文件，如 `admin/gateway/mode.py` | squash 合进主干了，两边 blob 都是 `b3ebb01` |
| #38 / #36 / #35 | 缺文件 | 合过之后分支还在往前跑，头 sha 必然变 |

**squash 合并和「合完再推一版」都是正当操作，它们的头 sha 必然变。**
拿头 sha 当判据，等于把「正常推进」判成「活丢了」。

现在的判据只看内容：**PR 带来的文件，主干上有同名文件且 blob 相同 → 已落下。**
缺口分两档报，因为处置不同 ——「缺 3 个文件」要去找那份内容，
「3 个文件内容不同」要看主干后来的版本是不是覆盖了它。

> 这条改用内容之后，`test_all.sh` 里那盏红灯的**理由**变得可信了。
> 一盏说不清为什么红的红灯，和绿灯一样没用。

**本仓此刻的实测（2026-10-27，三轮修完）：18/2。**

- 4.1 / 4.2 **SKIP**（不是绿）：本仓默认分支就是 `auto/…-3843`，拿它跟自己比没有意义；
  要看「`main` 落后多少」得显式给第二参数
- 4.3 红 = 3 个分支带着主干没有的内容且没有开着的 PR 兜着
- 5.1 红 = 3 个已关 PR 碰过的文件在主干里找不到（另有 5 个是「已被取代」，不算丢件）

其中 2 个（`auto/agent-collab-research-3843`、本轮的 `chore/main-behind-lock`）**有开着的 PR 兜着**，
所以算「在途」，不算丢件。真正没有着落的是 2 个：

```
auto/security-gaps-c479              PR #35 已关，分支没并进主干
docs/npc-permission-fallback-order   PR #36 已关，分支没并进主干
```

修法只有两种，都得人拍：把这 2 个分支合进 `main`，或者确认不要了再删。
脚本不做这个决定 —— 它能做的只是把「哪几个、带哪些文件」点出来。

### 在 CI 上真跑过（不是本地自述）

`api_trigger` 触发，完整历史可用，耗时 20 秒：

```
sn cnb-08l-1k5r9igtf · success · branch convergence test 3580ms
✅ 18 / ❌ 1   （那次 4.3 红 —— 因为当时还没区分「在途」，把 PR 里的分支也算成了丢件）
⏭  第 5 组 SKIP：CI 里 cnb CLI 拿不到 PR 列表 —— 没跑就说没跑
```

那次 SKIP 正是这条纪律在起作用：**CI 里做不到的事，不冒充做到了**。
区分「在途」之后本地是 20/2（4.3 点出 2 个真没有着落的分支，5.1 点出 PR 落点）。

5.1 那个数从 5 涨到 7 不是「情况变差了」，是**之前数少了**：旧判据拿
`refs/remotes/origin/<head>` 去比，而分支合并后会被删、会被新提交顶掉 ——
查不到 head 就被当成「已核对」，PR #22 / #4 就是这样漏掉的。
现在 head sha 从 `refs/pull/<n>/head` 取（PR 自己的头，不随分支移动），
并且**拿不到 head 单独判红**：一条都没核成，不许写成「已核对、没问题」。

### 修法（分支侧，不需要动代码）

```bash
# 1) 当前默认分支是谁、停在哪
git ls-remote --heads origin | sed 's|.*refs/heads/||'

# 2) 把默认分支指到已经收齐的主干上（保持其它分支不动）
#    页面：仓库设置 → 默认分支；或推送时以 main 为准
git push origin auto/agent-collab-research-3843:refs/heads/main   # 前提：main 是它的祖先

# 3) 已合分支删掉（删分支不等于删提交，历史还在主干里）
git push origin --delete docs/npc-permission-fallback-order
```

第 2 步为什么安全：`main 51c7c91` 是 `auto/agent-collab-research-3843 63a2052` 的祖先，
所以这是一次 **fast-forward**，不重写历史、不丢提交。反过来（把 `63a2052` 强推成 `main`）
也一样安全 —— 只要先确认 `git merge-base --is-ancestor main auto/...` 返回 0。

**没做的那一步**：默认分支的切换在仓库设置里，不在代码仓里 —— NPC 这一层没有
「改默认分支」的权限，能做的只有如实报出来 + 给出可执行的两行命令。**不假装改过。**

（一句口径补充：`update-repo` 那类接口里**没有默认分支字段**，所以「用 API 换默认分支」
这条路是不通的 —— 要么人在仓库设置里点，要么按上面第 2 步推 ref。别把「推 ref 成功」
写成「默认分支改好了」：「推上去」和「被设成默认」是两件事，本脚本的 4.1/4.2 问的是后者。）

### 合完最后一道 PR 之后的三行（别让最后一颗头再变成孤儿）

这条坑是本轮收尾时踩出来的：**PR #38 的 base 是 `auto/agent-collab-research-3843`，
不是 `main`**。同批的 #39（`auto/mode-switch-59b7`）base 也是它。
于是「按平台按钮合并」会把 3843 再往前推一格 —— `main` 又落后，4.3 从 2 个红变 3 个红，
红灯一个没少。所以**合完不是收尾，合完只是把「落点」这件事交回主干**：

```bash
# 前提自检：main 是最后那颗头的祖先吗（是 → 下面第 1 条是快进，不是重写）
git merge-base --is-ancestor origin/main origin/auto/agent-collab-research-3843 && echo FF-OK

# 1) 把 main 快进到最后一颗头（不重写历史、不丢提交）
git push origin origin/auto/agent-collab-research-3843:refs/heads/main

# 2) 分支删掉（删分支 ≠ 删提交，历史已经在 main 里）
git push origin --delete   chore/main-behind-lock auto/mode-switch-59b7 auto/agent-collab-research-3843 \
  auto/security-gaps-c479 docs/npc-permission-fallback-order auto/main-branch-audit-a097

# 3) 复跑，**看退出码，不看输出有没有绿字**
bash tests/test_branch_convergence.sh && echo "收齐了：main 与所有分支头对上了"
```

第 1 条用 `origin/<sha>:refs/heads/main` 而不是 `+` 强推：前者在不是快进时会直接拒绝，
省掉「以为快进了其实回溯了」这种事故。第 3 条复跑完 4.1/4.2/4.3/5.1 全绿才算收尾 ——
**在那之前，红灯不丢人，假绿才丢人。**


### 变异验证：拆掉哪一条会转红

判据写对 ≠ 判据在判。下表是逐条拆了实跑的结果（脚本在 `tests/test_branch_convergence.sh`）：

| 变异 | 拆掉什么 | 转红于 |
|---|---|---|
| M1 | `trend_str` 恒 0（落后判据坏掉） | 4.2b |
| M2 | `same_head` 恒真（身份判据坏掉） | 4.2b |
| M3 | 不报「仅分支有」的新文件 | 3.1 / 3.2 |
| M4 | PR 落点判据退化成「只要 closed 就算」（不看 head sha → 全算已并入） | 5.1（红数从 7 掉到 0） |
| M5 | 口径对账 `match_rc` 恒真 | 4.4a |
| M6 | 拿不到远端时不 fail，改成「照常继续」 | 0.2 |
| M7 | 4.3 不点分支名（`l=""`） | **4.4**（两条口径打架 —— 交叉校验起作用） |
| M8 | 在途分类器恒真 | 4.3b（不存在的分支被判成在途） |
| M9 | 在途分类器恒假 | 4.3 把 3 个在途分支算成丢件（4.3b 在「没有在途样本」时会 SKIP） |
| M10 | 审计口径 `audit_leak_of` 恒假（审计侧坏成「永远说没有」） | 4.4 按分支对账，点出 5 条对不上 |
| M11 | 信号灯侧 `ALL_NAMES` 不记（细口径丢了「在途」这一档） | 4.4（在途那 3 条对不上） |
| M12 | 5.1 退回「拿当前分支 ref 当 PR head」 | 5.1 从 7 掉回 5（分支已删/被顶掉的那些被当成「已核对」） |

M10–M12 是这一轮补的三发，各自锁一条曾经**能出绿**的坏味道：
- M10/M11：4.4 原先把「leaks + inflight」当期望、拿审计退出码当实得 ——
  同一个问题问两遍，写死也绿。现在两侧各自独立取「分支名单」，名单对不上才红。
- M12：5.1 原先拿 `refs/remotes/origin/<head>` 当 PR head。分支删了、或往前跑了，
  这个 ref 就不指向 PR 那一刻的提交，PR #22 / #4 因此被漏掉（5 少报了 2 个）。
  现在 head 从 `refs/pull/<n>/head` 取，且「拿不到 head」单独判红。

M1/M2 值得单独说：它们拆的是**判据本身**，而 4.1/4.2 在本仓恰好是绿的，
所以只看 4.1/4.2 什么都发现不了。真正抓住它们的是 4.2b —— 判据作用在
「已知答案」的夹具上。这就是为什么夹具那几组（1–3、4.2b/c）不是装饰。

M3 之后 **4.3 会变绿但总数不变**（4.4 接手报红）：一条判据坏了，
另一条把它兜住，这是交叉校验该有的样子 —— 但它也提醒：
**看总数不够，要看是哪条在红**。



---

---

### 0.4 2026-11-08 追记：4.2 是第五种「断言正确 ≠ 断言在断言」

这一轮把 `main` 追平之后，我把 4.2 拆了验一遍，发现它**从来不可能红**：

```bash
TRUNK_SHA="$(git rev-parse "$REMOTE/$TRUNK")"      # 第 59 行
same_head "$REMOTE/$TRUNK" "$TRUNK_SHA"            # 第 177 行 —— 两边同一个 ref
```

`same_head` 里比的是 `rev-parse "$REMOTE/$TRUNK"` 和 `rev-parse "$TRUNK_SHA"`，
而 `TRUNK_SHA` 本身就是前者算出来的。**换个变量名，同一颗 sha 自己跟自己比。**

比 §0.1 那次（`rev-list A..A`）更难看的一点：这次两边连写法都不一样，
一对一错看着像两回事，眼睛扫过去会以为「有两个来源」。

所以 4.2 现在的两边**必须是不同的名字**：

| 左边 | 右边 | 何时有意义 |
|---|---|---|
| `$REMOTE/<DEF_NAME>`（仓库真实默认分支） | `$REMOTE/$TRUNK`（我们认定的主干） | 两者名字不同时 |

名字相同 → 「落点」只有一处，比不出「合到别处」→ SKIP，不冒充答案。

**鉴别力是拿夹具验的，不是拿本仓现况验的。** 本仓恰好追平了，
这时「恒真」和「真判」输出一模一样 —— 所以新增 4.2d，
把判据作用在夹具的 `b` / `main`（已知两不同）和 `main` / `main`（已知相同）上。
实测：夹具远端设成「默认分支 `integ` 带 `b.txt`、`main` 停在 base」时 4.2 红且点名，
把 `main` 快进到 `integ` 之后转绿。

顺带修掉一处 `set -u` 下的地雷：4.2 的红分支那条 `bad "...${DEF_SHA:0:7}..."` 里
`DEF_SHA` 从来没定义过。它只在**红的时候**才被求值 —— 也就是说，
这条断言第一次转红的那一刻，脚本会以 `unbound variable` 崩掉，
而不是告诉你哪里不对。**一条只在自己坏掉时才崩的断言，等于没有。**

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

**c.（2026-10-26 补）默认分支要收到合并。** 前两条做完仍然会出现「看着像没干活」，
因为合并落在了 `auto/agent-collab-research-3843` 上，而仓库默认分支是 `main`。
这一条**不能在代码仓里修** —— 默认分支是仓库设置，只有人能改（§0 给了两行命令）。
脚本能做的是每次都说出来，而不是继续说「都收尾了」。

---

## 5. 复跑

两行，覆盖两个方向（缺一个就会得出「都收尾了」的错结论）：

```bash
bash tests/test_branch_convergence.sh      # 含「默认分支落点」和「PR 合并真相」
bash scripts/audit_branch_convergence.sh   # 逐文件比对（口径与上面 4.3 一致）
```

`test_branch_convergence.sh` 退出码：0 = 默认分支收齐且无分支带独有内容；1 = 有红（见各行）。

`audit_branch_convergence.sh` 退出码：0 = 主干无缺口；1 = 拿不到分支列表（环境问题，结论不可信）；
2 = 有分支带独有内容。

脚本自己会做 `git fetch origin "+refs/heads/*:refs/remotes/origin/*"`，
所以**不必先手动 fetch，也不必担心本机 ref 只 fetch 过 `main`**
—— 分支名单一律以 `git ls-remote` 的远端实况为准，
而不是「本机碰巧能看到的 ref」。这是让它可信的关键一步：
拿不到远端分支列表时脚本以退出码 1 失败，而不是输出「0 个分支，无缺口」假装通过。

同一时刻、同一远端跑，结论就一致；分支删掉或新增后结论会变，
这正是审计该有的样子 —— 认现状，不认存档数字。
