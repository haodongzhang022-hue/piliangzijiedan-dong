#!/usr/bin/env bash
# 模式开关的变异验证：**断言在断言吗**（Issue #37）。
#
# 做法：把 mode.py 复制一份并注入一个缺陷，跑整套信号灯，必须转红。
# 全绿 = 这发变异没被抓住 = 对应的断言没有鉴别力（假绿灯）。
#
# 覆盖的每一发，都对着信号灯里的一条具体断言：
#   M1 单次失败即降级      → 3.1/3.2（连续才降）
#   M2 manual 也攒失败账   → 4.1/4.2（不攒欠账）
#   M3 成功不清零          → 3.3（连续才计数）
#   M4 探针好了就自动升回   → 5.1（只降不升）
#   M5 阈值 0 被接受       → 7.5（不许悄悄关保护）
#   M6 默认改成 auto       → 1.1（默认安全侧）
#   M7 探针抛错不兜        → 6.3（探针炸了不带崩接口）
#   M8 tick 空转           → 8.1/8.3（常驻形态下回路会自己转）
#   M9 tick 不节流         → 8.2/8.2b（请求路径上不能按请求数拨上游）
#   M10 off 不拦扇出       → 9.1（文档说停摆，机器就得停）
#   M11 reset 不消降级警报 → 9.4（人确认过还红着喊，提示变噪音）
#   M12 本机地址谎报上游   → 9.7（127.0.0.1 通 ≠ 上游在跑）
#   M13 tick 写对了没人调  → 10.1（方法对 ≠ 中间件真调了它）
#   M14 tick 挂进 authorize → 10.2（401 提前 return，回路只在前台有人时转）
#   M15 匿名也驱动探针     → 10.4（无钥匙就能让网关去拨上游）
#   M16 mode_status 不记账 → 3.4/3.5（看页面永远「没有问题」）
#   M17 off 不拦存量投递   → 10.7（文档说停摆，队列照旧往外流）
#   M18 整段中间件删掉     → 10.1（不是「不驱动」，是「这一层不存在」）
#   M19 tick 挪到 signature 之前 → 10.4（匿名就能让网关去拨上游）
#   M20 tick 同步跑在请求线程上 → 10.13（执行臂一卡，每个请求都跟着卡）
#   M22 连续失败计数不兜脏值 → 10.14（一个脏值让探针抛错 = 永不降级）
#   M23 匿名也驱动探针（不判 cred_kind，只靠站位）→ 10.4
#   M24 off 不拦探活 → 10.17/10.18（停摆不该还在后台拨上游）
#   M25 降级不通知           → 11.1/11.8（报警器得自己会响）
#   M26 通知失败顶崩降级     → 11.2（报警器坏了 ≠ 保护该关掉）
#   M27 通知不去重           → 11.3（同一个故障刷屏 = 没人再看）
#   M28 地址原样落库         → 11.5（webhook 的 token 不是给看板的人看的）
#   M29 发失败也占去重位     → 11.7（「发失败」变成「永不补发」）
#   M30 --notify-test 通不通都返回 0 → 11.11（脚本拿不到判据，坏通道长成好通道）
#   M31 standing 不看保质期      → 12.2/12.4（旧结论给现状作保）
#   M32 从没探过算新鲜            → 12.4（「不知道」长成「知道而且通」）
#   M33 过期顺手抹掉旧结论        → 12.3（瞒着人，让人在废结论上做决定）
#   M34 切模式顺手探一次          → 12.4（切模式造出一条「刚探过」的假结论）
#   M35 页面不显示过期            → 12.7（页面比机器乐观）
set -u
cd "$(dirname "$0")/.."
F="admin/gateway/mode.py"
H="admin/gateway/handlers.py"
A="admin/gateway/api.py"
BAK="$(mktemp /tmp/mode.bak.XXXXXX)"
BAKH="$(mktemp /tmp/handlers.bak.XXXXXX)"
BAKA="$(mktemp /tmp/api.bak.XXXXXX)"
N="admin/gateway/notify.py"
BAKN="$(mktemp /tmp/notify.bak.XXXXXX)"
M="admin/gateway/__main__.py"
BAKM="$(mktemp /tmp/gwmain.bak.XXXXXX)"
P="admin/subpages/mode.py"
BAKP="$(mktemp /tmp/submode.bak.XXXXXX)"
cp "$F" "$BAK"
cp "$H" "$BAKH"
cp "$A" "$BAKA"
cp "$N" "$BAKN"
cp "$M" "$BAKM"
cp "$P" "$BAKP"
trap 'cp "$BAK" "$F"; cp "$BAKH" "$H"; cp "$BAKA" "$A"; cp "$BAKN" "$N"; cp "$BAKM" "$M"; cp "$BAKP" "$P"; rm -f "$BAK" "$BAKH" "$BAKA" "$BAKN" "$BAKM" "$BAKP"' EXIT

# 每发变异前把受保护的文件都还原：否则上一发改的文件会带进下一发，
# 结果就没法归因到某一发上。
restore() { cp "$BAK" "$F"; cp "$BAKH" "$H"; cp "$BAKA" "$A"; cp "$BAKN" "$N"; cp "$BAKM" "$M"; cp "$BAKP" "$P"; }

pass=0; fail=0
mut() {  # mut <名字> <替换脚本>
  local name="$1" py="$2"
  restore
  $PY -c "$py" || { echo "  ❌ $name（变异注入失败）"; fail=$((fail+1)); return; }
  if cmp -s "$BAK" "$F" && cmp -s "$BAKH" "$H" && cmp -s "$BAKA" "$A" \
     && cmp -s "$BAKN" "$N" && cmp -s "$BAKM" "$M" && cmp -s "$BAKP" "$P"; then
    echo "  ❌ $name（变异没改到代码——替换串不匹配）"; fail=$((fail+1)); return
  fi
  if bash tests/test_mode_switch.sh > /tmp/mode_mut.log 2>&1; then
    echo "  ❌ $name → 仍全绿（断言没抓住这个缺陷）"; fail=$((fail+1))
  else
    # 报「转红了几条」：只报「红了」不够，红一条和红一片的鉴别力差很远
    local hits
    hits=$(grep -c '❌' /tmp/mode_mut.log)
    echo "  ✅ $name → 转红（${hits} 条断言抓到）"; pass=$((pass+1))
  fi
  restore
}
PY="${PY:-python3}"

echo "== 模式开关 · 变异验证 =="

mut "M1 单次失败即降级" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('if streak < n:','if False:')
open(p,'w',encoding='utf-8').write(s)"

mut "M2 manual 也攒失败账" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('if mode != \"auto\" or note_only:','if note_only:')
open(p,'w',encoding='utf-8').write(s)"

mut "M3 成功不清零" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('self.store.meta_set(K_STREAK, \"0\")\n                return {\"ok\": True','return {\"ok\": True')
open(p,'w',encoding='utf-8').write(s)"

mut "M4 探针好了就自动升回" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('if ok:\n                # 成功一次就清零','if ok:\n                self._set(\"auto\", \"auto-heal\", \"\")\n                # 成功一次就清零')
open(p,'w',encoding='utf-8').write(s)"

mut "M5 阈值 0 被接受" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('return n if n >= 1 else 3','return n')
open(p,'w',encoding='utf-8').write(s)"

mut "M6 默认改成 auto" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('DEFAULT_MODE = \"manual\"','DEFAULT_MODE = \"auto\"')
open(p,'w',encoding='utf-8').write(s)"

mut "M7 探针抛错不兜" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('            except Exception as e:  # noqa: BLE001\n                ok, detail, kind = False, f\"探针自身抛错：{type(e).__name__}: {e}\", \"error\"','            except ZeroDivisionError as e:\n                ok, detail, kind = False, str(e), \"error\"')
open(p,'w',encoding='utf-8').write(s)"

mut "M8 tick 空转（探针只在有人看时才跑）" "
p='$F'; s=open(p,encoding='utf-8').read()
i=s.index('def may_tick'); j=s.index('def needs_tick', i)
seg=s[i:j].replace('    return needs_tick(store)','    return False')
s=s[:i]+seg+s[j:]
open(p,'w',encoding='utf-8').write(s)"

mut "M9 tick 不节流（每次请求都拨上游）" "
p='$F'; s=open(p,encoding='utf-8').read()
i=s.index('def tick_async'); j=s.index('def probe(', i)
seg=s[i:j].replace('        if not may_tick(self.get(), self.store):','        if False:',1)
s=s[:i]+seg+s[j:]
open(p,'w',encoding='utf-8').write(s)"

mut "M10 off 不拦扇出（文档说停摆、机器照派）" "
p='admin/gateway/handlers.py'; s=open(p,encoding='utf-8').read()
s=s.replace('        if mode == \"off\":','        if False:')
open(p,'w',encoding='utf-8').write(s)"

mut "M11 reset 不消降级警报（人确认过了还红着喊）" "
p='admin/gateway/handlers.py'; s=open(p,encoding='utf-8').read()
s=s.replace('            if by == \"auto-trip\":','            if False:')
open(p,'w',encoding='utf-8').write(s)"

mut "M12 本机地址谎报上游健康" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('            if local:','            if False:')
open(p,'w',encoding='utf-8').write(s)"

mut "M13 tick 写对了但没人调（去掉中间件里的驱动）" "
p='admin/gateway/api.py'; s=open(p,encoding='utf-8').read()
s=s.replace('                gw.mode.tick_async()','                pass  # muted')
open(p,'w',encoding='utf-8').write(s)
"

mut "M14 tick 挪到 authorize 里面（401 提前 return，回路只在前台有人时转）" "
p='admin/gateway/api.py'; s=open(p,encoding='utf-8').read()
i=s.index('    def mode_tick(req, nxt):')
j=s.index('    def authorize(req, nxt):')
start=s.rindex('    @r.middleware', 0, i)
block=s[start:j]
s=s[:start]+s[j:]
k=s.index('    def error_shape(req, nxt):')
start2=s.rindex('    @r.middleware', 0, k)
s=s[:start2]+block+s[start2:]
open(p,'w',encoding='utf-8').write(s)
"

mut "M15 匿名也驱动探针（无钥匙就能让网关去拨上游）" "
p='admin/gateway/api.py'; s=open(p,encoding='utf-8').read()
s=s.replace('        if getattr(p, \"cred_kind\", \"none\") != \"none\":','        if True:')
open(p,'w',encoding='utf-8').write(s)
"

mut "M16 mode_status 不记账（看页面永远「没有问题」）" "
p='admin/gateway/handlers.py'; s=open(p,encoding='utf-8').read()
s=s.replace('        p = self.mode.probe()\n        if p.get(\"tripped\"):','        p = self.mode.probe(note_only=True)\n        if p.get(\"tripped\"):')
open(p,'w',encoding='utf-8').write(s)
"

mut "M17 off 只停新增扇出、存量照旧流走" "
p='admin/gateway/handlers.py'; s=open(p,encoding='utf-8').read()
s=s.replace('        if mode == \"off\":\n            # 恢复指令按','        if False:\n            # 恢复指令按')
open(p,'w',encoding='utf-8').write(s)
"

mut "M18 整段中间件删掉（连注册一起没）" "
p='admin/gateway/api.py'; s=open(p,encoding='utf-8').read()
i=s.index('    def mode_tick(req, nxt):')
start=s.rindex('    @r.middleware', 0, i)
j=s.index('    def authorize(req, nxt):')
start2=s.rindex('    @r.middleware', 0, j)
s=s[:start]+s[start2:]
open(p,'w',encoding='utf-8').write(s)
"

mut "M19 只把 tick 挪到 signature 之前（匿名就能驱动）" "
p='admin/gateway/api.py'; s=open(p,encoding='utf-8').read()
i=s.index('    def mode_tick(req, nxt):')
start=s.rindex('    @r.middleware', 0, i)
j=s.index('    def authorize(req, nxt):')
block=s[start:j]; s=s[:start]+s[j:]
k=s.index('    def signature(req, nxt):')
start2=s.rindex('    @r.middleware', 0, k)
s=s[:start2]+block+s[start2:]
open(p,'w',encoding='utf-8').write(s)
"

mut "M20 tick 同步跑在请求线程上（执行臂一卡，请求全跟着卡）" "
p='admin/gateway/mode.py'; s=open(p,encoding='utf-8').read()
i=s.index('def tick_async'); j=s.index('def probe(', i)
seg=s[i:j].replace('''        def _run():''','''        self.tick(); return True

        def _run():''',1)
s=s[:i]+seg+s[j:]
open(p,'w',encoding='utf-8').write(s)
"

mut "M22 连续失败计数不兜脏值（一个脏值让探针抛错 = 永不降级）" "
p='$F'; s=open(p,encoding='utf-8').read()
i=s.index('    def _streak(self):'); j=s.index('    # ---------------- 对外视图', i)
seg=s[i:j].replace('        try:\n            return int(self.store.meta_get(K_STREAK, \"0\") or 0)\n        except (TypeError, ValueError):\n            return 0','        return int(self.store.meta_get(K_STREAK, \"0\"))')
s=s[:i]+seg+s[j:]
open(p,'w',encoding='utf-8').write(s)
"

mut "M23 匿名也驱动探针（只靠站位，不判 cred_kind）" "
p='$A'; s=open(p,encoding='utf-8').read()
s=s.replace('        if getattr(p, \"cred_kind\", \"none\") != \"none\":','        if True:')
open(p,'w',encoding='utf-8').write(s)
"

mut "M24 off 不拦探活（停摆还在后台拨上游）" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('    if mode == \"off\":\n        return False\n    return needs_tick(store)','    return needs_tick(store)')
open(p,'w',encoding='utf-8').write(s)
"

mut "M25 降级不通知（报警器不会响）" "
p='$F'; s=open(p,encoding='utf-8').read()
i=s.index('            self._notify(\"mode.trip\"'); j=s.index('            return {\"ok\": False, \"detail\": detail, \"kind\": kind,\n                    \"mode\": \"manual\"', i)
s=s[:i]+s[j:]
open(p,'w',encoding='utf-8').write(s)
"

# 只拆一层不够：emit() 内部兜了、_notify() 又兜了一层，所以单拆任一层仍然全绿
# （这不是假绿灯，是**双保险**——M26/M26b 两个一起才能把「通知失败顶崩降级」造出来）。
mut "M26 通知失败顶崩降级（只拆 mode 层的 _notify 兜底）" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('        except Exception:  # noqa: BLE001\n            return {\"sent\": False, \"skipped\": \"notify 自身抛错\"}','        except ZeroDivisionError:\n            return {\"sent\": False, \"skipped\": \"notify 自身抛错\"}')
open(p,'w',encoding='utf-8').write(s)
"

mut "M26b 通知失败顶崩降级（两层兜底全拆）" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('        except Exception:  # noqa: BLE001\n            return {\"sent\": False, \"skipped\": \"notify 自身抛错\"}','        except ZeroDivisionError:\n            return {\"sent\": False, \"skipped\": \"notify 自身抛错\"}')
open(p,'w',encoding='utf-8').write(s)
p='$N'; t=open(p,encoding='utf-8').read()
t=t.replace('            except Exception as e:  # noqa: BLE001\n                ok, msg = False, f\"sender 抛错：{type(e).__name__}: {e}\"','            except ZeroDivisionError as e:\n                ok, msg = False, f\"sender 抛错：{type(e).__name__}: {e}\"')
open(p,'w',encoding='utf-8').write(t)
"

mut "M27 通知不去重（同一故障刷屏）" "
p='$N'; s=open(p,encoding='utf-8').read()
s=s.replace('            if (self.store.meta_get(K_LAST_EVENT, \"\") or \"\") == key:','            if False:')
open(p,'w',encoding='utf-8').write(s)
"

mut "M28 地址原样落库（webhook 的 token 露给看板）" "
p='$N'; s=open(p,encoding='utf-8').read()
i=s.index('def mask_url(url):'); j=s.index('def notify_url():', i)
s=s[:i]+'def mask_url(url):\n    return (url or \"\").strip()\n\n\n'+s[j:]
open(p,'w',encoding='utf-8').write(s)
"

mut "M29 发失败也占去重位（发失败变成永不补发）" "
p='$N'; s=open(p,encoding='utf-8').read()
s=s.replace('            if ok:\n                # **成功才记去重标记**','            if True:\n                # **成功才记去重标记**')
open(p,'w',encoding='utf-8').write(s)
"

# M30 只改 __main__.py：CLI 退出码不跟 `ok`，脚本里 `--notify-test && 开工`
#     会在通道没通时照样开工 —— 「坏了」和「好了」退出码一样。
mut "M30 --notify-test 通不通都返回 0（坏通道长成好通道）" "
p='$M'; s=open(p,encoding='utf-8').read()
s=s.replace('            if not r.get(\"ok\"):\n                return 1\n','            if False:\n                return 1\n')
open(p,'w',encoding='utf-8').write(s)
"

# M31 只改 `standing`：把「结论是否过期」这一层拆掉，退回只看 `last.ok`。
#     12.1 照样绿（刚探过本来就该 true），只有 12.2/12.4 会红 —— 这正是
#     「断言正确 ≠ 断言在断言」那一类：不做时间构造，这一发改了也看不出来。
mut "M31 standing 不看保质期（旧结论给现状作保）" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('            \"standing\": (mode in SELF_CONTAINED\n                         or (bool(last.get(\"ok\")) and not fresh[\"stale\"])),','            \"standing\": mode in SELF_CONTAINED or bool(last.get(\"ok\")),')
open(p,'w',encoding='utf-8').write(s)
"

# M32 「从没探过」被当成新鲜：空 at 时 stale=False。
mut "M32 从没探过算新鲜（不知道长成知道而且通）" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('        return {\"at\": 0.0, \"age\": None, \"stale\": True}','        return {\"at\": 0.0, \"age\": None, \"stale\": False}')
open(p,'w',encoding='utf-8').write(s)
"

# M33 过期就顺手把旧结论抹掉：页面不喊了，人也就不知道它曾经通/不通。
mut "M33 过期顺手抹掉旧结论（瞒着人）" "
p='$F'; s=open(p,encoding='utf-8').read()
s=s.replace('        fresh = freshness(last)','        fresh = freshness(last)\n        if fresh[\"stale\"]:\n            last = {}')
open(p,'w',encoding='utf-8').write(s)
"

# M34 切模式顺手探一次 = 造一条「刚探过」的结论。改的是 handlers，不是 mode。
mut "M34 切模式顺手探一次（造出刚探过的假结论）" "
p='$H'; s=open(p,encoding='utf-8').read()
s=s.replace('        return {\"ok\": True, \"mode\": st}\n\n    def mode_probe(','        st[\"probe\"] = self.mode.probe(note_only=True)\n        return {\"ok\": True, \"mode\": st}\n\n    def mode_probe(',1)
open(p,'w',encoding='utf-8').write(s)
"

# M35 页面不显示过期：机器是对的，但没人看得见。
mut "M35 页面不显示「结论已过期」（页面比机器乐观）" "
p='admin/subpages/mode.py'; s=open(p,encoding='utf-8').read()
s=s.replace('    if stale:','    if False:')
s=s.replace(' + (\"　（⚠️ 结论已过期，见上）\" if stale else \"\")','')
open(p,'w',encoding='utf-8').write(s)
"

echo ""
echo "变异：$pass 抓到 / $fail 漏过"
[ "$fail" -eq 0 ] || exit 1
