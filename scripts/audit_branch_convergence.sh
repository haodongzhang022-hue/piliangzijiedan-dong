#!/usr/bin/env bash
# 分支收束审计：证明「分工分支」是否真的都已收进 main。
#
# 背景：仓里分支名长得像功能分支（auto/*、feat/*、fix/*），
# 但它们是「一次交付一份产物」的载体，合完就该消失。
# 光看 CNB 列表里 state=closed 会误判成「被放弃」，本脚本只认真实数据：
#   1) 分支是否已并入 main（祖先关系）
#   2) 分支上有没有 main 里不存在的文件（真·残留内容）
#   3) 同名文件内容是否不同（blob sha 比对）；不同时，主干在分叉后有没有改过该文件
#
# 用法： bash scripts/audit_branch_convergence.sh [远端名，默认 origin] [主干名，默认 main]
# 退出码：0 = 主干无缺口；1 = 环境问题（拿不到分支列表）；2 = 有分支带独有内容
set -uo pipefail

REMOTE="${1:-origin}"
TRUNK="${2:-main}"
TRUNK_REF="$REMOTE/$TRUNK"

die() { echo "✗ $*" >&2; exit 1; }

git remote get-url "$REMOTE" >/dev/null 2>&1 || die "找不到远端 $REMOTE"
git rev-parse --verify --quiet "$TRUNK_REF" >/dev/null || die "找不到 $TRUNK_REF，先 git fetch $REMOTE"

# 分支列表以远端为准：本地 remote-tracking ref 可能是上次 fetch 的残影，
# 在 CI / 临时 clone 里更可能只有 main 一条，直接读本地会把「没看到」当成「没有」。
# 用一次性全量 refspec fetch 同步：既拿到分支名单，也把对象拉到本地，
# 这样脚本不依赖调用方此前 fetch 过什么。
if ! git fetch --quiet "$REMOTE" "+refs/heads/*:refs/remotes/$REMOTE/*" 2>/dev/null; then
  die "git fetch $REMOTE 失败，无法确认远端分支列表"
fi
branches="$(git ls-remote --heads "$REMOTE" 2>/dev/null \
  | sed -n 's/^[0-9a-f]\{40,64\}[ \t]*refs\/heads\///p')"
if [ -z "$branches" ]; then
  die "远端 $REMOTE 上一个分支都没读到（网络/权限问题？），结论不可信"
fi

echo "主干：$TRUNK_REF  @ $(git log -1 --format='%h %ad' --date=short "$TRUNK_REF")"
echo "分支来源：git ls-remote $REMOTE（远端实际有 $(printf '%s\n' "$branches" | wc -l | tr -d ' ') 个分支）"
echo

leak_total=0
branch_total=0

for b in $branches; do
  [ "$b" = "$TRUNK" ] && continue
  branch_total=$((branch_total + 1))
  ref="$REMOTE/$b"

  if git merge-base --is-ancestor "$ref" "$TRUNK_REF" 2>/dev/null; then
    echo "✅ $b  —— 已并入 $TRUNK（祖先关系成立）"
    continue
  fi

  base="$(git merge-base "$ref" "$TRUNK_REF" 2>/dev/null || true)"

  # 逐文件比对 blob sha：区分「主干没有这个文件」与「有文件但内容不同」
  only_here=""
  diverged=""
  while read -r line; do
    [ -n "$line" ] || continue
    mode="${line%% *}"; rest="${line#* }"
    type="${rest%% *}"; rest="${rest#* }"
    sha="${rest%%$'\t'*}"; f="${rest#*$'\t'}"
    [ "$type" = "blob" ] || continue
    trunk_sha="$(git rev-parse --verify --quiet "$TRUNK_REF:$f" 2>/dev/null || true)"
    if [ -z "$trunk_sha" ]; then
      only_here="$only_here $f"
    elif [ "$trunk_sha" != "$sha" ]; then
      diverged="$diverged $f:$trunk_sha:$sha"
    fi
  done < <(git ls-tree -r "$ref")

  leak_here=0
  if [ -n "$only_here" ]; then
    leak_here=1
    echo "❌ $b  —— 有 $TRUNK 里不存在的文件，真·残留："
    for f in $only_here; do echo "      (仅分支) $f"; done
  fi

  # 同名不同内容：主干侧在分叉点之后还有没有这个文件的提交。
  # 有 → 主干已改过，分支只是落在旧稿上；没有 → 分支的修订没进主干，算残留。
  for d in $diverged; do
    f="${d%%:*}"; rest="${d#*:}"; trunk_sha="${rest%%:*}"; branch_sha="${rest##*:}"
    if [ -n "$base" ] && [ "$(git rev-list --count "$base..$TRUNK_REF" -- "$f")" -gt 0 ]; then
      echo "⚠️  $b  —— $f 内容不同，但 $TRUNK 在分叉后改过它（主干 ${trunk_sha:0:7} 较新），分支侧是旧稿"
    else
      leak_here=1
      echo "      (分支修订未入主干) $f  主干 ${trunk_sha:0:7} vs 分支 ${branch_sha:0:7}"
    fi
  done
  [ "$leak_here" -eq 1 ] && echo "❌ $b  —— 带 $TRUNK 里没有的内容，需收进主干"

  if [ -z "$only_here" ] && [ -z "$diverged" ]; then
    echo "⚠️  $b  —— 非祖先，但文件集与内容都是 $TRUNK 的子集（无新内容，纯陈旧分支）"
    echo "      behind=$TRUNK 方向落后 $(git rev-list --count "$ref..$TRUNK_REF") 个提交，可安全删除"
  fi

  leak_total=$((leak_total + leak_here))
done

echo
if [ "$leak_total" -eq 0 ]; then
  echo "结论：$branch_total 个分支，0 个带独有内容 —— 主干没有缺口，收束已完成。"
  echo "      剩下的只是「陈旧分支没删」的观感问题，不是「活丢了」。"
else
  echo "结论：$leak_total 个分支带独有内容，需要收进主干。"
  exit 2
fi
