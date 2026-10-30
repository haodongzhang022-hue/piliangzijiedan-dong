#!/usr/bin/env bash
# ============================================================
# 模式开关信号灯（Issue #37）
# ------------------------------------------------------------
# 验的是「开不开这个模式」这件事本身，和它的降级回路。
# 七组：
#   1 默认安全侧        默认是 manual 且自持；上游挂了也只有 auto 会掉
#   2 开关              三模式可切；不认识的模式硬拒（不猜）
#   3 降级              **连续** N 次失败才降；单次失败不掉
#   4 不攒旧账          manual 下失败不记失败账（否则一开 auto 就掉）
#   5 只降不升          探针恢复后仍停在 manual，恢复要人点头
#   6 自持              执行臂缺席时 manual 仍完整可用（这是 #37 的核心诉求）
#   7 权限与留痕        切模式要 operator；切换与降级都进审计
#   8 常驻也转          探针不能只在「有人来看」时跑（tick 节流驱动降级回路）
#   9 口径一致          off 真的停摆（含存量投递）；reset 之后不再假装「刚降下来」；探针分得清本机
#  10 挂上去了吗        第 8 组验的是 `tick()` 这个方法；这组验**请求路径真的调了它**，
#                       且调用点在 signature 之后、authorize 之前（顺序也是行为）
#  11 响了有人听见吗    降级/恢复真的会自己出网；通知失败不改判定；地址脱敏
#  12 旧结论不冒充现状  探针结果有保质期：过期的「通」不许给现状作保（结论对 ≠ 还有效）
# 探针是**注入的**（假探针），所以「降级」可被验证，不用等真故障。
# 无需网络、无需上游 local-agent。
# ============================================================
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PY:-python3}"
pass=0; fail=0

ok()  { echo "  ✅ $1"; pass=$((pass+1)); }
bad() { echo "  ❌ $1"; fail=$((fail+1)); }

TMPDB="$(mktemp -u /tmp/gw_mode.XXXXXX.sqlite3)"
export GATEWAY_DB="$TMPDB"
cleanup() { rm -f "$TMPDB"*; }
trap cleanup EXIT

echo "== 第 1 组：默认安全侧 =="

$PY - <<'EOF'
from admin.gateway.store import Store
from admin.gateway.mode import ModeRuntime, MODES, DEFAULT_MODE, SELF_CONTAINED
st = Store()
m = ModeRuntime(st)
s = m.status()
print("MODE", s["mode"])
print("STANDING", s["standing"])
print("MODES", ",".join(s["modes"]))
print("SELF", ",".join(s["self_contained"]))
print("DEFAULT", s["default"])
EOF

out=$(GATEWAY_DB="$TMPDB" $PY -c "
from admin.gateway.store import Store
from admin.gateway.mode import ModeRuntime, DEFAULT_MODE
print(ModeRuntime(Store()).get()); print(DEFAULT_MODE)
")
echo "$out" | grep -qx "manual" && ok "1.1 默认模式是 manual（安全侧，不默认自动派单）" \
  || bad "1.1 默认模式不是 manual：$out"

grep -q 'DEFAULT_MODE = "manual"' admin/gateway/mode.py \
  && ok "1.2 默认值写在代码里（可被 grep 到，不是运行期算出来的）" \
  || bad "1.2 找不到默认值常量"

# 执行臂缺席时：manual/off 自持，auto 不自持
GATEWAY_EXEC_ARM="" $PY - <<'EOF' | grep -qx "OK" && echo "SELF_OK" > /dev/null
from admin.gateway.store import Store
from admin.gateway.mode import ModeRuntime
st = Store()
m = ModeRuntime(st)
m.switch("manual", actor="t")
s1 = m.status()["standing"]
m.switch("off", actor="t")
s2 = m.status()["standing"]
m.switch("auto", actor="t")
s3 = m.status()["standing"]
print("OK" if (s1 and s2 and not s3) else f"BAD {s1} {s2} {s3}")
EOF
if GATEWAY_EXEC_ARM="" $PY -c "
from admin.gateway.store import Store
from admin.gateway.mode import ModeRuntime
m = ModeRuntime(Store()); m.switch('manual', actor='t'); a=m.status()['standing']
m.switch('off', actor='t'); b=m.status()['standing']
m.switch('auto', actor='t'); c=m.status()['standing']
print('OK' if (a and b and not c) else 'BAD %s %s %s' % (a,b,c))
" | grep -qx "OK"; then
  ok "1.3 执行臂缺席：manual/off 自持，auto 不自持（这正是 Issue #37 的分工）"
else
  bad "1.3 自持判定错了（manual/off 应自持，auto 不应）"
fi

echo "== 第 2 组：开关 =="

$PY -c "
from admin.gateway.store import Store
from admin.gateway.mode import ModeRuntime
m = ModeRuntime(Store())
for x in ('auto','manual','off','manual'):
    print(m.switch(x, actor='t')['mode'])
" > /tmp/mode.switch.out 2>&1
if [ "$(cat /tmp/mode.switch.out)" = "$(printf 'auto\nmanual\noff\nmanual')" ]; then
  ok "2.1 三模式来回切都落到位"
else
  bad "2.1 切换没落到位：$(cat /tmp/mode.switch.out)"
fi

$PY -c "
from admin.gateway.store import Store
from admin.gateway.mode import ModeRuntime
m = ModeRuntime(Store())
try:
    m.switch('turbo', actor='t')
    print('NORAISE')
except ValueError as e:
    print('RAISE', 'turbo' in str(e))
" | grep -q "RAISE True" \
  && ok "2.2 不认识的模式硬拒（ValueError，带可选项），不静默兜底" \
  || bad "2.2 不认识的模式没被拒"

# 库里的值被手改成垃圾 → 回默认，不沿用
$PY -c "
from admin.gateway.store import Store
from admin.gateway.mode import ModeRuntime, K_MODE
st = Store(); m = ModeRuntime(st)
st.meta_set(K_MODE, 'garbage')
print(m.get())
" | grep -qx "manual" \
  && ok "2.3 库里被手改成垃圾值 → 回默认 manual（不沿用垃圾）" \
  || bad "2.3 垃圾值被沿用了"

echo "== 第 3 组：降级（连续失败才降） =="

cat > /tmp/mode_probe.append.py <<'EOF'
import sys
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
state = {"ok": False}
gw = Gateway(Store(), probe=lambda: (state["ok"], "通" if state["ok"] else "断了"))
gw.mode_switch("auto", actor="t")
r1 = gw.mode.probe(); print("A", r1["mode"], r1["tripped"], r1["streak"])
r2 = gw.mode.probe(); print("B", r2["mode"], r2["tripped"], r2["streak"])
state["ok"] = True
r3 = gw.mode.probe()
# 断言读**落库的真实值**，不读探针返回值：返回值里的 streak 是分支里写死的 0，
# 拿它验「清零」= 自己验自己（变异 M3 就这么漏过去的）。
print("C", r3["mode"], r3["tripped"], gw.mode.status()["fail_streak"])
EOF
export GATEWAY_MODE_TRIP_AFTER=3
out=$($PY /tmp/mode_probe.append.py)
echo "$out" | grep -q "^A auto False 1" \
  && ok "3.1 失败 1 次：仍是 auto（单次抖动不停机）" \
  || bad "3.1 第 1 次失败就掉了：$(echo "$out"|tr '\n' ' ')"
echo "$out" | grep -q "^B auto False 2" \
  && ok "3.2 失败 2 次（未到阈值 3）：仍是 auto" \
  || bad "3.2 未到阈值就掉了"
echo "$out" | grep -q "^C auto False 0" \
  && ok "3.3 中间成功一次 → 计数清零（连续才算数，累计不算）" \
  || bad "3.3 成功后计数没清零"

cat > /tmp/mode_probe.trip.py <<'EOF'
import sys
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, "断了"))
gw.mode_switch("auto", actor="t")
for i in range(3):
    r = gw.mode.probe()
st = gw.mode.status()
print("MODE", st["mode"]); print("TRIPPED", r["tripped"])
print("DEGRADED", st["degraded"]); print("SETBY", st["set_by"])
print("REASON", st["reason"])
EOF
out=$($PY /tmp/mode_probe.trip.py)
echo "$out" | grep -qx "MODE manual" && ok "3.4 连续 3 次失败 → 自动降到 manual" \
  || bad "3.4 到阈值没降级：$(echo "$out"|tr '\n' ' ')"
echo "$out" | grep -qx "DEGRADED True" && ok "3.5 降级后 degraded=true（掉下来的和人切的要分得开）" \
  || bad "3.5 degraded 没标出来"
echo "$out" | grep -qx "SETBY auto-trip" && ok "3.6 切换者记为 auto-trip（不是 operator，追得回原因）" \
  || bad "3.6 set_by 没记成 auto-trip"
echo "$out" | grep -q "REASON .*执行臂连续 3 次不可用（阈值 3）" && ok "3.7 降级理由可读（说清几次、阈值多少；前缀是时间锚点）" \
  || bad "3.7 降级理由不可读：$(echo "$out"|grep REASON)"

echo "== 第 4 组：不攒旧账 =="

cat > /tmp/mode_probe.side.py <<'EOF'
import sys
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, "断了"))
# manual 下反复体检（失败），不该攒计数
for _ in range(5):
    gw.mode.probe()
print("STREAK", gw.mode.status()["fail_streak"])
gw.mode_switch("auto", actor="t")
r = gw.mode.probe()
print("AFTER", r["mode"], r["tripped"], r["streak"])
EOF
export GATEWAY_MODE_TRIP_AFTER=3
out=$($PY /tmp/mode_probe.side.py)
echo "$out" | grep -qx "STREAK 0" \
  && ok "4.1 manual 下体检失败 5 次，失败计数仍为 0（不攒欠账）" \
  || bad "4.1 manual 下攒了欠账：$(echo "$out"|grep STREAK)"
echo "$out" | grep -q "^AFTER auto False 1" \
  && ok "4.2 切到 auto 后第一次失败只算 1（不会一开就掉）" \
  || bad "4.2 切到 auto 立刻掉了：$(echo "$out"|grep AFTER)"

echo "== 第 5 组：只降不升 =="

cat > /tmp/mode_probe.heal.py <<'EOF'
import sys
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
state = {"ok": False}
gw = Gateway(Store(), probe=lambda: (state["ok"], "x"))
gw.mode_switch("auto", actor="t")
for _ in range(3):
    gw.mode.probe()          # 掉下来
state["ok"] = True           # 执行臂修好了
for _ in range(5):
    gw.mode.probe()          # 连着好 5 次
print("STILL", gw.mode.get())
gw.mode_switch("auto", actor="t")
print("RESTORED", gw.mode.get())
EOF
export GATEWAY_MODE_TRIP_AFTER=3
out=$($PY /tmp/mode_probe.heal.py)
echo "$out" | grep -qx "STILL manual" \
  && ok "5.1 探针恢复后**仍停在 manual**（不自己升回 auto）" \
  || bad "5.1 自己升回 auto 了（人没点头）：$(echo "$out"|grep STILL)"
echo "$out" | grep -qx "RESTORED auto" \
  && ok "5.2 人点头（切 auto）后能恢复" \
  || bad "5.2 人点头也恢复不了"

echo "== 第 6 组：自持（Issue #37 的核心诉求） =="

# 执行臂完全不通的情况下，manual 模式的网关业务照常（注册/触发/查）
GATEWAY_EXEC_ARM="http://127.0.0.1:1/never" $PY -c "
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store())
gw.mode_switch('manual', actor='t')
r = gw.register({'name':'arch','project':'piliangzijiedan-dong','endpoint':'http://ok.example/h'})
print('REG', r['ok'])
t = gw.trigger('task.created', {'x':1})
print('TRIG', t['ok'])
p = gw.mode.probe()        # 执行臂不通
print('PROBE', p['ok'], gw.mode.get())
" > /tmp/mode.self.out 2>&1
grep -qx "REG True" /tmp/mode.self.out && grep -qx "TRIG True" /tmp/mode.self.out \
  && ok "6.1 执行臂不通时，manual 下注册/触发照常（本仓自持，不连坐）" \
  || bad "6.1 执行臂不通把业务带崩了：$(cat /tmp/mode.self.out|tr '\n' ' ')"
grep -q "^PROBE False manual" /tmp/mode.self.out \
  && ok "6.2 执行臂不通只报事实，不改模式（manual 下不降级——已经在安全侧了）" \
  || bad "6.2 manual 被误降/误改：$(grep PROBE /tmp/mode.self.out)"

# 探针自己抛错不能把网关带崩
cat > /tmp/mode_probe.boom.py <<'EOF'
import sys
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
def boom():
    raise RuntimeError("探针炸了")
gw = Gateway(Store(), probe=boom)
r = gw.mode_probe()          # 业务方法（返回 mode 状态），不是 runtime 的裸探针
print("OK", r["ok"], "detail_has", "探针自身抛错" in r["mode"]["last_probe"]["detail"],
      "probe_ok", r["mode"]["probe"]["ok"])
EOF
out=$($PY /tmp/mode_probe.boom.py)
echo "$out" | grep -q "^OK True detail_has True probe_ok False$" \
  && ok "6.3 探针自己抛错 → 当成一次失败，但接口不崩、原因如实记" \
  || bad "6.3 探针抛错带崩了接口：$out"

echo "== 第 7 组：权限与留痕 =="

$PY - <<'EOF' > /tmp/mode.auth.out 2>&1
import sys
sys.path.insert(0, '.')
from admin.gateway.api import build_router
r, gw = build_router()
for x in r.describe():
    if "/mode" in x["path"]:
        print(x["method"], x["path"], x["level"])
EOF
n=$(grep -c "operator" /tmp/mode.auth.out)
[ "$n" -ge 4 ] && ok "7.1 /mode 四个接口全要 operator（能停机器的手，门槛要在治理面）" \
  || bad "7.1 /mode 有接口没盖 operator：$(cat /tmp/mode.auth.out|tr '\n' ' ')"
grep -q "GET /api/v1/mode operator" /tmp/mode.auth.out \
  && ok "7.2 读模式也要 operator（「自动派单开没开」属于治理态势）" \
  || bad "7.2 读模式没盖 operator"

cat > /tmp/mode.audit.py <<'EOF'
import sys
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, "断了"))
gw.mode_switch("auto", actor="op1")
for _ in range(3):
    gw.mode.probe()
rows = gw.audit_tail(50)["audit"]
acts = [r["action"] for r in rows]
print("SWITCH", "mode.switch" in acts)
print("TRIP", "mode.trip" in acts)
sw = [r for r in rows if r["action"] == "mode.switch"][0]
print("ACTOR", sw["actor"])
tr = [r for r in rows if r["action"] == "mode.trip"][0]
print("TRIPACTOR", tr["actor"])
EOF
export GATEWAY_MODE_TRIP_AFTER=3
out=$($PY /tmp/mode.audit.py)
echo "$out" | grep -qx "SWITCH True" && echo "$out" | grep -qx "TRIP True" \
  && ok "7.3 切换与自动降级都进审计（降级不是悄悄发生的）" \
  || bad "7.3 审计缺记录：$(echo "$out"|tr '\n' ' ')"
echo "$out" | grep -qx "ACTOR op1" && echo "$out" | grep -qx "TRIPACTOR auto-trip" \
  && ok "7.4 审计里分得清「人切的」和「机器降的」（actor 不同）" \
  || bad "7.4 审计 actor 分不清"

# 阈值不许设成 0（0 = 关掉保护，而「关掉保护」与「没触发」长得一样）
# 必须把 env 摘掉：`trip_after` 是 env 优先，留着 3 的话测的是 env 不是库
env -u GATEWAY_MODE_TRIP_AFTER $PY -c "
from admin.gateway.store import Store
from admin.gateway import mode
st = Store()
st.meta_set(mode.K_TRIP, '0')
print(mode.trip_after(st))
" | grep -qx "3" \
  && ok "7.5 阈值设成 0 → 回默认 3（不允许悄悄关掉保护）" \
  || bad "7.5 阈值 0 被接受了"

echo "== 第 8 组：常驻也转（降级回路不能只在有人看时才转） =="

# 8.1/8.2：tick 会跑探针，且**按间隔节流**
export GATEWAY_MODE_TRIP_AFTER=3
export GATEWAY_MODE_TICK_SEC=60
cat > /tmp/mode_tick.py <<'EOF'
import os, sys, time
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, "断了"))
gw.mode_switch("auto", actor="t")
r1 = gw.mode.tick()          # 第一次：间隔到了，真跑
r2 = gw.mode.tick()          # 立刻再来：被节流
print("TICK1", r1 is not None and r1["streak"])
print("TICK2", r2 is None)
# 8.2b 节流必须**两条路都拦**：`tick()`（进程内）和 `tick_async()`（请求路径）。
#       请求路径上先问一句 `needs_tick()` 再派线程，那一句如果恒真，探针就变成
#       按请求数拨上游 —— 另换一个库，免得读到上一条刚写下的节流位。
os.environ["GATEWAY_DB"] = os.environ["GATEWAY_DB"] + ".async"
gw2 = Gateway(Store(), probe=lambda: (False, "断了"))
gw2.mode_switch("auto", actor="t")
gw2.mode.tick()                       # 先同步探一次，把节流位踏实落下
print("ASYNC1", gw2.mode.tick_async())  # 请求路径：间隔没到 → 不该派
from admin.gateway import mode as M2
gw2.store.meta_set(M2.K_TICKED, "0")    # 把节流位归零 = 间隔到了
print("ASYNC3", gw2.mode.tick_async())  # 该派（否则这一层根本没驱动探针）
# 节流把时间拨到「上一轮之前」也不该绕过（只认落后，不认倒退）
st = gw.mode.status()
print("STREAK", st["fail_streak"])
EOF
out=$(GATEWAY_DB="${TMPDB}.tick" GATEWAY_MODE_TRIP_AFTER=3 GATEWAY_MODE_TICK_SEC=60 $PY /tmp/mode_tick.py)
echo "$out" | grep -qx "TICK1 1" \
  && ok "8.1 tick() 会真的跑探针（不是空转）" \
  || bad "8.1 tick 空转：$(echo "$out"|tr '\n' ' ')"
echo "$out" | grep -qx "TICK2 True" \
  && ok "8.2 tick() 按间隔节流（请求路径上不能每次请求都拨上游）" \
  || bad "8.2 没节流：$(echo "$out"|tr '\n' ' ')"
echo "$out" | grep -qx "ASYNC1 False" && echo "$out" | grep -qx "ASYNC3 True" \
  && ok "8.2b 请求路径上也按间隔节流：间隔没到不派，到了才派（不是按请求数拨上游）" \
  || bad "8.2b 请求路径上没节流，按请求数拨上游：$(echo "$out"|tr '\n' ' ')"

# 8.3：tick 的**落库效应** = 没人来看也会降级。这是「半夜挂了挂到早上」那一坑。
# 注意：从 8 组起，每个用例显式带自己的 GATEWAY_DB。原因是踩过 ——
# 这组里有一条把模式切到 manual 之后，后面的用例若共用默认库 `.gateway/`，
# 就会「一上来就已在 manual」，把 8.3 验的东西换成另一件事（假绿灯/假红灯各一次）。
cat > /tmp/mode_tick_trip.py <<'EOF'
import sys, time
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway import mode as M
gw = Gateway(Store(), probe=lambda: (False, "断了"))
gw.mode_switch("auto", actor="t")
tripped_at = None
for i in range(3):
    r = gw.mode.tick()
    if r and r.get("tripped"):
        tripped_at = i + 1
    gw.store.meta_set(M.K_TICKED, "0")   # 把节流闸门放开 = 模拟「下一个间隔到了」
# 这里**只调 get()**（不跑探针、不看页面）：模式必须已经掉下来了
print("MODE", gw.mode.get())
print("TRIPPED_AT", tripped_at)
EOF
out=$(GATEWAY_DB="${TMPDB}.tript" GATEWAY_MODE_TRIP_AFTER=3 GATEWAY_MODE_TICK_SEC=60 $PY /tmp/mode_tick_trip.py)
echo "$out" | grep -qx "MODE manual" && echo "$out" | grep -qx "TRIPPED_AT 3" \
  && ok "8.3 只靠 tick（没人打开页面）也能自动降级 —— 常驻形态下回路会自己转" \
  || bad "8.3 tick 没驱动降级：$(echo "$out"|tr '\n' ' ')"

# 8.4：tick 间隔设 0 = 关掉自动探针，但**不影响手动体检与入口驱动**
env GATEWAY_DB="${TMPDB}.tick0" GATEWAY_MODE_TICK_SEC=0 GATEWAY_MODE_TRIP_AFTER=5 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode_switch('auto', actor='t')
print('TICK', gw.mode.tick() is None)
print('PROBE', gw.mode.probe()['streak'])
" > /tmp/mode.tick0.out 2>&1
grep -qx "TICK True" /tmp/mode.tick0.out && grep -qx "PROBE 1" /tmp/mode.tick0.out \
  && ok "8.4 间隔 0 = 不在请求路径上自动探；手动入口照常（关掉自动 ≠ 关掉保护）" \
  || bad "8.4 间隔 0 的处理不对：$(cat /tmp/mode.tick0.out|tr '\n' ' ')"

# 8.5：tick 抛错不能带崩请求路径
cat > /tmp/mode_tick_boom.py <<'EOF'
import sys
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway import mode as M
gw = Gateway(Store(), probe=lambda: (False, "断了"))
# ① 探针炸：probe 自己兜（记成一次失败），tick 照常返回
print("PROBE_BOOM", gw.mode.tick() is not None)
gw.store.meta_set(M.K_TICKED, "0")
# ② probe 整段炸（存储层坏）：tick 的外层兜底必须吞掉，不能抛给 HTTP 请求
gw.mode.probe = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("存储层炸了"))
try:
    print("TICK_SURVIVED", gw.mode.tick() is None)
except Exception as e:
    print("RAISED", type(e).__name__)
EOF
out=$(GATEWAY_DB="${TMPDB}.boom" GATEWAY_MODE_TICK_SEC=60 $PY /tmp/mode_tick_boom.py 2>&1 | tail -2)
echo "$out" | grep -qx "PROBE_BOOM True" && echo "$out" | grep -qx "TICK_SURVIVED True" \
  && ok "8.5 tick 自身出错 → 吞掉，不往请求路径上抛（探针坏了不能让注册失败）" \
  || bad "8.5 tick 抛到了调用方：$out"

echo "== 第 9 组：口径一致（文档说的和机器做的是同一件事） =="

# 9.1：off 真的停摆（文档写「连人工闸门也停」，那就得真停）
GATEWAY_DB="${TMPDB}.off" $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, 'x'))
r = gw.register({'name':'a1','project':'p','endpoint':'http://ok.example/h'})
print('STATE', r['agent']['state'])       # 规则先判，别假设它一注册就 active
gw.activate(r['agent']['agent_id'], actor='t')
# 没有订阅就没有扇出对象 —— 「off 没停」和「本来就没收到人」会长得一样。
# 这条订阅必须显式建，否则 9.1 验的是空集合，永远 0。
gw.subscribe(r['agent']['agent_id'], '*', actor='t')
gw.mode_switch('manual', actor='t')
n_manual = gw.trigger('task.created', {'x':1})['dispatched']
gw.mode_switch('off', actor='t')
r = gw.trigger('task.created', {'x':1})
acts = [a['action'] for a in gw.audit_tail(50)['audit']]
print('MANUAL', n_manual)
print('OFF', r['dispatched'], r.get('blocked'))
print('AUDIT', 'event.trigger.blocked' in acts)
" > /tmp/mode.off.out 2>&1
grep -q "^MANUAL 1" /tmp/mode.off.out && grep -qx "OFF 0 True" /tmp/mode.off.out \
  && ok "9.1 off 下扇出为 0（manual 照常 1）—— 文档与行为同口径" \
  || bad "9.1 off 没真停：$(cat /tmp/mode.off.out|tr '\n' ' ')"
grep -qx "AUDIT True" /tmp/mode.off.out \
  && ok "9.2 停摆也留痕（事件触发了但没人收到，不能是静默的）" \
  || bad "9.2 停摆没留痕：$(cat /tmp/mode.off.out|tr '\n' ' ')"

# 9.3：reset 之后不再假装「这是刚自动降下来的」
cat > /tmp/mode.ack.py <<'EOF'
import sys
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, "断了"))
gw.mode_switch("auto", actor="t")
for _ in range(3):
    gw.mode.probe()
print("BEFORE", gw.mode.status()["degraded"], gw.mode.status()["set_by"])
r = gw.mode_reset(actor="op1")["mode"]
print("AFTER", r["degraded"], r["set_by"])
print("MODE", r["mode"])          # 只降不升：模式本身不动
EOF
out=$(GATEWAY_DB="${TMPDB}.ack" GATEWAY_MODE_TRIP_AFTER=3 $PY /tmp/mode.ack.py)
echo "$out" | grep -qx "BEFORE True auto-trip" \
  && ok "9.3 降级后 degraded=true、set_by=auto-trip（先确认前提成立）" \
  || bad "9.3 降级标记没起来：$(echo "$out"|tr '\n' ' ')"
echo "$out" | grep -qx "AFTER False auto-trip-acked" \
  && ok "9.4 人确认过（reset）→ 不再红着喊「刚降下来」（提示变噪音就没人看了）" \
  || bad "9.4 reset 后还在假装刚降级：$(echo "$out"|tr '\n' ' ')"
echo "$out" | grep -qx "MODE manual" \
  && ok "9.5 确认 ≠ 恢复：模式仍停在 manual（只降不升，恢复要显式切 auto）" \
  || bad "9.5 reset 把模式也改了：$(echo "$out"|tr '\n' ' ')"

# 9.6：降级理由带时间锚点（不写时间的理由，翻审计还得对时区）
GATEWAY_DB="${TMPDB}.stamp" GATEWAY_MODE_TRIP_AFTER=3 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode_switch('auto', actor='t')
for _ in range(3): gw.mode.probe()
st = gw.mode.status()
import re
print('STAMPED', bool(re.match(r'^\[\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\] ', st['reason'])))
print('AT', bool(st['reason_at']))
" > /tmp/mode.stamp.out 2>&1
grep -qx "STAMPED True" /tmp/mode.stamp.out && grep -qx "AT True" /tmp/mode.stamp.out \
  && ok "9.6 降级理由带时间锚点（人排障不用再对时区）" \
  || bad "9.6 理由没有时间锚点：$(cat /tmp/mode.stamp.out|tr '\n' ' ')"

# 9.7：探针分得清「本机端口通」和「上游可达」
$PY -c "
import sys, socket, threading; sys.path.insert(0,'.')
s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen(1)
port = s.getsockname()[1]
threading.Thread(target=lambda: s.accept(), daemon=True).start()
import os; os.environ['GATEWAY_EXEC_ARM'] = 'http://127.0.0.1:%d' % port
from admin.gateway.store import Store
from admin.gateway.mode import ModeRuntime
ok, detail, kind = ModeRuntime(Store())._normalize(ModeRuntime(Store())._default_probe())
print('OK', ok); print('KIND', kind)
print('HONEST', '不证明上游在跑' in detail)
" > /tmp/mode.local.out 2>&1
grep -qx "OK True" /tmp/mode.local.out && grep -qx "KIND local" /tmp/mode.local.out && grep -qx "HONEST True" /tmp/mode.local.out \
  && ok "9.7 执行臂地址指向本机 → kind=local 且明说「不证明上游在跑」（不谎报健康）" \
  || bad "9.7 本机地址被当成上游健康：$(cat /tmp/mode.local.out|tr '\n' ' ')"

echo "== 第 10 组：挂上去了吗（tick 必须真的被请求路径调用，且在正确的层） =="

# 这一组的来历：上一轮 8.1–8.5 全是直接 `gw.mode.tick()`，一条都没走 router。
# 结果「把整个 mode_tick 中间件删掉」这套信号灯照样全绿 ——
# 验的是方法，不是「中间件真的调了它」。断言正确 ≠ 断言在断言。
#
# 做法：塞一个假探针，看**经过 dispatch() 之后**库里的探针痕迹变没变。
# 每条用独立 GATEWAY_DB，避免「上一条改了模式、下一条在另一个模式上跑」。

cat > /tmp/mode_route.py <<'EOF'
import os, sys, time, threading
sys.path.insert(0, '.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway.api import build_router
from admin.gateway import mode as M

# 用**真实的**内置开发默认令牌：写一个假的（如 optest）会被 authenticate 认成匿名，
# 于是「带令牌那条」和「不带令牌那条」验的其实是同一件事（这一条自己也栽过一次）。
from admin.gateway.auth import DEFAULT_OPERATOR_TOKEN
OP = {"X-Operator-Token": DEFAULT_OPERATOR_TOKEN}

def await_tick(gw, timeout=5.0):
    """等旁路线程把 ticked_at 落库。

    `mode_tick` 走的是 `tick_async()` —— 探针不能占着请求线程（单进程
    `http.server` 下，执行臂一卡每个请求都白等一个 300ms 超时）。所以「请求
    回来了」不再等于「账记完了」，断言要等这一笔，不能立刻读。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if float(gw.store.meta_get("mode.ticked_at", "0") or 0) > 0:
                return True
        except (TypeError, ValueError):
            return False
        time.sleep(0.02)
    return False


def fresh(tag):
    # 每条用例一个**本次运行专属**的库：原来写死成 `/tmp/gw_mode.<tag>.sqlite3`，
    # 上一轮跑剩的文件会让这一轮的第一个 `register()` 走**幂等命中**分支
    # （`credential: null`），于是「拿 agent 钥匙打 operator 路由」那条用例
    # 变成拿空凭据打 —— 报出来是 10.2/10.3/10.5/10.6 一起红，
    # 而真正的错因是「上一轮的库没删」。跨运行泄漏状态 = 不可复现的红。
    import tempfile
    _fd, _path = tempfile.mkstemp(prefix=f"gw_mode.{tag}.", suffix=".sqlite3")
    os.close(_fd)
    os.unlink(_path)          # 让 Store() 自己建，别留一个空文件
    os.environ["GATEWAY_DB"] = _path
    gw = Gateway(Store(), probe=lambda: (True, "通"))
    r, gw = build_router(gw)
    # 上一轮每条用例共用同一份「节流闸门」时踩过假绿灯：这里每条显式清干净，
    # 否则「10.1 刚探过」会把 10.2/10.3 的 tick 节流掉，看起来像「没驱动」。
    gw.store.meta_set(M.K_TICKED, "0")
    return r, gw

# 10.4 匿名（未认证）请求不许驱动探针。**放在最前面跑**：它原来是最后一条，
#      前面的用例已经把节流位写上过，「匿名不驱动」是在一个刚被写过的库上判的 ——
#      只能靠 fresh() 清位才勉强成立。改到最前面，判定不再依赖别人留下的干净。
r, gw = fresh("route_anon")
r3 = r.dispatch("GET", "/api/v1/meta", {}, None, {})
print("ANON", r3.status)
# tick 在旁路线程里跑：断言「没被驱动」必须**等一小会儿**再说，否则验的是
# 「线程还没跑到」，谁都不会红（这一条已经因此假绿过一次）。
time.sleep(0.5)
print("TICKED_ON_ANON", float(gw.store.meta_get(M.K_TICKED, "0") or 0) > 0)

# 10.13 请求不等探针：探针故意慢（0.3s，等于最坏情况下的建连超时），
#       请求必须在它之前返回 —— 否则执行臂一卡，整条请求路径跟着卡。
r, gw = fresh("route_async")
slow = threading.Event()
def slow_probe():
    slow.wait(5)          # 卡住，等断言结束再放行
    return (True, "通")
gw.mode._probe = slow_probe
gw.store.meta_set(M.K_TICKED, "0")
# 请求在**另一个线程**里发：旁路探针一旦是守护线程，解释器退出时会 join 它，
# 于是「主线程卡了 5 秒」是解释器等的，不是请求等的 —— 不分开就测不出是谁在等。
# 打的是**不读模式状态**的 `/agents`：`/health` 会经 `security_posture` 读
# `status()`，而 status 要拿 `_lock` —— 旁路探针正握着它。那条路径本来就该等
# （快照不能读一半），拿它验「请求不等探针」验的是别的东西。
res = {}
def _send():
    t = time.time()
    res["resp"] = r.dispatch("GET", "/api/v1/agents", {}, None, dict(OP))
    res["elapsed"] = time.time() - t
th = threading.Thread(target=_send)
th.start()
th.join(3)
print("ASYNC_STATUS", (res.get("resp").status if res.get("resp") else 0))
print("ASYNC_ELAPSED_OK", res.get("elapsed", 99) < 1.0)
print("ASYNC_SLOW_PROBE_PENDING", not slow.is_set())
slow.set()
th.join()

# 10.1 通过路由打一次 GET /mode（合法令牌）→ tick 真的转 => 库里有 ticked_at
r, gw = fresh("route_ok")
gw.store.meta_set(M.K_TICKED, "0")
r0 = r.dispatch("GET", "/api/v1/mode", {}, None, dict(OP))
print("STATUS", r0.status)
print("TICKED", await_tick(gw))
# 10.13 探针不能占着请求线程：执行臂卡住时，请求该按自己的节奏返回。
#       判据是「请求已返回，但账还没记完」——反过来读就是「tick 是异步的」。
print("TICKED_IMMEDIATELY", float(gw.store.meta_get(M.K_TICKED, "0") or 0) > 0)

# 10.2 认出了身份、但**权限不够**（agent 去打 operator 路由 → authorize 401）→ tick 仍然要转。
#      这正是上一轮的漏：tick 挂在 authorize 里面，401 提前 return，永远轮不到它。
#      刻意用「agent 身份打 operator 路由」，不用「拿错钥匙」：
#      `authenticate` 对错误的令牌是**退回匿名**的（安全侧如此），那类请求本来就不该
#      驱动探针（见 10.4）。「有身份、身份不够」才是被 authorize 拦掉的那一类。
r, gw = fresh("route_401")
reg = gw.register({"name": "ag1", "project": "p",
                   "endpoint": "http://ok.example/h"})
AG = {"X-Agent-Id": reg["agent"]["agent_id"],
      # 凭据取 `credential`（文档 §4 的正路），不从 `agent` 行里掏明文 ——
      # `agent` 行是注册表的投影，明文只在 `credential`（且只此一次）。
      "X-Agent-Secret": reg["credential"]["secret"]}
gw.store.meta_set(M.K_TICKED, "0")
r1 = r.dispatch("GET", "/api/v1/mode", {}, None, dict(AG))
print("DENY", r1.status)
print("TICKED_ON_DENY", await_tick(gw))

# 10.4 匿名（未认证）请求不许驱动探针：tick 必须排在 signature 之后。
#      「谁都能让网关去拨上游」是个不需要钥匙就能打的口子。
# 10.5 顺序的外显：中间件注册序 = 执行序（洋葱模型，先注册在外层）
names = [f.__name__ for f in r._mw]
print("ORDER", ",".join(names))
print("TICK_BEFORE_AUTHZ", names.index("mode_tick") < names.index("authorize"))
print("TICK_AFTER_SIG", names.index("mode_tick") > names.index("signature"))

# 10.6 探针坏了，请求不能跟着坏
r, gw = fresh("route_boom")
gw.mode.probe = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("炸了"))
gw.store.meta_set(M.K_TICKED, "0")
r4 = r.dispatch("GET", "/api/v1/health", {}, None, dict(OP))
print("SURVIVED", r4.status)

# 10.3 验「tick 在 nxt 之前」：让**业务层自己抛错**（提前 return 的一条真路径）。
# 走 404 是测不出来的 —— router 在进中间件链**之前**就先查路由表，
# 没匹配上直接 return，一层中间件都不跑。这条边界写进 docs §3.5，不假装能测。
r, gw = fresh("route_500")
def boom(req):
    raise RuntimeError("业务层炸了")
r.get("/api/v1/_boom", boom, auth=False, level="anonymous", desc="测试用")
r5 = r.dispatch("GET", "/api/v1/_boom", {}, None, dict(OP))
print("HANDLER_ERR", r5.status)
print("TICKED_ON_ERR", await_tick(gw))

EOF
out=$(GATEWAY_MODE_TICK_SEC=60 env -u GATEWAY_MODE_TRIP_AFTER $PY /tmp/mode_route.py 2>&1)
echo "$out" | grep -qx "ANON 200" && echo "$out" | grep -qx "TICKED_ON_ANON False" \
  && ok "10.4 匿名请求不驱动探针（排在 signature 之后，不给「无钥匙拨上游」开口子）" \
  || bad "10.4 匿名流量能驱动探针：$(echo "$out"|grep -E 'ANON|TICKED_ON_ANON'|tr '\n' ' ')"
echo "$out" | grep -qx "ASYNC_STATUS 200" && echo "$out" | grep -qx "ASYNC_ELAPSED_OK True" \
  && ok "10.13 探针在旁路线程里跑：执行臂卡住时请求照常返回（不让降级回路拖慢请求）" \
  || bad "10.13 tick 还占着请求线程：$(echo "$out"|grep -E 'ASYNC_'|tr '\n' ' ')"
echo "$out" | grep -qx "TICKED True" \
  && ok "10.1 走真实路由打一次 /mode，tick 真的转了（不是只验方法本身）" \
  || bad "10.1 中间件没驱动 tick：$(echo "$out"|tr '\n' ' ')"
echo "$out" | grep -qx "DENY 401" && echo "$out" | grep -qx "TICKED_ON_DENY True" \
  && ok "10.2 被 401 挡掉的请求也驱动探针（网关只收发垃圾流量时回路照样转）" \
  || bad "10.2 tick 挂在 authorize 里面（401 就轮不到它）：$(echo "$out"|grep -E 'DENY|TICKED_ON_DENY'|tr '\n' ' ')"
echo "$out" | grep -qx "HANDLER_ERR 500" && echo "$out" | grep -qx "TICKED_ON_ERR True" \
  && ok "10.3 业务层抛错（提前 return 的一条路）也驱动了探针（tick 在 nxt 之前）" \
  || bad "10.3 提前 return 的路径走不到 tick：$(echo "$out"|grep -E 'HANDLER_ERR|TICKED_ON_ERR'|tr '\n' ' ')"
echo "$out" | grep -qx "TICK_BEFORE_AUTHZ True" && echo "$out" | grep -qx "TICK_AFTER_SIG True" \
  && ok "10.5 执行序卡在 signature 之后 / authorize 之前（顺序也是行为，不是注释）" \
  || bad "10.5 中间件顺序错了：$(echo "$out"|grep ORDER|tr '\n' ' ')"
echo "$out" | grep -qx "SURVIVED 200" \
  && ok "10.6 tick 内部炸了不影响请求结果（探针坏了不能让一次注册/触发失败）" \
  || bad "10.6 tick 炸到了请求上：$(echo "$out"|grep SURVIVED|tr '\n' ' ')"

# 10.7 off 拦存量投递：不再只是「不新增扇出」
GATEWAY_DB="${TMPDB}.offpull" $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, 'x'))
gw.mode_switch('manual', actor='t')
r = gw.register({'name':'a2','project':'p','endpoint':'http://ok.example/h'})
aid = r['agent']['agent_id']
gw.activate(aid, actor='t')
gw.subscribe(aid, '*', actor='t')
gw.trigger('task.created', {'x':1})
print('MANUAL_PULL', gw.pull(aid)['count'])
gw.trigger('task.created', {'x':2})
gw.mode_switch('off', actor='t')
p = gw.pull(aid)
print('OFF_PULL', p['count'], p.get('blocked'))
m = gw.messages(aid, status='delivered', limit=5)['messages'][0]
print('OFF_ACK', gw.ack(aid, m['msg_id'])['ok'])
acts = [a['action'] for a in gw.audit_tail(50)['audit']]
print('PULL_BLOCKED_AUDIT', 'message.pull.blocked' in acts)
" > /tmp/mode.offpull.out 2>&1
grep -qx "MANUAL_PULL 1" /tmp/mode.offpull.out && grep -qx "OFF_PULL 0 True" /tmp/mode.offpull.out \
  && ok "10.7 off 下存量消息也拉不走（manual 照常 1 条）—— 「先别动」是真别动" \
  || bad "10.7 off 只拦了扇出、存量照旧流走：$(cat /tmp/mode.offpull.out|tr '\n' ' ')"
grep -qx "OFF_ACK True" /tmp/mode.offpull.out \
  && ok "10.8 off 下已投出去的消息仍能确认（停摆要停新的活，不是把账搅浑）" \
  || bad "10.8 ack 被误拦：$(cat /tmp/mode.offpull.out|tr '\n' ' ')"
grep -qx "PULL_BLOCKED_AUDIT True" /tmp/mode.offpull.out \
  && ok "10.9 拉取被挡也留痕（「想干活但被关着」和「没活可干」长得一样）" \
  || bad "10.9 拦截没留痕"

# 10.10 CLI 能改库里的阈值（§4 说 env > 库 > 默认，得给出改库的那条命令）
GATEWAY_DB="${TMPDB}.tripcli" env -u GATEWAY_MODE_TRIP_AFTER $PY -m admin.gateway \
  --mode-trip-after 5 2>/dev/null | grep -q '"trip_after": 5' \
  && ok "10.10 CLI 能改库里的阈值（--mode-trip-after，与 --mode-tick-sec 对称）" \
  || bad "10.10 没有改库内阈值的命令"
GATEWAY_DB="${TMPDB}.tripcli0" env -u GATEWAY_MODE_TRIP_AFTER $PY -m admin.gateway \
  --mode-trip-after 0 2>/dev/null | grep -q '"trip_after": 3' \
  && ok "10.11 库里阈值写 0 时报告生效值 3（写进去的和生效的不许长得一样）" \
  || bad "10.11 CLI 报告了没生效的值"

# 10.12 看模式这条路**也**记账：`mode_status` 若改成 note_only，页面就永远「没有问题」。
#       第 3 组全是直接调 `probe()`，一条都没走它 —— 所以这条得单独拎出来。
GATEWAY_DB="${TMPDB}.statusnote" GATEWAY_MODE_TRIP_AFTER=3 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode_switch('auto', actor='t')
for _ in range(3):
    gw.mode_status()          # 走「打开看板」这条路，而不是裸探针
print('MODE', gw.mode.get())
print('DEGRADED', gw.mode.status()['degraded'])
" > /tmp/mode.statusnote.out 2>&1
grep -qx "MODE manual" /tmp/mode.statusnote.out && grep -qx "DEGRADED True" /tmp/mode.statusnote.out \
  && ok "10.12 打开看板（GET /mode）也记账：连看三次就真的降级了（不是只报事实不落账）" \
  || bad "10.12 mode_status 不记账，看页面永远「没有问题」：$(cat /tmp/mode.statusnote.out|tr '\n' ' ')"

# 10.14 存储里那个计数被写脏了，也不能把「该降的级」变成「探针坏了」。
#       脏值让 probe 整体抛错的最坏后果是**永远不降级**，而那是这套机制唯一的目的。
GATEWAY_DB="${TMPDB}.dirtystreak" GATEWAY_MODE_TRIP_AFTER=2 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode_switch('auto', actor='t')
gw.store.meta_set('mode.fail_streak', 'not-a-number')
r1 = gw.mode.probe(); r2 = gw.mode.probe()
print('TRIPPED', r2['tripped'])
print('MODE', gw.mode.get())
print('STATUS_OK', gw.mode.status()['mode'])
" > /tmp/mode.dirtystreak.out 2>&1
grep -qx "TRIPPED True" /tmp/mode.dirtystreak.out \
  && ok "10.14 库里的连续失败计数是脏值时按 0 计，不是让探针抛错（否则永远降不了级）" \
  || bad "10.14 脏计数让降级回路失效：$(cat /tmp/mode.dirtystreak.out|tr '\n' ' ')"

# 10.15 看板两个按钮必须真接上。信号灯只验了「页面渲染出这两个 action」，
#       动作白名单里有、`act()` 里没有 → 点了返回「未实现」，这就是死按钮。
GATEWAY_DB="${TMPDB}.consoleact" $PY -c "
import sys; sys.path.insert(0,'.')
from admin.console import act
print('PROBE', act('mode.probe').get('ok'))
print('RESET', act('mode.reset').get('ok'))
" > /tmp/mode.consoleact.out 2>&1
grep -qx "PROBE True" /tmp/mode.consoleact.out && grep -qx "RESET True" /tmp/mode.consoleact.out \
  && ok "10.15 管理台「体检一次 / 清失败计数」真能执行（白名单里有，act() 里也得有）" \
  || bad "10.15 管理台两个按钮是死的：$(cat /tmp/mode.consoleact.out|tr '\n' ' ')"

# 10.16 探针当场降级时，响应里的 mode 与 degraded 不许自相矛盾。
#       `probe()` 返回的 mode 是它**探之前**的旧值，拿它盖快照就会出
#       「degraded: true 而 mode: auto」—— 看板上没法读的一种状态。
GATEWAY_DB="${TMPDB}.tripshape" GATEWAY_MODE_TRIP_AFTER=1 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode_switch('auto', actor='t')
m = gw.mode_status()['mode']
print('MODE', m['mode'])
print('DEGRADED', m['degraded'])
print('JUST_TRIPPED', m.get('just_tripped'))
" > /tmp/mode.tripshape.out 2>&1
grep -qx "MODE manual" /tmp/mode.tripshape.out && grep -qx "DEGRADED True" /tmp/mode.tripshape.out \
  && ok "10.16 当场降级时响应自洽（mode=manual 且 degraded=true，不是旧 mode 盖新降级）" \
  || bad "10.16 降级瞬间的响应自相矛盾：$(cat /tmp/mode.tripshape.out|tr '\n' ' ')"

echo ""
# 10.17 / 10.18 `off` 连探活都停：文档 §2 说 off 是「派单整体停摆（连人工闸门也停）」，
#        那机器就不该还在后台拨上游。这是「文档与机器同口径」的第二个缺口
#        （第一个是 10.7 拦存量投递）——上一轮补了扇出和 pull，漏了探针。
#        两条都走**真实入口**，不手工调 tick：否则验的是方法，不是接线。
GATEWAY_DB="${TMPDB}.offprobe" GATEWAY_MODE_TICK_SEC=60 $PY -c "
import sys, time; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway import mode as M
gw = Gateway(Store(), probe=lambda: (False, '断了'))

# ① 常驻形态（--serve）：请求路径派不派探针
gw.mode_switch('auto', actor='t')
gw.store.meta_set(M.K_TICKED, '0')
print('AUTO_DISPATCHED', gw.mode.tick_async())
gw.mode_switch('off', actor='t')
gw.store.meta_set(M.K_TICKED, '0')
print('OFF_DISPATCHED', gw.mode.tick_async())
time.sleep(0.3)
print('OFF_TICKED_AT', float(gw.store.meta_get(M.K_TICKED, '0') or 0) > 0)

# ② 无人值守形态（cron 打 /mode/probe）：探针要如实说「没拨」
gw.store.meta_set(M.K_TICKED, '0')
r = gw.mode_probe()
print('OFF_PROBE_KIND', (r.get('mode') or {}).get('probe', {}).get('kind'))
" > /tmp/mode.offprobe.out 2>&1
# auto 那一发必须 True —— 否则「off 不派」可能只是因为这条路本来就没通（恒假），
# 那就是一条永远绿的断言。
grep -qx "AUTO_DISPATCHED True" /tmp/mode.offprobe.out \
  && grep -qx "OFF_DISPATCHED False" /tmp/mode.offprobe.out \
  && grep -qx "OFF_TICKED_AT False" /tmp/mode.offprobe.out \
  && ok "10.17 off 下请求路径不派出探针（停摆就不该还在后台拨上游；auto 下同一通路是通的）" \
  || bad "10.17 off 下还在拨上游：$(cat /tmp/mode.offprobe.out|tr '\n' ' ')"
grep -qx "OFF_PROBE_KIND off" /tmp/mode.offprobe.out \
  && ok "10.18 off 下 cron 打 /mode/probe 也不拨上游，且如实自报 kind=off（不是假装探过）" \
  || bad "10.18 off 下 /mode/probe 仍拨了上游 / 或不说自己为什么没探：$(cat /tmp/mode.offprobe.out|tr '\n' ' ')"


echo ""
# ============================================================
# 第 11 组：响了要有人听见（降级/恢复的通知出口）
# ------------------------------------------------------------
# 第 3 组验的是「降级会不会发生」，第 9/10 组验的是「账记得对不对」。
# 这一组验的是**第三件事**：降级之后，除了审计和看板，还有没有东西自己出网。
# 三条纪律各一条断言：真会发 / 发失败不改判定 / 地址不漏。
# ============================================================
echo "== 第 11 组：响了要有人听见（通知出口） =="

# 11.1 自动降级**真发**一条 mode.trip（走 probe → 降级这条路，不是手工 emit）
GATEWAY_DB="${TMPDB}.notifytrip" GATEWAY_NOTIFY_URL="https://hooks.example.com/services/T0/B0/SECRET" \
GATEWAY_MODE_TRIP_AFTER=2 $PY -c "
import sys, json; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
sent = []
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode.notifier._sender = lambda u, p, t: (sent.append((u, p)) or (True, 'HTTP 200'))
gw.mode_switch('auto', actor='t')
sent.clear()                      # 切 auto 那条（mode.recover）不算这一条
gw.mode.probe(); gw.mode.probe()  # 到阈值
print('EVENTS', ','.join(p['event'] for _, p in sent))
print('COUNT', len(sent))
print('MODE_IN_PAYLOAD', sent[0][1]['mode'] if sent else '')
print('MODE', gw.mode.get())
" > /tmp/mode.n.trip.out 2>&1
grep -qx "EVENTS mode.trip" /tmp/mode.n.trip.out && grep -qx "COUNT 1" /tmp/mode.n.trip.out \
  && grep -qx "MODE_IN_PAYLOAD manual" /tmp/mode.n.trip.out \
  && ok "11.1 自动降级发出一条 mode.trip（走真实降级路径，payload 里带落到的模式）" \
  || bad "11.1 降级不通知 / 发多了 / payload 不对：$(cat /tmp/mode.n.trip.out|tr '\n' ' ')"

# 11.2 通知失败**不改判定**：sender 抛异常，等级照样降。
#      反过来（发不出去就不降级）= 把「报警器坏了」变成「保护关掉了」。
GATEWAY_DB="${TMPDB}.notifyboom" GATEWAY_NOTIFY_URL="https://hooks.example.com/x" \
GATEWAY_MODE_TRIP_AFTER=2 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
def boom(u, p, t): raise RuntimeError('webhook 挂了')
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode.notifier._sender = boom
gw.mode_switch('auto', actor='t')
gw.mode.probe(); r = gw.mode.probe()
print('TRIPPED', r['tripped'])
print('MODE', gw.mode.get())
print('DEGRADED', gw.mode.status()['degraded'])
" > /tmp/mode.n.boom.out 2>&1
grep -qx "TRIPPED True" /tmp/mode.n.boom.out && grep -qx "MODE manual" /tmp/mode.n.boom.out \
  && grep -qx "DEGRADED True" /tmp/mode.n.boom.out \
  && ok "11.2 webhook 炸了照样降级（报警器坏了 ≠ 保护该关掉）" \
  || bad "11.2 通知失败把降级也带崩了：$(cat /tmp/mode.n.boom.out|tr '\n' ' ')"

# 11.3 同一次事件不发第二遍：探针再失败几轮，mode.trip 只发一次
GATEWAY_DB="${TMPDB}.notifydedup" GATEWAY_NOTIFY_URL="https://hooks.example.com/x" \
GATEWAY_MODE_TRIP_AFTER=1 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
sent = []
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode.notifier._sender = lambda u, p, t: (sent.append(p['event']) or (True, 'ok'))
gw.mode_switch('auto', actor='t')
for _ in range(5):
    gw.mode.probe()
print('EVENTS', ','.join(sent))
" > /tmp/mode.n.dedup.out 2>&1
grep -qx "EVENTS mode.recover,mode.trip" /tmp/mode.n.dedup.out \
  && ok "11.3 同一次事件不发第二遍（切 auto 一条、降级一条；再失败 4 轮不重复）" \
  || bad "11.3 通知重复刷屏 / 少发了：$(cat /tmp/mode.n.dedup.out|tr '\n' ' ')"

# 11.4 恢复要人点头，且**点头时**才发 mode.recover（不能靠探针自己好）
GATEWAY_DB="${TMPDB}.notifyrecover" GATEWAY_NOTIFY_URL="https://hooks.example.com/x" \
GATEWAY_MODE_TRIP_AFTER=1 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
state = {'ok': False}
sent = []
gw = Gateway(Store(), probe=lambda: (state['ok'], 'x'))
gw.mode.notifier._sender = lambda u, p, t: (sent.append(p['event']) or (True, 'ok'))
gw.mode_switch('auto', actor='t'); sent.clear()
gw.mode.probe()                      # 降级
state['ok'] = True
gw.mode.probe(); gw.mode.probe()     # 探针好了 —— 只降不升，不该发 recover
print('AFTER_HEAL', gw.mode.get(), ','.join(sent))
gw.mode_switch('auto', actor='t')    # 人点头
print('AFTER_ARM', gw.mode.get(), ','.join(sent))
" > /tmp/mode.n.recover.out 2>&1
grep -qx "AFTER_HEAL manual mode.trip" /tmp/mode.n.recover.out \
  && grep -qx "AFTER_ARM auto mode.trip,mode.recover" /tmp/mode.n.recover.out \
  && ok "11.4 探针自己好了不发 recover；人切回 auto 才发（只降不升，通知也跟着这个口径）" \
  || bad "11.4 恢复通知的口径不对：$(cat /tmp/mode.n.recover.out|tr '\n' ' ')"

# 11.5 地址脱敏：库和 payload 里都不许出现 webhook 路径上的 token
GATEWAY_DB="${TMPDB}.notifymask" GATEWAY_NOTIFY_URL="https://hooks.example.com/services/T0/B0/SECRET_TOKEN" \
$PY -c "
import sys, json; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
got = []
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode.notifier._sender = lambda u, p, t: (got.append(p.get('source')) or (True, 'ok'))
gw.mode_switch('auto', actor='t')
raw = gw.store.meta_get('notify.last_result', '')
print('PAYLOAD_SOURCE', got[0] if got else '')
print('LEAK_PAYLOAD', 'SECRET_TOKEN' in json.dumps(got, ensure_ascii=False))
print('LEAK_DB', 'SECRET_TOKEN' in raw)
print('STATUS_LEAK', 'SECRET_TOKEN' in json.dumps(gw.mode.status(), ensure_ascii=False))
" > /tmp/mode.n.mask.out 2>&1
grep -qx "PAYLOAD_SOURCE https://hooks.example.com/…" /tmp/mode.n.mask.out \
  && grep -qx "LEAK_PAYLOAD False" /tmp/mode.n.mask.out \
  && grep -qx "LEAK_DB False" /tmp/mode.n.mask.out \
  && grep -qx "STATUS_LEAK False" /tmp/mode.n.mask.out \
  && ok "11.5 webhook 地址脱敏后才落库：留 scheme+host，path/query 全丢（token 常在 path 上）" \
  || bad "11.5 地址里的 token 漏了：$(cat /tmp/mode.n.mask.out|tr '\n' ' ')"

# 11.6 **没配就不发**，而且不假装发了 —— 「没装」和「发了但失败」不许长得一样
GATEWAY_DB="${TMPDB}.notifyoff" env -u GATEWAY_NOTIFY_URL $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
calls = []
gw = Gateway(Store(), probe=lambda: (False, '断了'))
gw.mode.notifier._sender = lambda u, p, t: (calls.append(u) or (True, 'ok'))
gw.mode_switch('auto', actor='t')
r = gw.mode.notifier.emit('mode.trip', 'manual', dedup_key='k-'+str(len(calls)))
print('CALLS', len(calls))
print('SENT', r['sent'])
print('SKIPPED', r['skipped'])
print('CONFIGURED', gw.mode.status()['notify']['configured'])
" > /tmp/mode.n.unset.out 2>&1
grep -qx "CALLS 0" /tmp/mode.n.unset.out && grep -qx "SENT False" /tmp/mode.n.unset.out \
  && grep -qx "CONFIGURED False" /tmp/mode.n.unset.out \
  && ok "11.6 没配 GATEWAY_NOTIFY_URL 就一条都不发，且如实说「未配」（不是静默成功）" \
  || bad "11.6 没配地址却在发 / 或谎报发过了：$(cat /tmp/mode.n.unset.out|tr '\n' ' ')"

# 11.7 发失败**不记去重标记**：对端恢复后这一条还能补上，不能被「发失败」变成「永不补发」
GATEWAY_DB="${TMPDB}.notifyretry" GATEWAY_NOTIFY_URL="https://hooks.example.com/x" $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.notify import Notifier
st = Store()
n = Notifier(st)
state = {'ok': False}
n._sender = lambda u, p, t: ((state['ok'], 'HTTP 500' if not state['ok'] else 'HTTP 200'))
r1 = n.emit('mode.trip', 'manual', dedup_key='same')
state['ok'] = True
r2 = n.emit('mode.trip', 'manual', dedup_key='same')
r3 = n.emit('mode.trip', 'manual', dedup_key='same')
print('R1', r1['sent'], r1['ok'])
print('R2', r2['sent'], r2['ok'])
print('R3', r3['sent'], bool(r3['skipped']))
" > /tmp/mode.n.retry.out 2>&1
grep -qx "R1 True False" /tmp/mode.n.retry.out && grep -qx "R2 True True" /tmp/mode.n.retry.out \
  && grep -qx "R3 False True" /tmp/mode.n.retry.out \
  && ok "11.7 发失败不占去重位（对端恢复后能补发一次），发成功后才不再重复" \
  || bad "11.7 去重口位记错了：$(cat /tmp/mode.n.retry.out|tr '\n' ' ')"

# 11.2b 兜底是**两层**，各锁各的：11.2 用「sender 抛错」验的是 `emit()` 内部那层；
#       这一条把 `notifier.emit` 整个换掉（连 emit 自己的 try 都不存在了），
#       验的是 `mode._notify()` 那层。少任何一层，「通知失败顶崩降级」就会复现。
GATEWAY_DB="${TMPDB}.notifylayer" GATEWAY_NOTIFY_URL="https://hooks.example.com/x" \
GATEWAY_MODE_TRIP_AFTER=1 $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (False, '断了'))
def boom(*a, **k): raise RuntimeError('emit 自己就炸了')
gw.mode.notifier.emit = boom
gw.mode_switch('auto', actor='t')
r = gw.mode.probe()
print('TRIPPED', r['tripped'])
print('MODE', gw.mode.get())
" > /tmp/mode.n.layer.out 2>&1
grep -qx "TRIPPED True" /tmp/mode.n.layer.out && grep -qx "MODE manual" /tmp/mode.n.layer.out \
  && ok "11.2b emit 整个抛错时降级仍成立（mode 层 _notify 的兜底也是活的，不只靠 emit 内部）" \
  || bad "11.2b 只有 emit 内部一层兜底：$(cat /tmp/mode.n.layer.out|tr '\n' ' ')"

# 11.7b 管理台这一行必须是活的：配了说「已配」、没配说「未配」。
#       写死一行「已配」的话，运维会以为告警通了 —— 这类「页面比机器乐观」
#       比不显示更糟（第 10 组 10.15 抓的就是同一类死按钮/死文案）。
GATEWAY_DB="${TMPDB}.notifypage1" GATEWAY_NOTIFY_URL="https://hooks.example.com/x" $PY -c "
import sys, json; sys.path.insert(0,'.')
from admin.gateway.handlers import Gateway
from admin.subpages.mode import build
st = Gateway().mode.status()
txt = json.dumps(build({'mode': {'ok': True, 'mode': st}}), ensure_ascii=False)
row = [r for b in build({'mode': {'ok': True, 'mode': st}}) for blk in [b] for b in blk.get('blocks', []) if b.get('kind') == 'table' for r in b['rows'] if r[0] == '降级通知']
print('HAS_ROW', len(row))
print('SAYS_CONFIGURED', '已配' in (row[0][1] if row else ''))
" > /tmp/mode.n.page1.out 2>&1
GATEWAY_DB="${TMPDB}.notifypage2" env -u GATEWAY_NOTIFY_URL $PY -c "
import sys, json; sys.path.insert(0,'.')
from admin.gateway.handlers import Gateway
from admin.subpages.mode import build
st = Gateway().mode.status()
row = [r for b in build({'mode': {'ok': True, 'mode': st}}) for blk in [b] for b in blk.get('blocks', []) if b.get('kind') == 'table' for r in b['rows'] if r[0] == '降级通知']
print('HAS_ROW', len(row))
print('SAYS_UNSET', '未配' in (row[0][1] if row else ''))
" > /tmp/mode.n.page2.out 2>&1
grep -qx "HAS_ROW 1" /tmp/mode.n.page1.out && grep -qx "SAYS_CONFIGURED True" /tmp/mode.n.page1.out \
  && grep -qx "HAS_ROW 1" /tmp/mode.n.page2.out && grep -qx "SAYS_UNSET True" /tmp/mode.n.page2.out \
  && ok "11.7b 管理台「降级通知」这一行是活的（配了说已配、没配说未配，不是写死的文案）" \
  || bad "11.7b 页面那行是写死的/缺失：$(cat /tmp/mode.n.page1.out /tmp/mode.n.page2.out|tr '\n' ' ')"

# 11.11 CLI 的 `--notify-test` 退出码必须跟着 `ok` 走：脚本里
#       `--notify-test && 开工` 是它的真实用法，通道没通却返回 0，
#       等于让「通道坏了」长成「通道好了」—— 本仓最反对的一种绿。
GATEWAY_DB="${TMPDB}.notifycli1" env -u GATEWAY_NOTIFY_URL $PY -m admin.gateway --notify-test >/dev/null 2>&1
rc_unset=$?
GATEWAY_DB="${TMPDB}.notifycli2" GATEWAY_NOTIFY_URL="https://hooks.example.com/x" \
GATEWAY_NOTIFY_DRY=1 $PY -m admin.gateway --notify-test >/dev/null 2>&1
rc_dry=$?
[ "$rc_unset" -ne 0 ] && [ "$rc_dry" -eq 0 ] \
  && ok "11.11 --notify-test 没配时退出码非 0、通时退出码 0（脚本能拿它当判据）" \
  || bad "11.11 --notify-test 退出码不对：未配=$rc_unset（应非 0）dry=$rc_dry（应为 0）"

# 11.8 通知挂在**真实降级路径**上，不是「notify.py 写对了但没人调」。
#      这是本仓 §0 那条教训的又一次应用：方法对 ≠ 有人调它。
grep -q '_notify("mode.trip"' admin/gateway/mode.py \
  && ok "11.8 降级路径里真的调了通知（不是只把 notifier 造出来）" \
  || bad "11.8 mode.trip 那条通知没接在降级路径上"

# 11.9 通知压在旁路：mode.py 里调通知必须走 `_notify()`（吞异常的那层），
#      直接 `self.notifier.emit(` 会让 sender 的异常一路顶到 probe。
# 判据：`self.notifier.emit(` 只许出现在 `_notify()` 方法体里（缩进 12 空格那行）。
# 别的方法里出现 = 绕过吞异常的那层。
stray=$($PY - <<'EOF'
import re
src = open('admin/gateway/mode.py', encoding='utf-8').read().splitlines()
inside = False
bad = []
for ln in src:
    s = ln.strip()
    if s.startswith('def _notify('):
        inside = True
        continue
    if inside and ln and not ln.startswith('        ') and s:
        inside = False
    if 'self.notifier.emit(' in s and not inside:
        bad.append(s)
print('STRAY', len(bad))
if bad:
    print('WHERE', bad[0])
EOF
)
echo "$stray" | grep -qx "STRAY 0" \
  && ok "11.9 所有通知都走 _notify()（唯一入口，吞异常）" \
  || bad "11.9 有地方绕过 _notify() 直接 emit（异常会顶到判定路径）：$(echo "$stray"|tr '\n' ' ')"

echo ""
# ============================================================
# 第 12 组：旧结论不许冒充现状（探针结论的保质期）
# ------------------------------------------------------------
# 这一组的来历：`standing` 一直是「mode 自持 或 上一次探针 ok」。而上一次探针
# **可能是三天前**。于是 auto 下哪怕执行臂早就死了，只要三天前通过一次，
# 页面就一路报 `standing: true` —— 拿一条早就不成立的结论给现状作保。
#
# 这类错的形状本仓很熟：**结论对 ≠ 结论还有效**（同 §0 那条「断言正确 ≠ 断言在断言」）。
# 断言「通的时候 standing 是 true」抓不住它 —— 必须构造**时间**,让两者分歧。
# ============================================================
echo "== 第 12 组：旧结论不许冒充现状（探针结论的保质期） =="

# 12.1 刚探完 → 不过期，auto 能自持
GATEWAY_DB="${TMPDB}.fresh" $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
gw = Gateway(Store(), probe=lambda: (True, '通'))
gw.mode_switch('auto', actor='t')
gw.mode.probe()
st = gw.mode.status()
print('STALE', st['probe_stale'])
print('STANDING', st['standing'])
print('AGE_OK', st['probe_age'] is not None and st['probe_age'] < 60)
" > /tmp/mode.fresh.out 2>&1
grep -qx "STALE False" /tmp/mode.fresh.out && grep -qx "STANDING True" /tmp/mode.fresh.out \
  && grep -qx "AGE_OK True" /tmp/mode.fresh.out \
  && ok "12.1 刚探过：probe_stale=false、auto 能自持（先证明这条判据平时是绿的）" \
  || bad "12.1 新鲜结论被误判成过期：$(cat /tmp/mode.fresh.out|tr '\n' ' ')"

# 12.2 把探针时间往回拨一小时（= 一小时没人来过）→ 必须过期，且 auto 不再宣称自持
#     这是 12.1 的反面。两条一起才有鉴别力：只写「过期了 standing 是 false」
#     的话，一个恒返回 false 的实现也能过。
GATEWAY_DB="${TMPDB}.stale" $PY -c "
import sys, json; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway import mode as M
gw = Gateway(Store(), probe=lambda: (True, '通'))
gw.mode_switch('auto', actor='t')
gw.mode.probe()
raw = json.loads(gw.store.meta_get(M.K_LAST, '{}'))
raw['at'] = raw['at'] - M.PROBE_STALE_SEC - 60      # 拨到保质期之外
gw.store.meta_set(M.K_LAST, json.dumps(raw))
st = gw.mode.status()
print('STALE', st['probe_stale'])
print('STANDING', st['standing'])
print('AGE_BIG', st['probe_age'] > M.PROBE_STALE_SEC)
print('KEPT_OK', st['last_probe']['ok'])            # 旧结论本身照留，不许抹掉
print('MODE', st['mode'])                           # 过期不等于降级：那是另一件事
" > /tmp/mode.stale.out 2>&1
grep -qx "STALE True" /tmp/mode.stale.out && grep -qx "STANDING False" /tmp/mode.stale.out \
  && grep -qx "AGE_BIG True" /tmp/mode.stale.out \
  && ok "12.2 结论过期后 auto 不再宣称「能否自持=是」（旧结论不许给现状作保）" \
  || bad "12.2 过期结论仍冒充现状：$(cat /tmp/mode.stale.out|tr '\n' ' ')"
grep -qx "KEPT_OK True" /tmp/mode.stale.out && grep -qx "MODE auto" /tmp/mode.stale.out \
  && ok "12.3 过期只改「现在通不通」的说法：旧结论照留、模式不动（过期 ≠ 降级，两件事不许混）" \
  || bad "12.3 过期把旧账抹了/顺手改了模式：$(cat /tmp/mode.stale.out|tr '\n' ' ')"

# 12.4 从没探过也是「过期」——「不知道」不许长得像「知道而且通」。
#      **必须用独立库**：切模式会顺手清失败计数并落库，但更关键的是本脚本前面
#      已经有别的用例往默认库里写过探针结果了 —— 共用库的话这里读到的是「刚探过一次」，
#      12.4 验的就变成了上一组的事（这一条自己就栽过，12.5 同理）。
GATEWAY_DB="${TMPDB}.never" $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway import mode as M
st0 = Store()
for k in (M.K_LAST,):                      # 显式清空「上次探针」，不靠环境干净
    st0.meta_set(k, '')
gw = Gateway(st0, probe=lambda: (True, '通'))
gw.mode_switch('auto', actor='t')          # 只切模式，一次都不探
st = gw.mode.status()
print('STALE', st['probe_stale'])
print('AGE', st['probe_age'])
print('STANDING', st['standing'])
" > /tmp/mode.never.out 2>&1
grep -qx "STALE True" /tmp/mode.never.out && grep -qx "AGE None" /tmp/mode.never.out \
  && grep -qx "STANDING False" /tmp/mode.never.out \
  && ok "12.4 从没探过 = 过期（age=null，auto 不自持）—— 「不知道」不长成「知道而且通」" \
  || bad "12.4 没探过被当成健康：$(cat /tmp/mode.never.out|tr '\n' ' ')"

# 12.5 manual/off 的自持**不靠探针**：那是设计（执行臂缺席也照常干活），
#      不许被这一轮的新判据连坐。没有这条，一个「全返回 false」的实现也能过 12.2。
GATEWAY_DB="${TMPDB}.staleself" $PY -c "
import sys, json; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway import mode as M
st0 = Store()
st0.meta_set(M.K_LAST, '')
gw = Gateway(st0, probe=lambda: (False, '断了'))
gw.mode_switch('manual', actor='t')
st = gw.mode.status()
print('STALE', st['probe_stale'])
print('STANDING', st['standing'])
" > /tmp/mode.staleself.out 2>&1
grep -qx "STALE True" /tmp/mode.staleself.out && grep -qx "STANDING True" /tmp/mode.staleself.out \
  && ok "12.5 manual 下结论过期也照常自持（自持不来自探针，来自「这模式本来就不依赖上游」）" \
  || bad "12.5 新判据把 manual 的自持连坐了：$(cat /tmp/mode.staleself.out|tr '\n' ' ')"

# 12.6 库里的探针时间是个脏值 → 当过期（安全侧），但不许让 status() 抛错。
#      一个脏值把看板打成 500，人就只能去翻库了 —— 那是最不该发生的一种。
GATEWAY_DB="${TMPDB}.staledirty" $PY -c "
import sys; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway import mode as M
gw = Gateway(Store(), probe=lambda: (True, '通'))
gw.mode_switch('auto', actor='t')
gw.mode.probe()
gw.store.meta_set(M.K_LAST, '{\"ok\": true, \"at\": \"昨天\"}')
st = gw.mode.status()
print('STALE', st['probe_stale'])
print('STANDING', st['standing'])
" > /tmp/mode.staledirty.out 2>&1
grep -qx "STALE True" /tmp/mode.staledirty.out && grep -qx "STANDING False" /tmp/mode.staledirty.out \
  && ok "12.6 探针时间是脏值 → 按过期算（安全侧），且 status() 不因此抛错" \
  || bad "12.6 脏时间把结论判成有效/把看板打崩：$(cat /tmp/mode.staledirty.out|tr '\n' ' ')"

# 12.7 页面这一行必须是活的：过期要看得见。写死一句「通」的话，
#      运维会以为执行臂刚验过（第 10 组 10.15 抓的是同一类死文案）。
GATEWAY_DB="${TMPDB}.stalepage" $PY -c "
import sys, json; sys.path.insert(0,'.')
from admin.gateway.store import Store
from admin.gateway.handlers import Gateway
from admin.gateway import mode as M
from admin.subpages.mode import build
gw = Gateway(Store(), probe=lambda: (True, '通'))
gw.mode_switch('auto', actor='t')
gw.mode.probe()
raw = json.loads(gw.store.meta_get(M.K_LAST, '{}'))
raw['at'] = raw['at'] - M.PROBE_STALE_SEC - 60
gw.store.meta_set(M.K_LAST, json.dumps(raw))
st = gw.mode.status()
blks = build({'mode': {'ok': True, 'mode': st}})
txt = json.dumps(blks, ensure_ascii=False)
row = [r for b in blks for x in b.get('blocks', []) if x.get('kind') == 'table'
       for r in x['rows'] if r[0] == '执行臂探针']
print('HAS_WARN', '探针结论过期' in txt)
print('ROW_MARKED', bool(row) and '过期' in row[0][1])
" > /tmp/mode.stalepage.out 2>&1
grep -qx "HAS_WARN True" /tmp/mode.stalepage.out && grep -qx "ROW_MARKED True" /tmp/mode.stalepage.out \
  && ok "12.7 管理台把「结论已过期」显式标出来（页面不许比机器乐观）" \
  || bad "12.7 页面看着一切正常、其实什么都不知道：$(cat /tmp/mode.stalepage.out|tr '\n' ' ')"

# ============================================================
# 第 13 组：配置从哪来（env 静默盖住库里的值 —— 调了不生效）
# ------------------------------------------------------------
# 这一组不是安全，是**稳定性**：一个「改了没反应」的旋钮比没有旋钮更费人。
# 判据是「必须说出来」，不是「不许覆盖」——部署侧确实需要 env 优先级。
# ============================================================
$PY - <<'EOF' > /tmp/mode.cfgsrc.out 2>&1
import os, sys, json, tempfile
sys.path.insert(0, os.getcwd())
from admin.gateway.store import Store
from admin.gateway import mode as M

def fresh():
    """每一次都用**新库**：配置项存在 meta 里，共用库会让后一条用例
    读到前一条写下的值（这一组第一条断言就会绿得毫无意义）。"""
    d = tempfile.mkdtemp(dir="/tmp")
    return Store(os.path.join(d, "cfg.sqlite3"))

# 13.1 只有库里有值 → 来源 db，没被盖
st = fresh(); st.meta_set(M.K_TRIP, "2")
os.environ.pop("GATEWAY_MODE_TRIP_AFTER", None)
c = M.config_source(st)[M.K_TRIP]
print("ONLY_DB", c["effective"], c["from"], c["shadowed"])

# 13.2 库里有值、env 也设着 → **必须报 shadowed**（这是这一组的全部意义）
os.environ["GATEWAY_MODE_TRIP_AFTER"] = "5"
c = M.config_source(st)[M.K_TRIP]
print("SHADOWED", c["effective"], c["from"], c["shadowed"], c["db"], c["env"])

# 13.3 env 与库一致 → 不算「被盖」（报 shadowed 会让人白查一遍）
os.environ["GATEWAY_MODE_TRIP_AFTER"] = "2"
c = M.config_source(st)[M.K_TRIP]
print("SAME", c["effective"], c["from"], c["shadowed"])

# 13.4 都没设 → default
os.environ.pop("GATEWAY_MODE_TRIP_AFTER", None)
st2 = fresh()
c = M.config_source(st2)[M.K_TRIP]
print("DEFAULT", c["effective"], c["from"], c["shadowed"])

# 13.5 状态里带着这张表（否则只有 CLI 看得到，看板还是瞎的）
os.environ["GATEWAY_MODE_TRIP_AFTER"] = "7"
st3 = fresh(); st3.meta_set(M.K_TRIP, "2")
rt = M.ModeRuntime(st3, probe=lambda: (True, "ok"))
s = rt.status()
print("IN_STATUS", s["config_source"][M.K_TRIP]["shadowed"],
      s["config_source"][M.K_TRIP]["effective"])
os.environ.pop("GATEWAY_MODE_TRIP_AFTER", None)
EOF

grep -qx "ONLY_DB 2 db False" /tmp/mode.cfgsrc.out \
  && ok "13.1 只有库里有值时：来源 db、不算被盖（先证明这条判据平时是绿的）" \
  || bad "13.1 config_source 基本情形错了：$(tr '\n' ' ' < /tmp/mode.cfgsrc.out)"

grep -qx "SHADOWED 5 env True 2 5" /tmp/mode.cfgsrc.out \
  && ok "13.2 env 盖住库里的值时报 shadowed（调了不生效，必须说出来）" \
  || bad "13.2 env 静默盖住了库里的值：$(tr '\n' ' ' < /tmp/mode.cfgsrc.out)"

grep -qx "SAME 2 env False" /tmp/mode.cfgsrc.out \
  && ok "13.3 env 与库一致时不算被盖（否则人会去查一个不存在的问题）" \
  || bad "13.3 恒报 shadowed（这条判据没有区分力）：$(tr '\n' ' ' < /tmp/mode.cfgsrc.out)"

grep -qx "DEFAULT 3 default False" /tmp/mode.cfgsrc.out \
  && ok "13.4 都没设时报 default（不假装「配过」）" \
  || bad "13.4 默认来源报错了：$(tr '\n' ' ' < /tmp/mode.cfgsrc.out)"

grep -qx "IN_STATUS True 7" /tmp/mode.cfgsrc.out \
  && ok "13.5 状态里带着 config_source（看板也看得见，不只 CLI）" \
  || bad "13.5 config_source 没进状态：$(tr '\n' ' ' < /tmp/mode.cfgsrc.out)"

echo ""
echo "=========================================="
echo "结果：${pass} 通过 / ${fail} 失败"
echo "=========================================="
[ "$fail" -eq 0 ] && exit 0 || exit 1
