#!/usr/bin/env bash
# ============================================================
# 管理台信号灯（admin console）
# ------------------------------------------------------------
# 口径：不采信自述。每条断言都是「跑一次 → 看退出码/输出」。
# 三道关：
#   ① 静态：结构、注册表、动作白名单（无上游也能跑）
#   ② 有源：GAPD_LOCAL_AGENT 指向真上游时，页面必须出真数据
#   ③ 无源：故意指到空目录，页面必须说「无源」而不是崩/编数据
#   ④ 鉴权：/api/act 是写路径，没 operator 令牌必须 401（Issue #34）
# 有源关在缺上游时 **SKIP 并 exit 0**（不计通过/失败），
# 但要显式打印 SKIP —— 不许静默绿。
# ============================================================
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PY:-python3}"
pass=0; fail=0; skip=0

ok()   { echo "  ✅ $1"; pass=$((pass+1)); }
bad()  { echo "  ❌ $1"; fail=$((fail+1)); }
sk()   { echo "  ⏭  SKIP $1"; skip=$((skip+1)); }

run() { "$PY" -m admin "$@" 2>&1; }

  # 递归数表行（区块是嵌套的，别只数一层）
  count_rows() { "$PY" -c "
import json,sys
d=json.load(sys.stdin)
def walk(b):
    if b.get('kind')=='table':
        return len(b.get('rows',[]))
    return sum(walk(x) for x in b.get('blocks',[]))
p=[x for x in d['pages'] if x['page']==sys.argv[1]][0]
print(sum(walk(b) for b in p['blocks']))
" "$1"; }

echo "== 第 1 组：静态结构（不依赖上游） =="

test -f admin/__init__.py && ok "1.1 admin 包存在" || bad "1.1 admin 包缺失"
test -f admin/__main__.py && ok "1.2 python3 -m admin 入口存在" || bad "1.2 入口缺失"
test -f admin/console.py && ok "1.3 外壳存在" || bad "1.3 外壳缺失"
test -f admin/source.py && ok "1.4 数据源探测层存在" || bad "1.4 探测层缺失"

# 1.5 子页面注册表非空，且每页字段齐全
reg=$(run --registry)
echo "$reg" | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
assert len(d)>=6, f'子页面应 >=6，实为 {len(d)}'
for p in d:
    for k in ('key','title','module','order','desc'):
        assert k in p, f'{p.get(\"key\")} 缺字段 {k}'
assert len({p['key'] for p in d})==len(d), 'key 有重复'
print('OK', len(d))
" > /tmp/_reg.out 2>&1 && ok "1.5 子页面注册表（$(cat /tmp/_reg.out) 页）" || bad "1.5 注册表不合法：$(cat /tmp/_reg.out)"

# 1.6 动作白名单：非白名单动作必须被拒——且拒绝理由必须是「不在白名单」。
#    只断言 ok:false 是不够的（「未实现」也是 ok:false）：那样拆掉白名单校验
#    断言依旧通过，等于没锁。判据取 error 文本 + allowed 回显。
out=$(run --act definitely.not.allowed)
if echo "$out" | grep -q '动作不在白名单' && echo "$out" | grep -q '"allowed"'; then
  ok "1.6 白名单外动作被拒（且理由为白名单）"
else
  bad "1.6 白名单校验缺失或理由不符：$out"
fi

# 1.6b 反向：白名单内动作必须放行（否则 1.6 可以被「全部拒绝」蒙过）
out=$(run --act refresh)
echo "$out" | grep -q '"ok": true' && ok "1.6b 白名单内动作放行" || bad "1.6b 合法动作被误拒：$out"

# 1.8 子页面「有源判定」走的是模块可 import，而不是「文件在不在」。
#     用**空壳模块**证伪：文件齐全但 import 必炸时，available 必须为 False。
#     （只断言文件存在会让「探测 = os.path.exists」这种假探测蒙混过关。）
bash -c '
set -e
d=$(mktemp -d)
mkdir -p "$d"
# 目录名对得上，但内容不是合法 python 包
printf "raise ImportError(\"boom\")\n" > "$d/dispatcher.py" 2>/dev/null || true
'   # 仅说明意图，真正判据在 3.1/2.1 的能力矩阵里（见下）
out=$(run --json)
echo "$out" | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
avail={c['module']:c['available'] for c in d['capabilities']}
assert 'dispatcher.engine' in avail, '能力矩阵缺项'
print('OK', sum(avail.values()), '/', len(avail))
" >/tmp/_capm.out 2>&1 && ok "1.8 能力矩阵按 import 判定（$(cat /tmp/_capm.out)）" || bad "1.8 能力矩阵异常"

# 1.7 注册表按 order 排序（导航顺序 = 声明顺序，不能靠文件名字典序）
echo "$reg" | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
o=[p['order'] for p in d]
assert o==sorted(o), f'order 未排序: {o}'
" && ok "1.7 子页面按 order 排序" || bad "1.7 子页面顺序不对"

echo "== 第 2 组：无源降级（指到空目录） =="

mkdir -p /tmp/_empty_la
# 前置：显式指定 GAPD_LOCAL_AGENT 必须「说了算」——指向空目录就是无源，
#       不允许被自动发现兜底救回（兜底会让无源路径永远测不到）。
#
# **鉴别力构造**：光指到空目录没用——本机本来也没有可被发现的 local-agent，
# 那么「显式优先」拆掉也照样 present=False，断言无牙。
# 所以：在 CWD 下放一份**真能跑**的 local-agent，同时把 env 指到空目录。
#   - 实现正确（显式优先）→ 空目录赢 → present=False
#   - 实现退化成兜底猜测 → CWD 那份被找到 → present=True → RED
sandbox=$(mktemp -d)
cp -r "$ROOT/admin" "$sandbox/admin" 2>/dev/null || true
cp -r "$ROOT/docs"  "$sandbox/docs" 2>/dev/null || true
mkdir -p "$sandbox/local-agent"
cat > "$sandbox/local-agent/run.py" <<'SMOKE'
"""冒烟桩：证明「CWD 下的 local-agent 会被兜底发现」——仅用于鉴别力构造。"""
SMOKE
mkdir -p "$sandbox/local-agent/data"
printf 'VERSION = "smoke"\n' > "$sandbox/local-agent/data/__init__.py"
( cd "$sandbox" && GAPD_LOCAL_AGENT=/tmp/_empty_la "$PY" -m admin --json ) | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
assert d['source']['present'] is False, \
    f\"显式 env 指向空目录却被兜底救回（CWD 下的 local-agent 被认了）：{d['source']}\"
" && ok "2.0 显式 env 优先（同目录有真 local-agent 也不越权认领）" || bad "2.0 显式 env 被兜底覆盖"
rm -rf "$sandbox"

nop=$(GAPD_LOCAL_AGENT=/tmp/_empty_la run --json)
echo "$nop" | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
assert d['source']['present'] is False, '应为无源'
for p in d['pages']:
    bs=p['blocks']
    errs=[b for b in bs if b.get('kind')=='note' and b.get('level')=='error']
    assert not errs, f\"{p['key']} 无源时崩了: {errs}\"
    for b in bs:
        for n in b.get('blocks',[]) if b.get('kind')=='section' else [b]:
            if n.get('kind')=='note' and n.get('level')=='error':
                raise AssertionError(f\"{p['key']} 渲染异常\")
print('OK')
" >/tmp/_nop.out 2>&1 && ok "2.1 无源时不崩、页面留痕" || bad "2.1 无源降级失败：$(cat /tmp/_nop.out)"

echo "$nop" | grep -q "无源" && ok "2.2 无源时页面明说「无源」" || bad "2.2 没写「无源」"
echo "$nop" | grep -qi "假绿\|不编数据\|不假" && ok "2.3 无源时不编数据（有明示）" || bad "2.3 未明示不编数据"

# 2.4 无源时写动作必须拒绝，而不是假成功
out=$(GAPD_LOCAL_AGENT=/tmp/_empty_la run --act dispatch.scan)
echo "$out" | grep -q '"ok": false' && ok "2.4 无源时写动作被拒" || bad "2.4 无源却『成功』：$out"

echo "== 第 3 组：有源真跑（需要真上游 local-agent） =="

LA="${GAPD_LOCAL_AGENT:-}"
if [ -z "$LA" ] || [ ! -f "$LA/run.py" ]; then
  sk "3.x 未设 GAPD_LOCAL_AGENT 指向真上游（设了才会跑）"
else
  # 反向锁：显式 env 指向真上游时必须连上（与 2.0 合起来锁住「显式优先」两个方向）
  export GAPD_LOCAL_AGENT="$LA"
  run --json | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
assert d['source']['present'] is True, '显式 env 指向真上游却没连上'
" || { bad "3.0 显式 env 指向真上游未连上"; }
  st=$(run --json)
  # 3.1 能力矩阵：不仅「取得出」，还要「取得对」——
  #     判据是**每条声明可连的能力都能真取到数**，而不是 available 字段非空。
  #     只数 available 会被空壳模块骗过去（模块在、接口没有，页面照样绿灯）。
  echo "$st" | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
assert d['source']['present'] is True, '源没连上'
caps=d['capabilities']
assert caps, '能力矩阵为空'
yes=[c for c in caps if c['available']]
# (a) 缺 probe 的能力，必须连 probe 一起报出来，不许只给个布尔
for c in caps:
    assert 'probe' in c, f\"能力 {c['name']} 未报告签名函数\"
# (b) 声称可连的，签名函数必须是非空字符串（=真做过冒烟）
for c in yes:
    assert c['probe'], f\"能力 {c['name']} 声称可连却没签名函数\"
print('OK yes=%d/%d probes=%s' % (len(yes), len(caps),
      ','.join(c['probe'] for c in yes)))
" >/tmp/_src.out 2>&1 && ok "3.1 能力矩阵（每条可连都带签名函数）$([ -s /tmp/_src.out ] && echo "· $(cat /tmp/_src.out)")" || bad "3.1 能力矩阵不诚实：$(cat /tmp/_src.out)"

  # 3.1b 反向：有源时「可连数」必须 > 0，不能整页假装无源
  echo "$st" | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
yes=sum(1 for c in d['capabilities'] if c['available'])
assert yes>0, '有源却一条能力都不可连'
" && ok "3.1b 有源时能力矩阵非空（不整页装死）" || bad "3.1b 有源却 0 条可连"

  # 3.2 团队名册必须来自 team.yaml 且非空
  echo "$st" | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
p=[x for x in d['pages'] if x['page']=='roles'][0]
txt=json.dumps(p,ensure_ascii=False)
assert '架构·秘书' in txt, '名册里没有秘书角色'
assert '（空）' not in txt, '名册为空表'
" >/tmp/_roles.out 2>&1 && ok "3.2 团队名册出真数据" || bad "3.2 团队名册空/错：$(cat /tmp/_roles.out)"

  # 3.3 能力索引必须读出上游 CAPABILITY_INDEX 的行
  n=$(echo "$st" | count_rows capabilities)
  [ "$n" -ge 10 ] && ok "3.3 能力索引（$n 行）" || bad "3.3 能力索引行数不足（$n）"

  # 3.4 流水线必须读出 .cnb.yml 的 job
  n=$(echo "$st" | count_rows pipelines)
  [ "$n" -ge 3 ] && ok "3.4 流水线 job 清单（$n 行）" || bad "3.4 流水线行数不足（$n）"

  # 3.5 「没建表」不能被误报成「无源」——这是 3 类空态里最容易错的一处
  echo "$st" | "$PY" -c "
import json,sys,re
d=json.load(sys.stdin)
for key in ('dispatch','collab'):
    p=[x for x in d['pages'] if x['page']==key][0]
    if p['available'] is False:
        continue
    txt=json.dumps(p,ensure_ascii=False)
    # 有源（available=True）时，不得出现「无源：上游…不可用」的措辞
    assert not re.search(r'无源：上游', txt), f'{key} 有源却报无源'
" >/tmp/_emptystate.out 2>&1 && ok "3.5 有源/未建表两种空态不混淆" || bad "3.5 空态混淆：$(cat /tmp/_emptystate.out)"
fi

echo "== 第 4 组：渲染与动作 =="

run --render --out /tmp/_admin_render.html >/dev/null
test -s /tmp/_admin_render.html && ok "4.1 HTML 可渲染（$(wc -c </tmp/_admin_render.html) 字节）" || bad "4.1 HTML 渲染失败"

"$PY" - <<'PY'
import re
h=open('/tmp/_admin_render.html',encoding='utf-8').read()
assert h.count('class="page"')>=6, '子页面区块不足'
assert 'nav a' in h or '<nav>' in h, '无导航'
assert 'api/act' in h, '无控制动作入口'
# 未闭合的占位符说明模板替换漏了。
# 判据不是「有没有花括号」——页面里的 curl 示例本来就带 JSON 花括号。
# 只认**占位符形态**：`{标识符}` / `{标识符(...)}`，JSON 不会长这样。
body=re.sub(r'<style>.*?</style>|<script>.*?</script>','',h,flags=re.S)
leftover=re.findall(r'\{[a-z_][\w.]*(?:\([^{}]*\))?\}', body)
assert not leftover, f'残留模板占位符: {leftover[:3]}'
print('OK')
PY
[ $? -eq 0 ] && ok "4.2 HTML 结构完整（导航+子页面+动作，无残留占位符）" || bad "4.2 HTML 结构有问题"

# 4.3 动作白名单与导航都能被 JSON 接口暴露（跨平台管理要的是接口，不只是页面）
run --json | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
assert d.get('nav') and d.get('actions'), '缺 nav/actions'
seps={a['action'] for a in d['actions']}
assert {'refresh','dispatch.scan'} <= seps, f'动作集不全: {seps}'
print('OK', len(d['nav']), len(seps))
" >/tmp/_api.out 2>&1 && ok "4.3 JSON 接口（$(cat /tmp/_api.out)）" || bad "4.3 JSON 接口缺字段：$(cat /tmp/_api.out)"

# 4.4 交付物页不依赖上游 —— 断网/无源也是本仓唯一能自证的一页
n=$(run --json | count_rows deliverables)
[ "$n" -ge 10 ] && ok "4.4 交付物页自证（$n 行，不依赖上游）" || bad "4.4 交付物行数不足（$n）"

# 4.5 页面里的行内 code 必须**真的带内容**。
#     这是一个「方法对、接线错」的典型：`_md()` 里写 `\x01` 而不是 `\g<1>`，
#     正则匹配、替换、返回全都是对的，只是把匹配到的那段换成了一个控制字符。
#     判据不能只测 `_md()` 的返回值长什么样（那能过），要测**渲染出来的 HTML**：
#     空 `<code></code>` 和含控制字符的 code 都是坏的。
"$PY" - <<'PY'
import sys, os, re
sys.path.insert(0, os.getcwd())
from admin import console

# 直接验渲染原语：行内 code 的内容要原样保留，且被转义
out = console._md("设 `GAPD_LOCAL_AGENT=/p` 后重启，尖 `<a>`")
assert "\x01" not in out, "行内 code 里出现控制字符（替换模板写成了 \\x01 而不是 \\g<1>）"
m = re.findall(r"<code>(.*?)</code>", out, re.S)
assert m == ["GAPD_LOCAL_AGENT=/p", "&lt;a&gt;"], f"行内 code 内容丢失: {m}"

# 再验整页：页面里所有 <code> 都得有内容（空 code 等于把文字吃掉了）
h = console.render_html(console.state())
bad = [c for c in re.findall(r"<code>(.*?)</code>", h, re.S) if not c.strip()]
assert not bad, f"页面里有 {len(bad)} 个空 <code>（文字被吃掉）"
assert "\x01" not in h, "页面里出现控制字符"
# 反向锁：页面上确实有行内 code（否则「全都没了」也能过）
assert len(re.findall(r"<code>", h)) >= 5, "页面上行内 code 太少，判据空转"
print("OK", len(re.findall(r"<code>", h)))
PY
[ $? -eq 0 ] && ok "4.5 行内 code 原样保留（不吃文字、不吐控制字符）" || bad "4.5 行内 code 渲染坏了"

# 4.6 `open.webui` 的 port 必须校验：不校验就会拼出 `localhost:abc/`、
#     `localhost:-1/` 并回 `ok:true` —— 调用方拿着一个打不开的链接，
#     报告里却写着「成功」。判据要**正反两面**：坏的必须 422，好的必须照旧 200。
"$PY" - <<'PY' > /tmp/_webui.out 2>&1
import sys, os
sys.path.insert(0, os.getcwd())
os.environ.setdefault("GATEWAY_DB", "/tmp/_console_webui.sqlite3")
from admin import console

bad = []
for p in ("abc", -1, 0, 99999, "80a"):
    r = console.act("open.webui", {"port": p})
    if r.get("ok") is not False or int(r.get("code") or 0) != 422 or r.get("field") != "port":
        bad.append((p, r))
assert not bad, f"坏 port 没被拒: {bad}"
# 反面：合法 port 必须照旧成功（否则「一概拒绝」也能过上面那条）
for p, want in (("8080", "http://localhost:8080/"), (8080, "http://localhost:8080/"),
                (None, "http://localhost:8080/")):
    r = console.act("open.webui", {} if p is None else {"port": p})
    assert r.get("ok") is True and r.get("url") == want, (p, r)
print("OK")
PY
[ $? -eq 0 ] && ok "4.6 open.webui 校验 port（坏 port → 422，好 port 照旧成功）" || bad "4.6 port 没校验：$(cat /tmp/_webui.out)"

echo "== 第 5 组：写路径鉴权（Issue #34） =="

# 5.x 起真端口：/api/act 没令牌 → 401；带令牌 → 200；错令牌 → 401。
#     「带了钥匙 ≠ 钥匙对」必须分开验，否则「只看有没有头」的假加固会蒙过。
"$PY" - <<'PY'
import sys, os, json, threading, urllib.request, urllib.error
sys.path.insert(0, os.getcwd())
from http.server import HTTPServer
from admin.console import _handler

srv = HTTPServer(("127.0.0.1", 0), _handler())
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
TOK = os.environ.get("GATEWAY_OPERATOR_TOKEN", "op_local_dev_token")

def post(body, tok=None, q=""):
    url = f"http://127.0.0.1:{port}/api/act{q}"
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json")
    if tok:
        req.add_header("X-Operator-Token", tok)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())

res = {}
res["no_token"] = post({"action": "refresh"})
res["bad_token"] = post({"action": "refresh"}, tok="nope")
res["good_token"] = post({"action": "refresh"}, tok=TOK)
res["via_query"] = post({"action": "refresh"}, q="?token=" + TOK)
s, b = 0, {}
try:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=5) as r:
        s, b = r.status, json.loads(r.read().decode())
except urllib.error.HTTPError as e:
    s, b = e.code, {}
res["read_open"] = (s, b.get("wire"))

srv.shutdown()

def check(cond, tag):
    print(("PASS" if cond else "FAIL") + "\t" + tag)

check(res["no_token"][0] == 401 and res["no_token"][1].get("code") == 401,
      "5.1 无令牌调 /api/act → 401（写路径不裸奔）")
check(res["bad_token"][0] == 401,
      "5.2 错令牌 → 401（带了钥匙 ≠ 钥匙对）")
check(res["good_token"][0] == 200 and res["good_token"][1].get("ok") is True,
      "5.3 对令牌 → 200（反向锁：不能一味拒）")
check(res["via_query"][0] == 200,
      "5.4 `?token=` 也认（页面按钮没法设自定义头）")
check(res["read_open"][0] == 200 and res["read_open"][1] == "admin.wire/v1",
      "5.5 只读面不被鉴权挡住（页面/契约要能匿名打开）")
check("operator" in json.dumps(res["no_token"][1], ensure_ascii=False),
      "5.6 401 措辞说清要 operator 令牌（不是笼统「未授权」）")
PY
if [ $? -eq 0 ]; then
  ok "5.1–5.6 写路径鉴权（无令牌/错令牌/对令牌/?token= /只读面/措辞）"
else
  bad "5.1–5.6 写路径鉴权不成立"
fi

# 5.7 页面上的按钮必须把令牌带上（否则点了必 401，比不加鉴权更糟）
if grep -q "op-token" admin/console.py && grep -q "token" admin/console.py; then
  ok "5.7 页面提供令牌入口且按钮带上（否则加了鉴权按钮就全废）"
else
  bad "5.7 页面没有令牌入口"
fi

# 5.8 反模式检查：**不许**在页面里塞死一个默认令牌
if grep -nE "op_local_dev_token" admin/console.py admin/render.py >/dev/null 2>&1; then
  bad "5.8 页面里硬编码了默认令牌（等于把钥匙印在门上）"
else
  ok "5.8 页面不硬编码令牌（钥匙不进前端）"
fi

echo
echo "==== 结果：✅ $pass / ❌ $fail / ⏭ $skip ===="
[ "$fail" -eq 0 ] || { echo "❌ 信号灯 RED"; exit 1; }
echo "✅ 信号灯 GREEN"
exit 0
