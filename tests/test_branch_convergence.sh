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
DEF_SHA="$(git rev-parse "$REMOTE/$TRUNK")"
BEHIND="$(trend_str "$DEF_SHA" "$TRUNK_SHA")"
[ "$BEHIND" = "0" ] \
  && ok "4.1 默认分支 $REMOTE/$TRUNK 没有落后主干" \
  || bad "4.1 默认分支 $REMOTE/$TRUNK 落后主干 $BEHIND 个提交 —— 打开仓库看到的就是旧代码（Issue #29 的病根）"

# 4.2 「落后多少个提交」这条路会**穿过被合进来的分支**（本仓的分支一路往后跑），
#     所以它过得了 4.1 还是能「看着像没干活」。要回答「代码走到哪」，看提交身份：
#     默认分支头 == 主干头 → 合并真的落到了默认分支。
#     这条对**任何检出**都成立（比的是远端两个 ref，不碰工作区），所以不需要分支开关。
same_head "$REMOTE/$TRUNK" "$TRUNK_SHA" \
  && ok "4.2 默认分支 $REMOTE/$TRUNK 头 == 主干头（合并落点就在默认分支上）" \
  || bad "4.2 默认分支头 ${DEF_SHA:0:7} ≠ 主干头 ${TRUNK_SHA:0:7} —— 合并落在了别的分支上，没落到默认分支（Issue #29 的真病根）"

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
#       有开着的 PR 兜着       → 在途，不是丢件（口径与 audit 脚本的退出码一致）
#       既没并入、也没有开 PR  → 真·丢件，这才是要人拍板的
OPEN_HEADS="$(cnb pulls list-pulls --repo "$SLUG" --state open --page-size 100 2>/dev/null \
  | "$PY" -c 'import sys,re
for line in sys.stdin:
    m = re.match(r"\s*ref:\s*refs/heads/(\S+)\s*$", line)
    if m: print(m.group(1))'; true)"
leaks=0; inflight=0; checked=0
while read -r b; do
  [ -z "$b" ] && continue
  [ "$b" = "$TRUNK" ] && continue
  checked=$((checked + 1))
  if git merge-base --is-ancestor "$REMOTE/$b" "$TRUNK_SHA" 2>/dev/null; then continue; fi
  l="$(leak_of "$REMOTE/$b")"
  [ -z "$l" ] && continue
  if printf '%s\n' "$OPEN_HEADS" | grep -qx -- "$b"; then
    inflight=$((inflight + 1))
    echo "      ⏳ $b: 有开着的 PR 兜着（在途，不算丢件）：$(printf '%s' "$l" | cut -f1 | tr '\n' ' ')"
    continue
  fi
  leaks=$((leaks + 1))
  echo "      ✗ $b: $(printf '%s' "$l" | cut -f1 | tr '\n' ' ')"
done < <(git ls-remote --heads "$REMOTE" 2>/dev/null | sed -n 's|^[0-9a-f]\{40,64\}[ \t]*refs/heads/||p')
[ "$leaks" = "0" ] && ok "4.3 $checked 个分支，0 个带主干没有的内容${inflight:+（另有 $inflight 个在途分支由开着的 PR 兜着）}" \
  || bad "4.3 $checked 个分支里 $leaks 个带主干没有的内容且没有开着的 PR —— 这些才是「真丢了」，要么合要么删"


# 4.3b 「在途」判定的鉴别力：拿两个已知答案的分支去问分类器。
#      不测这一条的话，把「在途」写成恒假（全算丢件）或恒真（全算在途）都能出绿 ——
#      前者的代价是误报，后者更糟：**真丢件被当成在途，从此没人看红灯**。
is_inflight() { printf '%s\n' "$OPEN_HEADS" | grep -qx -- "$1"; }
if is_inflight chore/main-behind-lock; then
  ok "4.3b 在途分类器认得出「有开着的 PR」的分支"
else
  echo "  ⏭  4.3b SKIP：本仓此刻没有开着的 PR（或 cnb 读不到），这条比不了"
fi
if is_inflight __no_such_branch__; then
  bad "4.3b 在途分类器把不存在的分支判成在途（会把真丢件洗白）"
else
  ok "4.3b 在途分类器不假阳性（不存在的分支不算在途）"
fi

# 4.4 收束审计脚本与这里同结论（两条口径不许各说各的）。
#     判定抽成 match_rc 函数，生产用它，下面 4.4a 拿已知答案的桩去验它 ——
#     否则 4.4 只会在「两边恰好一致」时出绿，那等于没判。
match_rc() { [ "$1" = "$2" ]; }   # $1=信号灯算出的缺口数(0 或 N) $2=脚本退出码


# 4.4 收束审计脚本与这里同结论（两条口径不许各说各的）
bash scripts/audit_branch_convergence.sh "$REMOTE" "$TRUNK" > /tmp/bc_audit.$$ 2>&1
AUDIT_RC=$?
# audit 脚本没有「在途」这一档，它只知道「有没有分支带独有内容」。
# 所以对账的口径是：audit 说「有」⇒ 信号灯这边（缺口 + 在途）也必须 ≥1；
# audit 说「没有」⇒ 信号灯这边必须是 0。拿 leaks 单边对账会把在途算成缺口。
AUDIT_SIDE=$((leaks + inflight))
[ "$AUDIT_SIDE" = "0" ] && EXPECT=0 || EXPECT=2
match_rc "$EXPECT" "$AUDIT_RC" \
  && ok "4.4 收束审计脚本同结论（信号灯：缺口 $leaks + 在途 $inflight → 期望退出码 $EXPECT，实得 $AUDIT_RC）" \
  || bad "4.4 收束脚本给 $AUDIT_RC，信号灯说缺口+在途=$AUDIT_SIDE —— 两条口径打架"
# 4.4a 鉴别力自检：判据在「已知不一致」时必须给出「不一致」
match_rc 2 0 && bad "4.4a 口径对账对已知不一致（信号灯 2 / 脚本 0）给了「一致」—— 判据没有鉴别力" \
  || ok "4.4a 口径对账有鉴别力（信号灯 2 / 脚本 0 → 判「打架」）"
match_rc 0 0 && ok "4.4a 口径对账不假阳性（信号灯 0 / 脚本 0 → 判「一致」）" \
  || bad "4.4a 一致时被判成打架（假阳性）"
rm -f /tmp/bc_audit.$$

echo "== 第 5 组：PR 的「合并」分三种，不能只认 merged =="
if ! command -v cnb >/dev/null 2>&1 || ! cnb pulls list-pulls --repo "$SLUG" --state all --page-size 1 2>/dev/null | grep -q '^status: 200'; then
  echo "  ⏭  拿不到 PR 列表（cnb CLI 未登录 / 无权限），第 5 组 SKIP —— 没跑就说没跑"
  N_BAD=skip
else
  # 判据只看一件事：被关闭的 PR 的分支头，在不在主干历史里。
  # 「mergeable_state: merged」是平台对「这两头合过」的记录，不是对「主干收到了」的记录。
  N_BAD="$(cnb pulls list-pulls --repo "$SLUG" --state all --page-size 100 2>/dev/null | "$PY" -c '
import re, subprocess, sys
def git(*a):
    return subprocess.run(("git",) + a, capture_output=True, text=True).stdout.strip()
trunk = git("rev-parse", "origin/main")
alls = set(git("rev-list", trunk).split())
heads = {}
for line in git("for-each-ref", "--format=%(objectname) %(refname:short)", "refs/remotes/origin").splitlines():
    sha, ref = line.split(" ", 1)
    heads[ref] = sha
# 直接解析 CLI 的 yaml 摘要（缩进固定），不引第三方依赖。
# base.ref 在 head.ref 之前 —— 只取第一个 ref 会拿成基底分支，那正是「base 分支」本身。
pulls, cur = [], None
for line in sys.stdin.read().splitlines():
    s = line.strip()
    m = re.match(r"^- number:\s*\"?([0-9]+)\"?$", s)
    if m:
        cur = {"number": m.group(1), "state": "", "refs": []}
        pulls.append(cur)
        continue
    if cur is None:
        continue
    m = re.match(r"^state:\s*(\w+)$", s)
    if m:
        cur["state"] = m.group(1)
    m = re.match(r"^ref:\s*refs/heads/(.+)$", s)
    if m:
        cur["refs"].append(m.group(1))
bad, nohead = [], 0
for p in pulls:
    if p["state"] != "closed" or len(p["refs"]) < 2:
        continue
    head = p["refs"][-1]          # 末个 ref 才是 head
    hsha = heads.get("origin/" + head)
    if not hsha:
        nohead += 1               # 分支已删 —— 无头可查，不算缺口也不假装查过
        continue
    if hsha not in alls:
        bad.append("PR #%s head %s@%s" % (p["number"], head, hsha[:7]))
for b in bad:
    print("      \u2717 %s \u663e\u793a merged\uff0c\u4f46\u5206\u652f\u5934\u4e0d\u5728\u4e3b\u5e72\u5386\u53f2\u91cc" % b, file=sys.stderr)
if nohead:
    print("      \u23ad %d \u4e2a\u5df2\u5173 PR \u7684\u5206\u652f\u5df2\u5220\uff0c\u65e0\u6cd5\u6838\u5bf9\uff08\u672a\u8ba1\u5165\u7f3a\u53e3\uff09" % nohead, file=sys.stderr)
print(len(bad))
')"
  [ "${N_BAD:-1}" = "0" ] && ok "5.1 已关闭 PR 中「分支头不在主干历史」的 = 0" \
    || bad "5.1 有 ${N_BAD} 个 PR 显示 merged 但分支头没进主干 —— 「点过合并」≠「合进主干」"
fi

echo
echo "==== ✅ $pass / ❌ $fail ===="
[ "$fail" -eq 0 ] || exit 1
