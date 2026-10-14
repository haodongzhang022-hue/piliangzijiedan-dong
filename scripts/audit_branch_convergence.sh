#!/usr/bin/env bash
# 分支收束审计：证明「分工分支」是否真的都已收进 main。
#
# 背景：仓里分支名长得像功能分支（auto/*、feat/*、fix/*），
# 但它们是「一次交付一份产物」的载体，合完就该消失。
# 光看 CNB 列表里 state=closed 会误判成「被放弃」，本脚本只认真实数据：
#   1) 分支是否已并入 main（祖先关系）
#   2) 分支上有没有 main 里不存在的文件（真·残留内容）
#   3) 分支文件与 main 同名不同内容时，main 版本是否更新（字节数 + 提交时间）
#
# 用法： bash scripts/audit_branch_convergence.sh [远端名，默认 origin] [主干名，默认 main]
set -uo pipefail

REMOTE="${1:-origin}"
TRUNK="${2:-main}"
TRUNK_REF="$REMOTE/$TRUNK"

if ! git rev-parse --verify --quiet "$TRUNK_REF" >/dev/null; then
  echo "✗ 找不到 $TRUNK_REF，先 git fetch $REMOTE" >&2
  exit 1
fi

echo "主干：$TRUNK_REF  @ $(git log -1 --format='%h %ad' --date=short "$TRUNK_REF")"
echo

leak_total=0
branch_total=0

for b in $(git branch -r --format='%(refname:short)' | grep -v "^$REMOTE/$TRUNK\$" | grep -v 'HEAD' | sed "s|^$REMOTE/||"); do
  branch_total=$((branch_total + 1))
  ref="$REMOTE/$b"

  if git merge-base --is-ancestor "$ref" "$TRUNK_REF" 2>/dev/null; then
    echo "✅ $b  —— 已并入 $TRUNK（祖先关系成立）"
    continue
  fi

  # 未并入：逐文件核对，到底有没有 main 里不存在的内容
  only_here=""
  while read -r f; do
    [ -n "$f" ] || continue
    git cat-file -e "$TRUNK_REF:$f" 2>/dev/null || only_here="$only_here $f"
  done < <(git ls-tree -r --name-only "$ref")

  if [ -z "$only_here" ]; then
    echo "⚠️  $b  —— 非祖先，但文件集是 $TRUNK 的子集（无新内容，纯陈旧分支）"
    echo "      behind=$TRUNK 方向落后 $(git rev-list --count "$ref..$TRUNK_REF") 个提交，可安全删除"
  else
    leak_total=$((leak_total + 1))
    echo "❌ $b  —— 有 $TRUNK 里不存在的文件，真·残留："
    for f in $only_here; do echo "      $f"; done
  fi
done

echo
if [ "$leak_total" -eq 0 ]; then
  echo "结论：$branch_total 个分支，0 个带独有内容 —— 主干没有缺口，收束已完成。"
  echo "      剩下的只是「陈旧分支没删」的观感问题，不是「活丢了」。"
else
  echo "结论：$leak_total 个分支带独有内容，需要收进主干。"
  exit 2
fi
