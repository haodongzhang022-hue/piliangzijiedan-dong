#!/usr/bin/env bash
# ============================================================
# 一键自检（拉到本地第一件事就跑这个）
# ------------------------------------------------------------
# 本仓有这些可测的东西，各有一套信号灯：
#   admin console   管理台（含 wire 契约、指令正则）
#   agent gateway   接入网关（注册/准入/触发/消息/鉴权）
#   agent signing   请求签名与防重放（HMAC + nonce + 时钟窗）
#   mode switch     模式开关与降级回路（Issue #37；附变异验证）
#   work pool       接单池（原子领取 / 优先级调度 / 租约回收 / 托管开关）
#   branch conv     分支收束（默认分支落点 / 独有内容 / PR 合并真相；需要远端）
#   repro scripts   上游差距 D 复现脚本（需要上游 local-agent）
#
# 本脚本只做三件事：**跑它们、报结果、给退出码**。
# 不做断言——断言在各自的信号灯里，避免同一件事两处口径。
#
# 用法：
#   bash tests/test_all.sh                    # 自动探测上游
#   GAPD_LOCAL_AGENT=/path/to/local-agent bash tests/test_all.sh
#
# 退出码：全绿 0；有红 1；只有「跳过」也 0（但会显式打印跳过了什么）。
# ============================================================
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PY:-python3}"
red=0

line() { printf '%s\n' "------------------------------------------------------------"; }

echo "本仓：$ROOT"
echo "python：$($PY -V 2>&1)"

# ---------- 1. 探测上游 local-agent ----------
# 口径与管理台一致（admin/source.py）：显式 env 优先，指到非 local-agent 就是「无源」。
LA="${GAPD_LOCAL_AGENT:-}"
src_desc=""
if [ -n "$LA" ]; then
  if [ -f "$LA/run.py" ]; then
    src_desc="显式指定：$LA"
  else
    src_desc="显式指定了 $LA，但它不像 local-agent（缺 run.py）→ 按无源处理"
    LA=""
  fi
elif [ -f "$ROOT/local-agent/run.py" ]; then
  LA="$ROOT/local-agent"
  src_desc="自动发现：$LA"
else
  src_desc="未找到上游 local-agent（管理台会走无源降级；repro 脚本会跳过）"
fi
echo "上游 local-agent：$src_desc"

# ---------- 2. 三套信号灯 ----------
# 每套：跑一次、取退出码、把尾部输出留给人看。
run_suite() {
  local name="$1"; shift
  local log
  log="$(mktemp /tmp/test_all.XXXXXX.log)"
  echo ""
  line
  echo "▶ $name"
  line
  if "$@" > "$log" 2>&1; then
    grep -E "结果：|==== ✅|PASS$" "$log" | tail -2
    echo "  → GREEN"
  else
    echo "  → RED，尾部输出："
    tail -20 "$log" | sed 's/^/    /'
    red=1
  fi
  rm -f "$log"
}

run_suite "管理台信号灯（admin console）" bash tests/test_admin_console.sh
run_suite "信息契约信号灯（wire v1 + 指令正则）" bash tests/test_agent_contract.sh
run_suite "Agent 网关信号灯（gateway）" bash tests/test_agent_gateway.sh
run_suite "请求签名信号灯（signing + 防重放）" bash tests/test_agent_signing.sh
run_suite "模式开关信号灯（自动派单开关 + 降级回路）" bash tests/test_mode_switch.sh
run_suite "模式开关变异验证（断言在不在断言）" bash tests/.mode_mutations.sh
run_suite "接单池信号灯（原子领取 + 优先级调度 + 租约回收）" bash tests/test_work_pool.sh
run_suite "分支收束信号灯（默认分支落点 + 分支独有内容 + PR 合并真相）" bash tests/test_branch_convergence.sh

# ---------- 3. 上游复现脚本（有上游才跑） ----------
echo ""
line
echo "▶ 上游差距 D 复现脚本"
line
if [ -z "$LA" ]; then
  echo "  ⏭  SKIP：没找到上游 local-agent，这 14 支脚本打的是上游代码，无法在此跑。"
  echo "     要跑就先把上游克隆到本仓同级目录，或设 GAPD_LOCAL_AGENT 指过去："
  echo "       git clone https://cnb.cool/dongdongxiaozu/dongjiagoushi.git"
  echo "       GAPD_LOCAL_AGENT=\"\$PWD/../dongjiagoushi/local-agent\" bash tests/test_all.sh"
  echo "     注意：脚本口径以 README-REPRO.md §4 的 e087f5f 基线为准，别拿 main 当基线比。"
else
  export GAPD_LOCAL_AGENT="$LA"
  n_pass=0; n_fail=0; n_skip=0
  for s in hotpath_lock stress race toctou conflict_pollution conflicts_blind \
           branch tx_base update_entity legacy_conflict ddl_pending \
           pg_tx_path pg_tx_semantics pg_tx_concurrency; do
    "$PY" "scripts/repro_gapD_$s.py" > /dev/null 2>&1
    rc=$?
    case $rc in
      0) echo "  ✅ PASS $s"; n_pass=$((n_pass+1)) ;;
      2) echo "  ⏭  SKIP $s（环境未就绪，如缺 sqlalchemy）"; n_skip=$((n_skip+1)) ;;
      *) echo "  ❌ FAIL $s（rc=$rc）"; n_fail=$((n_fail+1)) ;;
    esac
  done
  echo "  ---- 脚本：$n_pass PASS / $n_fail FAIL / $n_skip SKIP ----"
  if [ "$n_fail" -gt 0 ]; then
    # 不静默绿：有 FAIL 就红，但要说清「这是预期」——否则下一位会去查本仓的 bug，
    # 而真正要做的是给上游打 patch。红是事实，「怎么读这个红」是另一回事。
    echo "  ⚠️  这些脚本的 PASS 依赖**上游已打上 P1..P7 / M1..M6 / CP1-b / M5-A 批次**。"
    echo "     未打批次的上游跑出 FAIL 是**预期结果**——它证的是「缺陷还在」，不是「本仓坏了」。"
    echo "     口径唯一源：README-REPRO.md §4 的矩阵（基线 e087f5f），别拿上游 main 当基线比。"
    red=1
  fi
fi

# ---------- 4. 结论 ----------
echo ""
line
if [ "$red" -eq 0 ]; then
  echo "✅ 全绿（跳过项已显式打印——没跑就说没跑，不静默绿）"
  exit 0
fi
echo "❌ 有红灯，见上面各套的尾部输出"
echo "   两类红的读法不同，别混："
echo "   · 信号灯红（管理台/契约/网关/签名）→ 本仓代码坏了，要修代码"
echo "   · 分支收束红 → 默认分支没收到合并、或有分支带独有内容，要动的是分支（合/删/改默认分支），不是代码"
echo "   · repro 脚本红 → 上游没打 patch，缺陷还在（脚本是复现器，不是自测）"
exit 1
