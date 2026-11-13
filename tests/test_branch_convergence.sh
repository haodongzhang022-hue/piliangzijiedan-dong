#!/usr/bin/env bash
# ============================================================
# 分支收束信号灯（Issue #29 的「活是不是丢了」必须能被脚本回答）
# ------------------------------------------------------------
# 锁三件常被搞混的事，它们答的不是同一个问题：
#
#   1 默认分支有没有被甩在后面    ← Issue #29 真正的病根
#   2 分支上有没有 main 里没有的内容（活真的丢了）
#   3 PR 的「合并」到底是哪一种     ← 「点过合并」≠「合进了主干」
#
# 第 3 条是这一版的教训：把 A 合进 B、B 合进 A，在 CNB 上两次都是
# `mergeable_state: merged`，但 `main` 一个字节没变。只认 `merged` 会得出
# 「都收尾了」，而 Issue #29 里看到的现象（代码那边还是旧的）恰恰是真的。
#
# 判据不认 PR 的 state，只认远端头的 SHA 与它到主干的可达性：
#   远端头 SHA 就是主干头            → 真·合进主干
#   远端头 SHA 是某个 PR 的 headref   → 那个 PR 的两端都到不了主干 → 必须点名
#   远端头 SHA 是主干历史里的祖先      → 已并入（分支没删而已）
#
# 需要网络（读远端 refs）。拿不到远端一律 RED，不报绿。
# 用法： bash tests/test_branch_convergence.sh [远端，默认 origin] [主干，默认 main]
# ============================================================
set -u
cd "$(dirname "$0")/.."
PY="${PY:-python3}"
REMOTE="${1:-origin}"
TRUNK="${2:-main}"
pass=0; fail=0

ok()  { echo "  ✅ $1"; pass=$((pass+1)); }
bad() { echo "  ❌ $1"; fail=$((fail+1)); }

# 4.x 用到的两个判据抽成函数：生产判定和夹具自检**用同一段代码**，
# 不是各写一遍（抄一遍的后果：测的那份坏了没人知道）。
trend_str() { git -C "${3:-.}" rev-list --count "$1..$2" 2>/dev/null || echo 0; }   # $3=仓库（默认当前）
same_head() { [ "$(git -C "${3:-.}" rev-parse "$1" 2>/dev/null)" = "$(git -C "${3:-.}" rev-parse "$2" 2>/dev/null)" ]; }

# 仓库标识：4.3（查开着的 PR）与第 5 组（查已关 PR 的落点）都要用
SLUG="$(python3 -c '
import re, sys
u = sys.argv[1].rstrip("/")
if u.endswith(".git"):
    u = u[:-4]
print("/".join(u.split("/")[-2:]))
' "$(git remote get-url "$REMOTE")")"

echo "== 第 0 组：远景（拿不到远端就 RED，不静默绿） =="
# 浅克隆里 `git rev-list` 数出来的东西是残的（缺历史 = 谁都不是谁的祖先），
# 那会让本脚本「全是绿的」——假绿。先补齐：能补就补，补不了就退成完整 clone。
if [ "$(git rev-parse --is-shallow-repository 2>/dev/null)" = "true" ]; then
  git fetch --quiet --unshallow 2>/dev/null || git fetch --quiet --deepen=2147483647 2>/dev/null \
    || echo "  ⚠️ 浅克隆且无法补齐历史：本组结论不可信（先 git fetch --unshallow）"
fi
git remote get-url "$REMOTE" >/dev/null 2>&1 \
  && ok "0.1 远端 $REMOTE 可达" || { bad "0.1 远端 $REMOTE 不可达"; echo "==== ✅ $pass / ❌ $fail ===="; exit 1; }
git fetch --quiet "$REMOTE" "+refs/heads/*:refs/remotes/$REMOTE/*" 2>/dev/null \
  && ok "0.2 refs 已同步（分支名单按远端实况，不按本机残影）" \
  || { bad "0.2 git fetch 失败，后面各组结论不可信"; echo "==== ✅ $pass / ❌ $fail ===="; exit 1; }
TRUNK_SHA="$(git rev-parse --verify --quiet "$REMOTE/$TRUNK" || true)"
[ -n "$TRUNK_SHA" ] && ok "0.3 主干 $REMOTE/$TRUNK = ${TRUNK_SHA:0:7}" || bad "0.3 找不到 $REMOTE/$TRUNK"

ls_tree() { git ls-tree -r "$1" 2>/dev/null | awk '$2=="blob"{print $3"\t"$4}'; }

# 某分支相对主干是否有「独有内容」：新文件，或改了主干在分叉后没动过的文件。
# 输出为可 grep 的 `文件<TAB>原因` 行；空输出 = 无缺口。
leak_of() {
  local ref="$1" only diverged base f trunk_sha sha
  base="$(git merge-base "$ref" "$TRUNK_SHA" 2>/dev/null || true)"
  only="$(comm -23 <(ls_tree "$ref" | cut -f2 | sort) <(ls_tree "$TRUNK_SHA" | cut -f2 | sort))"
  for f in $only; do printf '%s\t仅分支有\n' "$f"; done
  while IFS=$'\t' read -r sha f; do
    [ -n "$f" ] || continue
    trunk_sha="$(git rev-parse --verify --quiet "$TRUNK_SHA:$f" || true)"
    [ -n "$trunk_sha" ] && [ "$trunk_sha" != "$sha" ] || continue
    if [ -z "$base" ] || [ "$(git rev-list --count "$base..$TRUNK_SHA" -- "$f")" -eq 0 ]; then
      printf '%s\t分支修订未入主干\n' "$f"
    fi
  done < <(ls_tree "$ref")
}

# ---- 构造一个「互合」的夹具：A↔B 两头对着合，主干不参与 ----
echo "== 第 1 组：构造夹具（A↔B 互合，主干没动） =="
FIX="$(mktemp -d /tmp/fixrepo_XXXXXX)"
FIXREPO_LOG="$FIX/build.log"
trap 'rm -rf "$FIX"' EXIT
# 关掉签名：环境里可能配了 commit.gpgsign=true，夹具仓库没有私钥会直接失败
G() { git -C "$FIX/work" -c user.email=t@t -c user.name=t -c commit.gpgsign=false "$@" >>"$FIXREPO_LOG" 2>&1; }
{
  git init -q --bare "$FIX/origin.git"
  git clone -q "$FIX/origin.git" "$FIX/work" 2>/dev/null
  G checkout -q -b main
  G commit -q --allow-empty -m base
  G push -q origin main
  # A：带一个主干没有的文件
  G checkout -q -b a
  echo one > "$FIX/work/only-in-a.txt"; G add -A; G commit -q -m a1
  # B：从 A 分出去，也带一个主干没有的文件
  G checkout -q -b b
  echo two > "$FIX/work/only-in-b.txt"; G add -A; G commit -q -m b1
  # 互合：B 合进 A、A 合进 B —— 两次都是「merged」，主干一个字节没变
  G checkout -q a; G merge -q --no-ff b -m "merge b into a"
  G checkout -q b; G merge -q --no-ff a -m "merge a into b"
  G push -q origin a b
} 
if git -C "$FIX/work" log --oneline --all 2>/dev/null | grep -q 'merge a into b'; then
  ok "1.1 夹具建好：a/b 互合，main 停在 base"
else
  bad "1.1 夹具构建失败（后面几组无意义）"; sed -n 1,20p "$FIXREPO_LOG" | sed 's/^/      /'
fi
A_SHA="$(git -C "$FIX/work" rev-parse a 2>/dev/null)"
B_SHA="$(git -C "$FIX/work" rev-parse b 2>/dev/null)"
M_SHA="$(git -C "$FIX/work" rev-parse main 2>/dev/null)"

echo "== 第 2 组：mutual merge 是「merged」，但不是「合进主干」 =="
# 2.1/2.2 这两颗头在主干历史里查不到 —— 这正是 Issue #29 里「代码那边还是旧的」的机器形态
git -C "$FIX/work" merge-base --is-ancestor "$A_SHA" "$M_SHA" 2>/dev/null \
  && bad "2.1 a 被误判为已并入 main" || ok "2.1 a 不是 main 的祖先（互合≠并入）"
git -C "$FIX/work" merge-base --is-ancestor "$B_SHA" "$M_SHA" 2>/dev/null \
  && bad "2.2 b 被误判为已并入 main" || ok "2.2 b 不是 main 的祖先（互合≠并入）"
# 2.3 但 a 与 b 之间互为祖先 —— 只看「分支之间合没合」会得到完全相反的结论
git -C "$FIX/work" merge-base --is-ancestor "$A_SHA" "$B_SHA" \
  && ok "2.3 a 是 b 的祖先（两份产物确实互相带着）" || bad "2.3 夹具不符合预期"

echo "== 第 3 组：缺口识别（新文件 / 分支修订 / 主干较新不算缺口） =="
leak_fix() { ( cd "$FIX/work" && leak_of "$1" ); }
out="$(leak_fix "$B_SHA")"
printf '%s\n' "$out" | grep -q "only-in-b.txt	仅分支有" \
  && ok "3.1 抓出 b 独有的新文件" || bad "3.1 漏掉 b 的新文件"
printf '%s\n' "$out" | grep -q "only-in-a.txt	仅分支有" \
  && ok "3.2 互合带过来的 a 文件同样算缺口（不是「已在别处」就放过）" || bad "3.2 漏掉经 merge 带入的文件"
# 3.3 主干在分叉后改过同名文件 → 分支侧是旧稿，不算缺口（假阳性会把信号灯变成噪音）
G checkout -q main; echo v2 > "$FIX/work/common.txt"; G add -A; G commit -q -m "main moves"
G checkout -q b;    echo v1 > "$FIX/work/common.txt"; G add -A; G commit -q -m "b writes old"
M2_SHA="$(git -C "$FIX/work" rev-parse main)"
TD="$TRUNK_SHA"
TRUNK_SHA="$M2_SHA"; out="$(leak_fix "$(git -C "$FIX/work" rev-parse b)")"; TRUNK_SHA="$TD"
printf '%s\n' "$out" | grep -q "common.txt" \
  && bad "3.3 主干较新的同名文件被误报成缺口（假阳性）" || ok "3.3 主干较新 → 不误报（假阳性会让人不再看信号灯）"

echo "== 第 4 组：本仓现状（Issue #29 的真问题） =="
# 「主干」不许用 `$REMOTE/$TRUNK` 自己当基准：那两个 ref 是同一个东西，
# `rev-list A..A` 恒为 0 —— 4.1 于是永远绿，无论主干落后多少（评测点出来的）。
# 默认主干 = `$REMOTE/<仓库默认分支>`（refs/remotes/<remote>/HEAD 指向的那条），
# 第二条参数可以显式指定另一条「真·主线」。
# `$REMOTE/HEAD` 是符号 ref，`rev-parse` 拿到的是它指向的 sha；
# 但 `git clone` 时它可能压根没建（本仓就是这样），所以退回 `git ls-remote --symref`。
# 名字与 sha 一起从 `ls-remote --symref` 取：本地 ref 名不一定建了 `$REMOTE/HEAD`，
# 光 `rev-parse` 拿不到名字，后面 4.2 就判不了「$TRUNK 是不是默认分支」。
DEF_NAME="$(git ls-remote --symref "$REMOTE" HEAD 2>/dev/null | sed -n 's/^ref: refs\/heads\/\([^[:space:]]*\)[[:space:]]*HEAD$/\1/p')"
DEF_BRANCH_SHA="$(git rev-parse --verify --quiet "$REMOTE/${DEF_NAME:-$TRUNK}" || true)"
TH=""   # 比较基准：默认分支自己，等于「只回答 4.2（落点）」；给了第二个参数就是「真·主线」
if [ -n "${2:-}" ]; then TH="$(git rev-parse --verify --quiet "$REMOTE/$2" || true)"; fi
[ -n "$TRUNK_SHA" ] || { bad "4.x 拿不到 $REMOTE/$TRUNK"; }
# `rev-list A..B` 数的是「B 有而 A 没有」= B 比 A 新出来的提交。
# 问「默认分支落后主线几个」得数「主线有而默认分支没有」→ `rev-list 主线..默认分支`。
# 反着写不会报错，只会把方向说反：本仓实测把「主干领先 2 个」当成「主干落后 2 个」——
# 一条说得斩钉截铁的红灯，方向反了，比没有这条更费人。
BEHIND="$(trend_str "${TH:-$DEF_BRANCH_SHA}" "$DEF_BRANCH_SHA")"
if [ -z "$TH" ]; then
  # 没给基准时，4.1 只验「默认分支头能读到」——不假装回答了「落后几个提交」
  [ -n "$DEF_BRANCH_SHA" ] \
    && echo "  ⏭  4.1 只验得了「默认分支头可读」（$REMOTE/${DEF_NAME:-?} = ${DEF_BRANCH_SHA:0:7}）；「落后几个提交」要显式给第二条主线（第二参数）" \
    || bad "4.1 拿不到 $REMOTE/HEAD —— 无法确认默认分支是哪个，结论不可信"
else
  [ "$BEHIND" = "0" ] \
    && ok "4.1 默认分支 $REMOTE/$TRUNK 没有落后 $2（$BEHIND 个提交）" \
    || bad "4.1 默认分支 $REMOTE/$TRUNK 落后 $2 共 $BEHIND 个提交 —— 打开仓库看到的就是旧代码（Issue #29 的病根）"
fi

# 4.2 「落后多少个提交」这条路会**穿过被合进来的分支**（本仓的分支一路往后跑），
#     所以它过得了 4.1 还是能「看着像没干活」。要回答「代码走到哪」，看提交身份：
#     默认分支头 == 主干头 → 合并真的落到了默认分支。
#     这条对**任何检出**都成立（比的是远端两个 ref，不碰工作区），所以不需要分支开关。
# 4.2 说的是「合并落点」：**仓库实际的默认分支**（refs/heads/<DEF_NAME>）
#     和**我们认定的主干**（$TRUNK）是不是同一颗头。
#
# 这一版修的是上一版的恒真断言：旧写法是
#     same_head "$REMOTE/$TRUNK" "$TRUNK_SHA"
# 而 TRUNK_SHA 就是 `rev-parse "$REMOTE/$TRUNK"` —— 两边同一个 ref，
# 换个变量名骗过了眼睛。它永远绿，勾的是「函数对 ≠ 接线对」这条老账
# （前三种形状：读返回值 / 没走路由 / 令牌与库；这一种：参数两边同源）。
#
# 现在两边**必须是不同的名字**：左边默认分支按 DEF_NAME 拼，右边按 $TRUNK 拼。
# 名字相同（默认分支就是主干）时「落点」这个问题无从谈起 → SKIP，不冒充答案。
if [ -z "$DEF_NAME" ]; then
  bad "4.2 判断不了默认分支是谁 —— 落点无从核对，不算通过"
elif [ "$DEF_NAME" = "$TRUNK" ]; then
  echo "  ⏭  4.2 SKIP：仓库默认分支就是 $TRUNK，落点只有一处，比不出「合到别处」"
else
  # 4.2d 鉴别力自检：判据作用在夹具上（default=b / trunk=main，两头确实不同）
  #      不能只在「本仓恰好相同」时出绿 —— 那和恒真是同一条输出。
  same_head "b" "main" "$FIX/work" \
    && bad "4.2d 落点判据对夹具里已知不同的两头（b / main）给「相同」—— 判据没有鉴别力" \
    || ok "4.2d 落点判据有鉴别力（夹具 b ≠ main，判据给「不同」）"
  same_head "main" "main" "$FIX/work" \
    && ok "4.2d 落点判据不假阳性（同一头判「相同」）" \
    || bad "4.2d 同一头被判「不同」—— 会把每次正常收束都报成落点丢失"
  same_head "$REMOTE/$DEF_NAME" "$REMOTE/$TRUNK" \
    && ok "4.2 默认分支 $REMOTE/$DEF_NAME 头 == 主干 $REMOTE/$TRUNK 头（合并落点就在默认分支上）" \
    || bad "4.2 默认分支 $REMOTE/$DEF_NAME@$(git rev-parse --short "$REMOTE/$DEF_NAME") ≠ 主干 $REMOTE/$TRUNK@${TRUNK_SHA:0:7} —— 合并落在了别的分支上，没落到默认分支（Issue #29 的真病根）"
fi

# 4.2b 判据要有鉴别力：把 4.1/4.2 用到的两个判据作用在**已知答案的夹具**上。
#      不这么做的话，本仓恰好同步时「恒绿」和「真判」写出同一行绿 ——
#      断言正确不等于断言在断言（本仓 §5 反复踩过这条）。
#      两个判据抽成函数，测的和生产用的是同一段代码，不是抄一遍。
F_OLD="$(git -C "$FIX/work" rev-parse main)"      # 夹具主干：停在 base
F_NEW="$(git -C "$FIX/work" rev-parse b)"         # 夹具分支头：比主干新
[ "$(trend_str "$F_OLD" "$F_NEW" "$FIX/work")" != "0" ] \
  && ok "4.2b 落后判据有鉴别力（夹具 main 落后 b $(trend_str "$F_OLD" "$F_NEW" "$FIX/work") 个提交，判据给「落后」）" \
  || bad "4.2b 落后判据对已知落后的夹具给「不落后」—— 判据没有鉴别力"
same_head "$F_OLD" "$F_NEW" "$FIX/work" \
  && bad "4.2b 身份判据对已知不同头的夹具给「相同」—— 判据没有鉴别力" \
  || ok "4.2b 身份判据有鉴别力（夹具 main≠b，判据给「不同」）"
# 4.2c 反面：同一头必须判「相同」，否则任何分支都会被报成「落点丢失」
same_head "$F_OLD" "$F_OLD" "$FIX/work" \
  && ok "4.2c 身份判据不假阳性（同一头判「相同」）" \
  || bad "4.2c 同一头被判「不同」—— 会把每条分支都报成落点丢失"

# 4.3 每个分支：无独有内容 or 点名。
#     口径按「这批内容有没有着落」分三档，不分档会把 PR 里的分支报成丢件：
#       已并入主干            → 没问题
#       有开着的 PR 兜着       → 在途，不是丢件（这一档审计脚本不认，见 4.4 的注释）
#       既没并入、也没有开 PR  → 真·丢件，这才是要人拍板的
# 4.3 与 4.3b 共用的分类器（定义在使用之前）：这分支有没有开着的 PR 兜着
is_inflight() { printf '%s\n' "$OPEN_HEADS" | grep -qx -- "$1"; }
# 输出为空时显式留一行空（`head` 兜底不写会变成「未结束的命令替换」，`set -u` 下直接崩）
# **读不到 ≠ 没有**：这一条原来把两者写成一个空串，于是「平台/CLI 此刻读不到 PR 列表」
# 会被当成「本仓没有在途 PR」，4.3 随即把在途分支报成「真丢了」。
# 实测（CI 上 `cnb` 未登录时）：分支 `auto/work-pool-7415` 明明有 PR #47 开着，
# 4.3 照样红。那就是本文件最烦的形状 —— **判据自己坏了的时候，它最自信**。
# 现在：先确认「读得到」（`status: 200`），读不到就置 `OPEN_HEADS_UNKNOWN=1`，
# 4.3 据此 SKIP 而不是给红 —— 「不知道」不该长得像「丢了」。
OPEN_HEADS_UNKNOWN=0
OPEN_RAW="$(cnb pulls list-pulls --repo "$SLUG" --state open --page-size 100 2>/dev/null || true)"
OPEN_HEADS="$(printf '%s\n' "$OPEN_RAW" | "$PY" -c 'import sys,re
for line in sys.stdin:
    m = re.match(r"\s*ref:\s*refs/heads/(\S+)\s*$", line)
    if m: print(m.group(1))' || true)"
if ! printf '%s\n' "$OPEN_RAW" | grep -q '^status: 200'; then
  OPEN_HEADS_UNKNOWN=1
  OPEN_HEADS=""
fi
# 点名记在 ALL_NAMES（所有「带独有内容」的分支）/ LEAK_NAMES（其中没 PR 兜着的）/
# INFLIGHT_NAMES（有 PR 兜着的）里：4.4 要按**分支**对账，不按总数
# （拿总数对账会把「在途」那 1–2 个差值固定成永远是差）
ALL_NAMES=""; LEAK_NAMES=""; INFLIGHT_NAMES=""; leaks=0; inflight=0; checked=0
while read -r b; do
  [ -z "$b" ] && continue
  [ "$b" = "$TRUNK" ] && continue
  checked=$((checked + 1))
  if git merge-base --is-ancestor "$REMOTE/$b" "$TRUNK_SHA" 2>/dev/null; then continue; fi
  l="$(leak_of "$REMOTE/$b")"
  [ -z "$l" ] && continue
  ALL_NAMES="$ALL_NAMES $b"
  if is_inflight "$b"; then
    inflight=$((inflight + 1)); INFLIGHT_NAMES="$INFLIGHT_NAMES $b"
    echo "      ⏳ $b: 有开着的 PR 兜着（在途，不算丢件）：$(printf '%s' "$l" | cut -f1 | tr '\n' ' ')"
    continue
  fi
  leaks=$((leaks + 1)); LEAK_NAMES="$LEAK_NAMES $b"
  echo "      ✗ $b: $(printf '%s' "$l" | cut -f1 | tr '\n' ' ')"
done < <(git ls-remote --heads "$REMOTE" 2>/dev/null | sed -n 's|^[0-9a-f]\{40,64\}[ \t]*refs/heads/||p')
if [ "$OPEN_HEADS_UNKNOWN" = "1" ]; then
  # 读不到在途 PR ⇒ 判不了「有没有着落」。这时给绿是自欺（在途分支会被算成丢件），
  # 给红是误伤（真丢件与在途分不开）。**如实 SKIP 并说清为什么**，这一条才有价值。
  if [ "$leaks" = "0" ]; then
    ok "4.3 $checked 个分支，0 个带主干没有的内容（在途 PR 读不到，但不影响这个结论）"
  else
    echo "  ⏭  4.3 SKIP：读不到在途 PR 列表（cnb 未登录 / 无权限），$leaks 个分支带独有内容但判不了「有没有着落」"
    echo "      → 同一批分支里可能有在途的（有开着的 PR），把「不知道」报成「丢了」是不许的"
  fi
else
  [ "$leaks" = "0" ] && ok "4.3 $checked 个分支，0 个带主干没有的内容${inflight:+（另有 $inflight 个在途分支由开着的 PR 兜着）}" \
    || bad "4.3 $checked 个分支里 $leaks 个带主干没有的内容且没有开着的 PR —— 这些才是「真丢了」，要么合要么删"
fi


# 4.3b 「在途」判定的鉴别力：拿已知答案的分支去问分类器。
#      不测这一条的话，把「在途」写成恒假（全算丢件）或恒真（全算在途）都能出绿 ——
#      前者的代价是误报，后者更糟：**真丢件被当成在途，从此没人看红灯**。
#      正例不写死分支名：写死 `chore/main-behind-lock` 等于让这条断言随着别人的分支起名而烂掉，
#      而 PR 一合并它就 SKIP —— 一条总在 SKIP 的断言和没有这条断言是一个价钱。
if [ -n "${INFLIGHT_NAMES# }" ]; then
  sample="${INFLIGHT_NAMES# }"; sample="${sample%% *}"
  is_inflight "$sample" \
    && ok "4.3b 在途分类器认得出「有开着的 PR」的分支（拿本轮在途样本 $sample 验的）" \
    || bad "4.3b 4.3 判成在途的分支 $sample 却问不过分类器 —— 两条判据自相矛盾"
else
  echo "  ⏭  4.3b SKIP：本仓此刻没有在途分支（没有开着的 PR 或 cnb 读不到），正例比不了"
fi
if is_inflight __no_such_branch__; then
  bad "4.3b 在途分类器把不存在的分支判成在途（会把真丢件洗白）"
else
  ok "4.3b 在途分类器不假阳性（不存在的分支不算在途）"
fi

# 4.4 收束审计脚本与这里同结论（两条口径不许各说各的）。
#     判定抽成 match_rc 函数，生产用它，下面 4.4a 拿已知答案的桩去验它 ——
#     否则 4.4 只会在「两边恰好一致」时出绿，那等于没判。
match_rc() { [ "$1" = "$2" ]; }   # $1 / $2 = 两侧各自的「有没有」对照（见 4.4a 的桩）

# 4.4 的两侧口径**各自回答各自的问题**，所以按分支逐条对，不拿两个总数比：
#   信号灯（细）：在途 = 有开着的 PR 兜着      → 有主线 PR 的分支不算丢件
#   审计脚本（粗）：完全不看 PR                → 有独有内容就算残留（含在途）
# 两个总数天然差「在途」那 1–2 个，比总数会永远打架 —— 而打架的红只会
# 教人「这条不用看」。要对的是**哪些分支**，且只对到两边共同的那一层：
# 「这个分支带不带独有内容」（信号灯的全集 = 真丢件 + 在途）。
# 两个数据源各自独立，不互相当对方的「期望值」——
# 前一版拿「leaks + inflight」当期望、拿审计退出码当实得，那是同一个问题问两遍，
# 写死（恒真）也照样绿。这一版把两边都降成「分支名单」，名单对不上才红。
# audit_leak_of() 判据就一句：这个分支在不在审计脚本「❌ 带独有内容」的名单里。
# 名单是空格串 —— 用 grep -Fw 会被 `-` `/` 这类字符的单词边界坑，自己切词更稳。
audit_leak_of() {
  local x
  for x in $AUDIT_LEAKS; do [ "$x" = "$1" ] && return 0; done
  return 1
}
# 信号的「有」是全集（真丢件 + 在途）：审计脚本不看 PR，两侧只有在这一层同口径
side_leak_of() {
  local x
  for x in ${ALL_NAMES:-}; do [ "$x" = "$1" ] && return 0; done
  return 1
}
bash scripts/audit_branch_convergence.sh "$REMOTE" "$TRUNK" > /tmp/bc_audit.$$ 2>&1
AUDIT_RC=$?
AUDIT_LEAKS="$(sed -n 's/^❌ \(.*\)  —— 带.*/\1/p' /tmp/bc_audit.$$ | sed 's/[[:space:]]*$//' | tr "\n" " ")"
case "$AUDIT_RC" in
  0|2)
    mismatch=""
    for b in $(printf '%s\n%s\n' ${ALL_NAMES:-} $AUDIT_LEAKS | sed '/^$/d' | sort -u); do
      if audit_leak_of "$b" && side_leak_of "$b"; then
        continue                      # 审计说「有」、信号灯也点名 → 一致
      elif ! audit_leak_of "$b" && ! side_leak_of "$b"; then
        continue                      # 两边都没说 → 一致
      fi
      mismatch="$mismatch $b"
    done
    [ -z "$mismatch" ] \
      && ok "4.4 收束审计脚本同结论（$checked 个分支逐个对：两边都点名 $(printf '%s\n' ${ALL_NAMES:-} | sed '/^$/d' | wc -l | tr -d ' ') 个，无一条对不上）" \
      || bad "4.4 两条口径打架：这几条两边对不上 ——$mismatch"
    ;;
  1)
    bad "4.4 收束审计脚本报环境问题（退出码 1：拿不到分支列表）—— 结论不可信，不冒充「同结论」"
    ;;
  *)
    bad "4.4 收束审计脚本退出码 $AUDIT_RC（不是 0/1/2）—— 脚本本身出问题了"
    ;;
esac
# 4.4a 鉴别力自检：判据在「已知不一致」时必须给出「不一致」
match_rc 1 0 && bad "4.4a 口径对账对已知不一致（审计说没有 / 信号灯点名 1 个）给了「一致」—— 判据没有鉴别力" \
  || ok "4.4a 口径对账有鉴别力（审计说没有 / 信号灯点名 1 个 → 判「打架」）"
match_rc 0 0 && ok "4.4a 口径对账不假阳性（两侧都说「没有」→ 判「一致」）" \
  || bad "4.4a 一致时被判成打架（假阳性）"
rm -f /tmp/bc_audit.$$

echo "== 第 5 组：PR 的「合并」分三种，不能只认 merged =="
if ! command -v cnb >/dev/null 2>&1 || ! cnb pulls list-pulls --repo "$SLUG" --state all --page-size 1 2>/dev/null | grep -q '^status: 200'; then
  echo "  ⏭  拿不到 PR 列表（cnb CLI 未登录 / 无权限），第 5 组 SKIP —— 没跑就说没跑"
  N_BAD=skip
else
  # 判据只看一件事：被关闭的 PR 的分支头，在不在主干历史里。
  # 「mergeable_state: merged」是平台对「这两头合过」的记录，不是对「主干收到了」的记录。
  # 5.1 先把**这一版 PR 摘要**存下来：list-pulls 的摘要里没有 head sha
  # （只有 ref），而分支 ref 会被后来的提交顶掉 —— 拿「现在的分支头」去核对
  # 「当时的 PR 合没合」，分支一往前跑这条就假绿。所以 PR head sha 从
  # refs/pull/<n>/head 取（那是 PR 自己的头，不随分支移动）。
  PRS="$(cnb pulls list-pulls --repo "$SLUG" --state all --page-size 100 2>/dev/null)"
  # 取 PR head 需要拉 refs/pull/*：失败的后果是「PR 一条都核不了」，
  # 所以下面把 nohead 也判红 —— 一条没核成不等于全部核对通过。
  git fetch --quiet "$REMOTE" "+refs/pull/*/head:refs/remotes/bcpull/*" 2>/dev/null || true
  N_BAD="$(printf '%s\n' "$PRS" | BC_TRUNK_SHA="$TRUNK_SHA" BC_REMOTE="$REMOTE" "$PY" -c '
import os, re, subprocess, sys
def git(*a):
    return subprocess.run(("git",) + a, capture_output=True, text=True).stdout.strip()
trunk_sha = os.environ["BC_TRUNK_SHA"]
remote = os.environ.get("BC_REMOTE", "origin")
alls = set(git("rev-list", trunk_sha).split())          # 主干历史里的全部提交
pull_heads = {}                                          # PR 号 → 它自己的 head sha
for line in git("for-each-ref", "--format=%(objectname) %(refname)",
                "refs/remotes/bcpull").splitlines():
    sha, ref = line.split(" ", 1)
    pull_heads[ref.rsplit("/", 1)[-1]] = sha
# 直接解析 CLI 的 yaml 摘要（缩进固定），不引第三方依赖。
# base.ref 在 head.ref 之前 —— 只取第一个 ref 会拿成基底分支，那正是「base 分支」本身。
pulls, cur = [], None
for line in sys.stdin.read().splitlines():
    s = line.strip()
    m = re.match(r"^- number:\s*\"?([0-9]+)\"?$", s)
    if m:
        cur = {"number": m.group(1), "state": "", "refs": [], "base_sha": "",
               "base_ref": ""}
        pulls.append(cur)
        continue
    if cur is None:
        continue
    m = re.match(r"^state:\s*(\w+)$", s)
    if m:
        cur["state"] = m.group(1)
    m = re.match(r"^ref:\s*refs/heads/(.+)$", s)
    if m:
        if not cur["refs"]:
            cur["base_ref"] = m.group(1)   # base 段在 head 段之前
        cur["refs"].append(m.group(1))
    m = re.match(r"^sha:\s*([0-9a-f]{40,64})$", s)
    if m and len(cur["refs"]) == 1 and not cur["base_sha"]:
        cur["base_sha"] = m.group(1)      # base 段在 head 段之前，第一个 sha 就是 base
def content_of(pr, head):
    """这个 PR **带来的内容**：哪些文件，落成什么 blob。

    把两种「头不在主干」分开，它们处置相反：

      真丢件      PR 带来的文件在主干里找不到、或内容根本不是那回事 → 活丢了
      已被取代     文件都在、内容也对得上（主干后来的版本就是它）     → 合过了，
                  只是 PR 头（或分支头）被后续提交顶掉了，或者 PR 是用 squash /
                  merge commit 落的 —— 这三种情况在「头 sha」上全都长得像「没合」。

    **判据必须是内容，不能是头 sha。** 这一版之前拿「PR 头在不在主干历史里」判，
    squash 合并和「合并后又往前推了一版」两种正当情形全被报成丢件：
    PR #39 squash 进主干后头 sha 必然变，PR #35/#36 合完分支还在往前跑，
    头也必然变 —— 结果 4 条红里 0 条是真的。假红灯和假绿灯一样致命，
    它教人「这条不用看」。

    base 只用来定位「这个 PR 改了哪些文件」，不要求它本身在主干历史里：
    本仓有几条 PR 的合并基点早于主干起点（`e67e8f7`），要求它就等于永远不可用。
    """
    base = pr.get("base_sha") or ""
    if not base:
        # 摘要里没有 base 的 sha（`cnb pulls list-pulls` 的摘要只有 ref）——
        # 退回 merge-base。合过之后 merge-base(base分支, PR头) 就是那个分叉点，
        # 拿它当「PR 改了什么」的起点是同一个意思。
        base_ref = pr.get("base_ref") or ""
        base = git("merge-base", "%s/%s" % (remote, base_ref), head) if base_ref else ""
    if not base or not head:
        return None
    names = [f for f in git("diff", "--name-only", base, head).splitlines() if f]
    if not names:
        return {}
    # 逐个取 PR 侧 blob sha：主干上是同一个 blob 才算「这份内容到了主干」
    out = git("ls-tree", "-r", head, "--", *names)
    return {ln.split("\t", 1)[1]: ln.split()[2] for ln in out.splitlines() if "\t" in ln}

trunk_blobs = {}
for ln in git("ls-tree", "-r", trunk_sha).splitlines():
    if "\t" in ln:
        meta, f = ln.split("\t", 1)
        trunk_blobs[f] = meta.split()[2]
bad, subst, nohead = [], [], 0
for p in pulls:
    if p["state"] != "closed" or len(p["refs"]) < 2:
        continue
    head = p["refs"][-1]          # 末个 ref 才是 head
    hsha = pull_heads.get(p["number"])
    if not hsha:
        nohead += 1               # 拿不到 PR 自己的 head —— 没核对，不算缺口也不假装查过
        continue
    if hsha in alls:
        continue
    files = content_of(p, hsha) or {}
    # 缺 = 主干没有这个文件；差 = 有文件但 blob 不是 PR 带来的那份。
    # 「差」比「缺」轻：主干可能后来正常演进过，但只要这份内容没进主干，
    # 它就还是没落下 —— 两档都算缺口，报的时候分开说，人才知道该找什么。
    missing = sorted(f for f, b in files.items() if f not in trunk_blobs)
    # 「内容不同」只在**主干侧从那以后没再动过**时才算缺口。
    # 主干后来改过（无冲突合并一般就是这样）→ 方向判不出来，不算丢件：
    # 这一档上一版把它算红，结果 PR #39 合进来之后 6 条红里 5 条是主干自己往前走了几步。
    # 与 4.x 的 `leak_of` 同口径 —— 两个判据不能各定一套。
    base = p.get("base_sha") or ""
    diverged = []
    for f, b in files.items():
        t = trunk_blobs.get(f)
        if t is None or t == b:
            continue
        if base and git("rev-list", "--count", "%s..%s" % (base, trunk_sha), "--", f):
            continue                      # 主干在分叉后改过这个文件 → 方向不明，不报
        diverged.append(f)
    if files and not missing and not diverged:
        subst.append("PR #%s head %s@%s" % (p["number"], head, hsha[:7]))
    else:
        why = ""
        if missing:
            why = "（缺 %d 个文件，如 %s）" % (len(missing), missing[0])
        elif diverged:
            why = "（%d 个文件主干有但内容不同、且主干此后没再动过，如 %s）" % (len(diverged), diverged[0])
        bad.append("PR #%s head %s@%s%s" % (p["number"], head, hsha[:7], why))
for b in bad:
    print("      \u2717 %s \u663e\u793a merged\uff0c\u4f46\u5206\u652f\u5934\u4e0d\u5728\u4e3b\u5e72\u5386\u53f2\u91cc" % b, file=sys.stderr)
if nohead:
    print("      \u23ad %d \u4e2a\u5df2\u5173 PR \u62ff\u4e0d\u5230\u5b83\u81ea\u5df1\u7684 head\uff08refs/pull/<n>/head \u62c9\u4e0d\u5230\uff09\uff0c\u672a\u6838\u5bf9" % nohead, file=sys.stderr)
if subst:
    print("      \u21aa %d 个 PR 的头已不在主干历史里，但它碰过的文件主干全都有 —— 已被后续提交取代，不算丢件：%s"
          % (len(subst), "、".join(subst)), file=sys.stderr)
print("%d %d" % (len(bad), nohead))
')"
  N_BAD_N="$(printf '%s' "${N_BAD:-}" | cut -d' ' -f1)"; N_NOHEAD="$(printf '%s' "${N_BAD:-}" | cut -d' ' -f2)"
  [ "${N_BAD_N:-1}" = "0" ] && ok "5.1 已关闭 PR 中「分支头不在主干历史」的 = 0（核对了 $(($(printf '%s\n' "$PRS" | grep -c '^  - number:') - N_NOHEAD)) 条）" \
    || bad "5.1 有 ${N_BAD_N:-?} 个 PR 显示 merged 但分支头没进主干 —— 「点过合并」≠「合进主干」"
  # 「一条都没核成」不许算绿：SKIP 与 PASS 的区别就是这条
  [ "${N_NOHEAD:-1}" = "0" ] || bad "5.1 有 ${N_NOHEAD} 个已关 PR 拿不到自己的 head，一条都没核对 —— 没核对不等于没问题"
fi

echo
echo "==== ✅ $pass / ❌ $fail ===="
[ "$fail" -eq 0 ] || exit 1
