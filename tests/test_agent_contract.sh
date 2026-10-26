#!/usr/bin/env bash
# ============================================================
# 信息契约信号灯（wire v1 + 指令正则）
# ------------------------------------------------------------
# 这一套锁的是「agent 能不能把管理台读对、驱动对」：
#   1 契约形状    wire 信封字段、标记、四态取值域
#   2 文本可切分  `@kv 键：值` 能被一条正则切干净（含冒号/竖线/换行等脏值）
#   3 事实一致性  facts 与 text 必须对得上，且不许有「沉默的假绿」
#   4 投影一致    HTML / wire / text / flat 四种投影来自**同一份数据**
#   5 指令正则    解析器 + 对外注册表正则，两边对同一批样例给出同一结论
#   6 动作面      白名单内外、语法错、无源三种失败必须**可区分**
#   7 降级        管理台自己坏掉时也要有形状（不许裸 500）
# 无需网络、无需上游 local-agent。
# ============================================================
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PY:-python3}"
pass=0; fail=0

ok()  { echo "  ✅ $1"; pass=$((pass+1)); }
bad() { echo "  ❌ $1"; fail=$((fail+1)); }

run() { "$PY" -m admin "$@" 2>&1; }
OUT="$(mktemp /tmp/contract_XXXXXX.out)"
trap 'rm -f "$OUT"' EXIT

echo "== 第 1 组：契约形状 =="

run --wire > "$OUT" || bad "1.0 --wire 失败"
head -1 "$OUT" | grep -q '^# 管理台 · 契约 v1$' \
  && ok "1.1 首行是带版本的口头行（grep 得到）" || bad "1.1 缺版本行"

for m in '@@console' '@@page ' '@title ' '@source ' '@avail ' '@@section ' '@kv ' '@@note ' '@@table ' '@row ' '@@endpage'; do
  grep -q -- "$m" "$OUT" && ok "1.2 标记齐全：$m" || bad "1.2 缺标记：$m"
done

# 1.3 页正文必须 @@page/@@endpage 配对（不配对说明渲染被截断）。
#     注意 @@console 段里的清单也以 `@@page` 开头 —— 那是「有这些页」，
#     不是页开始。按 `@@endconsole` 切开，只数正文那段（两种都数会假红）。
np=$("$PY" -c "
import sys
txt=open(sys.argv[1],encoding='utf-8').read()
body=txt.split('@@endconsole',1)[1] if '@@endconsole' in txt else txt
print(sum(1 for l in body.splitlines() if l.startswith('@@page ')))
" "$OUT")
ne=$("$PY" -c "
import sys
txt=open(sys.argv[1],encoding='utf-8').read()
body=txt.split('@@endconsole',1)[1] if '@@endconsole' in txt else txt
print(sum(1 for l in body.splitlines() if l.startswith('@@endpage')))
" "$OUT")
[ "$np" = "$ne" ] && [ "$np" -gt 0 ] && ok "1.3 正文段 @@page/@@endpage 配对（$np 对）" \
  || bad "1.3 页面标记不配对：$np vs $ne"

# 1.4 页头属性全在且取值域合法
"$PY" - "$OUT" <<'PY'
import re, sys
txt = open(sys.argv[1], encoding="utf-8").read()
nav = txt.split("@@endconsole")[0]
rows = re.findall(r"^@@page (\S+) status=(\S+) source=(\S+) ok=(\S+) valid=(\S+)$",
                  nav, re.M)
assert rows, "没解析到页头行"
for page, st, src, okv, valid in rows:
    assert st in ("ok", "warn", "error", "off"), f"{page} 状态越域：{st}"
    assert src in ("self", "upstream", "none"), f"{page} 来源越域：{src}"
    assert okv in ("true", "false") and valid in ("true", "false")
print("OK", len(rows), "页")
PY
[ $? -eq 0 ] && ok "1.4 页头属性齐 + 取值域合法" || bad "1.4 页头属性越域"

# 1.5 JSON 侧的同一批字段也在
run --json | "$PY" -c "
import json,sys
d=json.load(sys.stdin)
for k in ('wire','ok','status','nav','pages','facts','summary','order'):
    assert k in d, f'缺顶层字段 {k}'
assert d['wire']=='admin.wire/v1', d['wire']
assert set(d['summary']['by_status'])=={'ok','warn','error','off'}
for p in d['pages']:
    for k in ('page','title','status','ok','source','available','blocks','facts','text','regex'):
        assert k in p, f\"页 {p.get('page')} 缺字段 {k}\"
print('OK', len(d['pages']), len(d['facts']))
" > "$OUT" 2>&1 && ok "1.5 JSON 信封字段齐（$(cat "$OUT")）" || bad "1.5 JSON 信封缺字段：$(cat "$OUT")"

# 1.6 顶层 ok = 所有页里最差的那个（「部分坏了」不许报绿）
"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
from admin import console
d = console.state()
worst = "ok"
for p in d["pages"]:
    if {"error":0,"warn":1,"ok":2,"off":3}[p["status"]] < {"error":0,"warn":1,"ok":2,"off":3}[worst]:
        worst = p["status"]
assert d["status"] == worst, (d["status"], worst)
assert d["ok"] == (worst != "error")
# 反向：把一页改成 error，顶层必须跟着掉下来
pages = [dict(p) for p in d["pages"]]
pages[0]["status"] = "error"
from admin.contract import aggregate
assert aggregate(pages)["ok"] is False, "一页 error 时顶层仍报 ok"
print("OK")
PY
[ $? -eq 0 ] && ok "1.6 顶层 ok/status 由最差页决定（不部分假绿）" || bad "1.6 顶层 ok 与页状态不一致"

echo "== 第 2 组：文本可被一条正则切干净 =="

"$PY" - <<'PY'
import sys, os, re
sys.path.insert(0, os.getcwd())
from admin import console, contract

d = console.state()
# 脏值样本：冒号（全/半角）、竖线、换行、markdown、空值 —— 都是真实出现过的
d["pages"][0]["facts"] = [
    {"k": "脏.a", "v": "键里有冒号: 值里有冒号：都有", "status": "ok", "note": ""},
    {"k": "脏.b", "v": "有|竖线|很多", "status": "ok", "note": ""},
    {"k": "脏.c", "v": "", "status": "warn", "note": "空值"},
    {"k": "脏.d", "v": "带 `code` 和 **星号**", "status": "ok", "note": ""},
]
text = "\n".join([
    "@@page 脏", "@title 脏页", "@source self", "@avail yes", "@@section 脏",
] + ["@kv %s：%s" % (f["k"], f["v"]) for f in d["pages"][0]["facts"]]
  + ["@@endpage"])

got = contract.facts_from_text(text)
want = {f["k"]: f["v"] for f in d["pages"][0]["facts"]}
assert got == want, f"切分不一致\n得：{got}\n要：{want}"

# 单行形态：值里的冒号必须归到值，不能被当成键值分隔符
m = contract.FACT_RE.search("@kv 脏.a：键里有冒号: 值里有冒号：都有")
assert m.group("key") == "脏.a", m.group("key")
assert m.group("value") == "键里有冒号: 值里有冒号：都有", m.group("value")
print("OK", len(want))
PY
[ $? -eq 0 ] && ok "2.1 值里的冒号/竖线/空值/反引号都切得对" || bad "2.1 事实切分出错"

# 2.2 `@row` 的转义契约：正文里的 `|` 必须写成 `\|`
run --wire | "$PY" -c "
import re,sys
txt=sys.stdin.read()
for line in txt.splitlines():
    if not line.startswith('@row '): continue
    # 未转义的裸竖线只能是分隔符：断言「去掉分隔符后没有空单元格塌陷」
    cells=re.split(r'(?<!\\\\\\\\)\\|', line[5:])
    assert all(c.strip() != '' or c=='' for c in cells)
print('OK')
" >/dev/null 2>&1 && ok "2.2 @row 行可切分（分隔符不被值污染）" || bad "2.2 @row 切分失败"

# 2.3 facts 与 text 必须一一对得上（同一份数据两种投影）
"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
from admin import console, contract
d = console.state()
for p in d["pages"]:
    parsed = contract.facts_from_text(p["text"])
    for f in p["facts"]:
        assert f["k"] in parsed, f"{p['page']} 的 facts 里有 `{f['k']}`，text 里没有"
        assert parsed[f["k"]] == f["v"], f"{p['page']}.{f['k']} 两边值不一致：{parsed[f['k']]!r} vs {f['v']!r}"
print("OK")
PY
[ $? -eq 0 ] && ok "2.3 facts ↔ text 逐条一致（同一事实源）" || bad "2.3 facts 与 text 不一致"

echo "== 第 3 组：不许沉默的假绿 =="

"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
from admin import console
d = console.state()
by = {p["page"]: p for p in d["pages"]}

# 3.1 无源（本机没上游）时：上游页必须 off，页面上要有 warn 说明
#     先把「无源」这个前提坐实——不然这条断言在有源机器上会假过
import importlib
from admin import source
src = source.Source()

def has_note(blocks):
    """递归找提示 —— 提示一般写在 section 里，只看一层会假红（踩过）。"""
    for b in blocks:
        if b.get("kind") == "note" and b.get("level") in ("warn", "error"):
            return True
        if has_note(b.get("blocks") or []):
            return True
    return False

if not src.present:
    for key in ("overview", "dispatch", "collab", "roles", "capabilities", "pipelines"):
        p = by[key]
        assert p["status"] == "off", f"{key} 无源却是 {p['status']}"
        assert has_note(p["blocks"]), f"{key} 无源却没留痕"
    print("OK 无源 6 页均 off 且留痕")
else:
    print("SKIP 本机有源（第 3 组只锁无源路径）")
PY
[ $? -eq 0 ] && ok "3.1 无源页状态为 off 且页面留痕" || bad "3.1 无源页状态/留痕不对"

# 3.2 自持页不许受上游影响：拔掉上游它们仍然是 ok
"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
os.environ["GAPD_LOCAL_AGENT"] = "/tmp/_definitely_not_here"
from admin import console
from admin import source
assert source.Source().present is False
by = {p["page"]: p for p in console.state()["pages"]}
for key in ("gateway", "deliverables"):
    assert by[key]["status"] == "ok", f"{key} 自持页在无源时变成 {by[key]['status']}"
    assert by[key]["source"] == "self"
print("OK")
PY
[ $? -eq 0 ] && ok "3.2 自持页（网关/交付物）无源时仍 ok" || bad "3.2 自持页被上游状态带偏"

# 3.3 空表必须是 warn，不能算 ok —— 「0 行」不该看起来和「有 10 行」一样
"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
from admin.contract import project
facts = project([{"kind": "section", "title": "S", "blocks": [
    {"kind": "table", "title": "空表", "headers": ["a"], "rows": []},
]}])["facts"]
f = [x for x in facts if x["k"] == "S.空表.rows"][0]
assert f["v"] == "0" and f["status"] == "warn", f
# 反向：有行就必须是 ok（不然「全都 warn」也能蒙过这条）
facts = project([{"kind": "section", "title": "S", "blocks": [
    {"kind": "table", "title": "有表", "headers": ["a"], "rows": [["1"]]},
]}])["facts"]
f = [x for x in facts if x["k"] == "S.有表.rows"][0]
assert f["status"] == "ok", f
print("OK")
PY
[ $? -eq 0 ] && ok "3.3 空表=warn、非空表=ok（0 行不冒充正常）" || bad "3.3 空表状态不对"

# 3.4 页面渲染异常必须变成 error 页而不是带崩整台
"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
from admin import console, subpages

class BoomPage(subpages.SubPage):
    def __init__(self):
        super().__init__("boom", "炸", "x", self.build, order=999, desc="d")
    def build(self, ctx):
        raise RuntimeError("炸了")

orig_reg, orig_get = subpages.registry, subpages.get
subpages.registry = lambda _=None: sorted(
    orig_reg(None) + [BoomPage().describe()], key=lambda x: (x["order"], x["key"]))
subpages.get = lambda key, _=None: (BoomPage() if key == "boom" else orig_get(key, _))
try:
    d = console.state()
finally:
    subpages.registry, subpages.get = orig_reg, orig_get
p = [x for x in d["pages"] if x["page"] == "boom"][0]
assert p["status"] == "error", p["status"]
assert p["ok"] is False
assert d["ok"] is False, "整台应因一页 error 而 ok:false"
assert "炸了" in (p.get("crashed") or ""), p.get("crashed")
print("OK")
PY
[ $? -eq 0 ] && ok "3.4 页面崩溃 → 该页 error + 整台 ok:false（不裸崩）" || bad "3.4 页面崩溃处理不对"

echo "== 第 4 组：四种投影来自同一份数据 =="

"$PY" - <<'PY'
import sys, os, re
sys.path.insert(0, os.getcwd())
from admin import console, contract
d = console.state()
text = contract.to_wire_text(d)

# 4.1 每个页标识都进 wire 文本
for p in d["pages"]:
    assert re.search(r"^@@page %s\b" % re.escape(p["page"]), text, re.M), p["page"]

# 4.2 每页的事实都能从 wire 文本里取回，值一致。
#     用契约自带的 `page_blocks()` 切——手写 `split("@@page x")` 会切进
#     `@@console` 的清单行，拿到上一页的内容。这条断言最初就是这么红的。
blocks = contract.page_blocks(text)
assert set(blocks) == {p["page"] for p in d["pages"]}, (sorted(blocks), )

# 4.2b 切页必须砍掉 `@@console` 段。**构造分歧点**才有鉴别力：
#      过滤后正文只剩子集，清单仍是全量 —— 清单里的页**不能**出现在切页结果里。
#      （不加这条时，把 `body = text` 的守卫拆掉也照样通过：因为清单与正文同集，
#      两种实现在这份数据上给出同一个答案。断言正确 ≠ 有鉴别力。）
from admin.console import _handler
sub = _handler()._state_doc({"page": "gateway", "format": "wire"})
stext = contract.to_wire_text(sub)
sblocks = contract.page_blocks(stext)
assert set(sblocks) == {"gateway"}, (
    f"切页把 @@console 清单里的页也切进来了：{sorted(sblocks)}")
assert len(sub["nav"]) > 1, "这条断言需要「清单比正文多」才有意义"
for p in d["pages"]:
    got = contract.facts_from_text(blocks[p["page"]])
    for f in p["facts"]:
        assert got.get(f["k"]) == f["v"], f"{p['page']}.{f['k']}"
print("OK")
PY
[ $? -eq 0 ] && ok "4.1+4.2 wire 文本与 pages[].facts 一致" || bad "4.1+4.2 wire 文本与 JSON 不一致"

# 4.3 flat 只是「去掉 blocks」，事实一字不差
"$PY" - <<'PY'
import sys, os, json, subprocess
sys.path.insert(0, os.getcwd())
from admin import console
full = console.state()
# 直接调内部投影函数，不起端口（起端口的那组在 7.2）
from admin.console import _handler
doc = _handler()._state_doc({"format": "flat"})
assert "blocks" not in doc["pages"][0]
assert doc["pages"][0]["facts"] == full["pages"][0]["facts"], "flat 动了事实"
assert doc["summary"] == full["summary"]
i = _handler()._state_doc({"format": "wire"})
assert "blocks" not in i["pages"][0]
assert i["pages"][0]["facts"] == full["pages"][0]["facts"]
print("OK")
PY
[ $? -eq 0 ] && ok "4.3 flat/wire 只做减法，事实与 state 完全一致" || bad "4.3 投影间事实不一致"

# 4.4 text 投影一行一条且条数 = 事实总数
n=$(run --facts | grep -c ' = ')
tot=$(run --json | "$PY" -c "import json,sys;print(len(json.load(sys.stdin)['facts']))")
[ "$n" -eq "$tot" ] && ok "4.4 --facts 行数与事实总数一致（$n）" \
  || bad "4.4 --facts 行数 $n ≠ 事实总数 $tot"

# 4.5 `?page=` 是过滤不是裁剪：导航仍是全量
"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
from admin.console import _handler
allp = _handler()._state_doc({})
sub = _handler()._state_doc({"page": "gateway"})
assert len(sub["pages"]) == 1
assert len(sub["nav"]) == len(allp["nav"]), "过滤页面时把导航也裁了"
assert sub["summary"]["pages"] == 1
print("OK")
PY
[ $? -eq 0 ] && ok "4.5 page 过滤只筛渲染、不裁导航" || bad "4.5 page 过滤语义不对"

echo "== 第 5 组：指令正则（解析器 ↔ 对外注册表） =="

"$PY" - <<'PY'
import sys, os, re
sys.path.insert(0, os.getcwd())
from admin import order, console

# 5.1 正例：都该解析成预期的 verb/args
CASES = [
    ("dispatch.scan", "dispatch.scan", {}),
    ("dispatch.scan  --drain  # 扫完顺手放行", "dispatch.scan", {"drain": True}),
    ("refresh", "refresh", {}),
    ('refresh --payload={"dry": true}', "refresh", {"dry": True}),
    ("refresh payload={}", "refresh", {}),
    ('dispatch.scan payload={"n": 3, "s": "x"}', "dispatch.scan", {"n": 3, "s": "x"}),
    ('refresh comment="重采 一次"', "refresh", {"comment": "重采 一次"}),
    ("refresh comment=abc", "refresh", {"comment": "abc"}),
    ("dispatch.scan --port 8080", "dispatch.scan", {"port": 8080}),
    ("dispatch.scan --port=8080", "dispatch.scan", {"port": 8080}),
    ("refresh --port 8090 --force", "refresh", {"port": 8090, "force": True}),
    # `#` 在 JSON 字符串里不算注释起点（踩过，别改回去）
    ('dispatch.scan payload={"a": "b # c"}  # 注释', "dispatch.scan", {"a": "b # c"}),
    # 孤立的 `--` 当分隔符收下并忽略，不该报错
    ("refresh --x --", "refresh", {"x": True}),
    ("dispatch.scan --x --y", "dispatch.scan", {"x": True, "y": True}),
]
for line, verb, args in CASES:
    got = order.parse_command(line)
    assert got["verb"] == verb, (line, got["verb"], verb)
    assert got["args"] == args, (line, got["args"], args)

# 5.2 注释必须与参数分开，且不吞进值
got = order.parse_command("dispatch.scan  --drain  # 扫完顺手放行")
assert got["comment"] == "扫完顺手放行", got
assert "--drain" not in got["comment"]
assert got["args"] == {"drain": True}

# 5.3 反例：看不懂的必须**抛**，不许静默通过
for bad in ["", "noVerbHere", "rm -rf /", "..", "-x", "1+1", "gc-collect"]:
    try:
        order.parse_command(bad)
    except ValueError:
        pass
    else:
        raise AssertionError(f"看不懂却通过了：{bad!r}")
# 5.3b 单段动词只在白名单里放行：strict 模式下 `refresh` 必须被拒。
#      这条是「语法层 ≠ 权限层」的锁 —— 判据前移了，就要证明它真的前移了。
try:
    order.parse_command("refresh", flat_ok=())
except ValueError:
    pass
else:
    raise AssertionError("strict 模式下单段动词 `refresh` 不该通过")
assert order.parse_command("refresh")["verb"] == "refresh"
print("OK", len(CASES), "正例")
PY
[ $? -eq 0 ] && ok "5.1-5.3 指令解析：14 正例 + 7 反例 + 单段动词显式放行" \
  || bad "5.1-5.3 指令解析不对"

# 5.4 往返：build 出来的行必须能被 parse 读回来。
#     口径**不是恒等**：`{"payload": {...}}` 会写成 `--payload={...}` 这个语法糖，
#     解析回来是把 payload 的字段展开到顶层（这正是它要表达的）。
#     所以自检走 `build_command_checked()`（契约的一部分），断言它 ok。
#     恒等口径会逼着放弃语法糖，或者让这条断言变成空转——两者都不行。
"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
from admin import order
CASES = [
    {}, {"drain": True}, {"port": 8080}, {"comment": "重采 一次"},
    {"payload": {"dry": True}}, {"payload": {"n": 3, "s": "x"}},
    {"port": 8090, "force": True},
]
for args in CASES:
    for style in ("flag", "pow"):
        line = order.build_command("dispatch.scan", args, "说明", style=style)
        # ① build 出来的行必须可解析
        got = order.parse_command(line)
        assert got["verb"] == "dispatch.scan", (style, args, line)
        assert got["comment"] == "说明", (style, args, line, got)
        # ② 契约自带的自检必须判 ok（它自己知道语法糖的语义）
        _, good, detail = order.build_command_checked("dispatch.scan", args, "说明")
        assert good, (style, args, detail)
        # ③ 非语法糖参数必须逐字回来
        for k, v in args.items():
            if k == "payload":
                continue
            assert got["args"].get(k) == v, (style, args, line, got["args"])
        # ④ 语法糖：payload 的字段要被展开到顶层（丢了就是真丢语义）
        for pk, pv in (args.get("payload") or {}).items():
            assert got["args"].get(pk) == pv, (style, args, line, got["args"])
print("OK", len(CASES), "组 × 2 写法")
PY
[ $? -eq 0 ] && ok "5.4 往返：build → parse（含引号值/JSON 语法糖，两种写法）" \
  || bad "5.4 指令往返丢参数"

# 5.5 对外注册表里的正则，必须比解析器**更严**（不是「都对」而是「都不漏」）
"$PY" - <<'PY'
import sys, os, re
sys.path.insert(0, os.getcwd())
from admin import order, console

reg = {r["verb"]: r for r in order.registry(console.ACTIONS)}
assert set(reg) == set(console.ACTIONS), "注册表与白名单不同源"

good = ["dispatch.scan", "dispatch.scan --drain", "dispatch.scan  --drain  # 注释",
        "refresh", "refresh payload={}"]
# 坏样例只放「能不能拼出第二条命令」的形态。
# `--oops` 不放这里：它在**语法层**合法（就是个开关），该不该许可是白名单的事——
# 把权限问题塞进语法断言，会让这条断言对「白名单放宽」也变得敏感，那是另一条锁。
bad = ["dispatch.scan; rm -rf /", "dispatch.scan | cat", "dispatch.scan && x",
       "dispatch.scan > /tmp/f", "dispatch.scan $(x)", "dispatch.scanX"]
for verb, r in reg.items():
    rx = re.compile(r["regex"]["fullmatch"])
    for line in good:
        if not line.startswith(verb):
            continue
        assert rx.match(line), f"{verb} 的正则漏了合法行：{line!r}"
    for line in bad:
        if not line.startswith(verb):
            continue
        assert not rx.match(line), f"{verb} 的正则放过了：{line!r}"
    # 动词必须被严格钉死（前缀匹配 = 可用 `dispatch.scanX` 绕过）
    assert not rx.match(verb + "X"), f"{verb} 的正则没钉死动词"

# 5.5b 正则 ↔ 解析器**必须同结论**（这是「正则化」这三个字的重点：
#      对外给出的正则不能比实现松，也不能比实现紧）
for line in ["dispatch.scan", "dispatch.scan --drain",
             "dispatch.scan  --drain  # 注释", "dispatch.scan --port 8080",
             "dispatch.scan --port=8080", 'dispatch.scan --comment="a b"',
             "dispatch.scan payload={}", 'dispatch.scan payload={"n": 3}',
             "dispatch.scan; rm -rf /", "dispatch.scan | cat", "dispatch.scanX",
             "dispatch.scan && x", "dispatch.scan $(x)", "dispatch.scan > /tmp/f"]:
    rx = re.compile(reg["dispatch.scan"]["regex"]["fullmatch"])
    in_regex = bool(rx.match(line))
    try:
        order.parse_command(line)
        in_parser = True
    except ValueError:
        in_parser = False
    assert in_regex == in_parser, (
        f"正则与解析器结论不一致：{line!r} 正则={in_regex} 解析器={in_parser}")
print("OK", len(reg))
PY
[ $? -eq 0 ] && ok "5.5 各动作的对外正则：合法行不漏、越界行不放" || bad "5.5 对外正则太松/太紧"

# 5.6 注册表要能被 `grep` 出来，且带可复制的 curl
run --cmds > "$OUT"
grep -q '"grammar"' "$OUT" && grep -q '"fullmatch"' "$OUT" && grep -q '"curl"' "$OUT" \
  && ok "5.6 --cmds 给出文法 + 正则 + curl" || bad "5.6 --cmds 不完整"

echo "== 第 6 组：动作面的三种失败必须可区分 =="

"$PY" - <<'PY'
import sys, os
sys.path.insert(0, os.getcwd())
from admin import console

# (a) 语法错 → 400 + grammar 回显（用户写错了）：不是指令
a = console.act(line="rm -rf /")
assert a["ok"] is False and a.get("code") == 400, a
assert "grammar" in a, "语法错没回显文法"
assert "allowed" not in a, "语法错不该回白名单（那会让人以为动作存在）"

# (b) 白名单外 → 403 + allowed 回显（用户不该做）：
#     用**形态合法但未被许可**的动词，才是真的打在白名单这一层
b = console.act("agents.list")          # 结构化的，直接打白名单
assert b["ok"] is False and b.get("code") == 403, b
assert set(b["allowed"]) == set(console.ACTIONS), b["allowed"]
assert "grammar" not in b, "白名单错不该回文法"

# (c) 无源 → 执行不了，但不是语法/权限问题。
#     注意：这一路只在**真无源**时出现。环境里若指向了「模块在、库没建表」的
#     真上游，(c) 会走到 (f) 那一类，措辞不同——那不叫失败，叫分类正确。
#     所以这里只锁「不是语法/权限错」，措辞归属交给下面的分类断言。
c = console.act("dispatch.scan")
if c["ok"] is False:
    assert "code" not in c or c["code"] != 400, f"无源/未建表不该是语法错：{c}"
    assert not c.get("allowed"), f"无源/未建表不该回白名单：{c}"
    if not c.get("uninitialized"):
        assert "无 local-agent 源" in c["error"], c

# (d) 白名单内且无副作用 → 必须成功（不然「全拒」也能过 (a)(b)）
d = console.act("refresh")
assert d["ok"] is True, d

# (f) 第四类：**上游接了、但库没建表**——既不是语法错也不是越权，更不是无源。
#     这一路只有「有源 + 未建表」时才出现，无源环境跑不到，所以在这里显式构造：
#     注入一个「模块在、一调用就报 no such table」的假源。
#     不构造就漏检——第六组原本只认三类，第四类一冒头（真上游未建表）直接红。
class _UninitSource:
    present = True
    def module(self, name):
        class _M:
            def Dispatcher(self_inner):
                raise RuntimeError("no such table: dispatch")
        return _M() if name == "dispatcher.engine" else None

f = console.act("dispatch.scan", src=_UninitSource())
assert f["ok"] is False, f
assert f.get("uninitialized") is True, f"未建表没被标出来：{f}"
assert "init_schema" in f.get("hint", ""), f"没给出正确修法（该指向 init_schema）：{f}"

# (e) 四类失败的错误文本必须**互不相同**（不然调用方分不清）
msgs = {a["error"], b["error"], c.get("error"), f["error"]}
assert len(msgs) == len([m for m in msgs if m]), f"错误文本有重复：{msgs}"
print("OK")
PY
[ $? -eq 0 ] && ok "6.1 语法错/越权/无源/未建表四类失败可区分（含反向：合法动作必须成功）" \
  || bad "6.1 动作失败不可区分"

# 6.2 白名单是唯一事实源：页面出现的动作必须在白名单里
"$PY" - <<'PY'
import sys, os, json
sys.path.insert(0, os.getcwd())
from admin import console
d = console.state()
allowed = set(console.ACTIONS)
for p in d["pages"]:
    for c in p.get("cmds") or []:
        assert c["verb"] in allowed, f"{p['page']} 声明了白名单外动作 {c['verb']}"
    for b in p["blocks"]:
        for inner in ([b] if b.get("kind") == "toolbar" else (b.get("blocks") or [])):
            for it in inner.get("items") or []:
                assert it["action"] in allowed, it
# 反向：白名单里的动作至少被一页声明，或出现在全局动作表里（不许有死条目）
declared = {c["verb"] for p in d["pages"] for c in (p.get("cmds") or [])}
global_acts = {a["action"] for a in d["actions"]}
assert allowed <= (declared | global_acts), f"白名单有死条目：{allowed - declared - global_acts}"
print("OK")
PY
[ $? -eq 0 ] && ok "6.2 页面动作 ⊆ 白名单（且白名单无死条目）" || bad "6.2 页面动作与白名单不一致"

# 6.3 每个白名单动作都要有可复制的一行指令
run --json | "$PY" -c "
import json,sys
from admin.order import parse_command
d=json.load(sys.stdin)
for a in d['actions']:
    c=parse_command(a['line'])
    assert c['verb']==a['action'], (a['action'], a['line'])
print('OK', len(d['actions']))
" > "$OUT" 2>&1 && ok "6.3 每个动作都有一行可解析的指令（$(cat "$OUT")）" \
  || bad "6.3 动作缺指令/指令不可解析：$(cat "$OUT")"

echo "== 第 6b 组：准入裁决的可解释性（规则层） =="

"$PY" - <<'PY'
import sys, os, json, tempfile
sys.path.insert(0, os.getcwd())
from admin.gateway import rules

# 6b.1 非法 `then.state` 必须归一到 pending，且**报告**归一化发生过。
#      不报的话「规则的 state 写错了」就没人知道，静默生效比报错更糟。
rp = tempfile.mktemp(suffix=".json")
open(rp, "w").write(json.dumps({"rules": [
    {"id": "bad-state", "when": {}, "then": {"admit": True, "state": "retired"}}]}))
v = rules.evaluate({"name": "a", "project": "x", "endpoint": "http://h"},
                   rules.load_rules(rp))
assert v["admit"] is True, v
assert v["state"] == "pending", f"非法 state 没归一：{v['state']}"
assert v["state_normalized"] is True, "归一化发生了却没报告"
os.remove(rp)

# 6b.2 合法 state 不许被误判成「归一化过」（不然 6b.1 可以靠「永远报 true」蒙过）
rp2 = tempfile.mktemp(suffix=".json")
open(rp2, "w").write(json.dumps({"rules": [
    {"id": "ok-state", "when": {}, "then": {"admit": True, "state": "active"}}]}))
v = rules.evaluate({"name": "a", "project": "x", "endpoint": "http://h"},
                   rules.load_rules(rp2))
assert v["state"] == "active" and v["state_normalized"] is False, v
os.remove(rp2)

# 6b.3 默认规则集里：`then` 要么**不写** state（拒就是不建记录，没有目标状态），
#      要么写了就必须合法。自带数据不许违规。
for r in rules.load_rules():
    st = (r.get("then") or {}).get("state")
    assert st is None or st in rules.ADMIT_STATES, (r.get("id"), st)
    # 反向：admit=True 的规则**必须**给 state —— 不然「放行到哪」是没定义的
    if (r.get("then") or {}).get("admit"):
        assert st in rules.ADMIT_STATES, f"{r.get('id')} 放行却没给合法 state：{st}"

# 6b.4 裁决必须可解释：逐条 `stages` + 命中的那条有 id 和理由
v = rules.evaluate({"name": "a", "project": "trusted-org", "endpoint": "http://h"})
assert v["rule"] and v["reason"], v
assert len(v["stages"]) >= 2, "没给出逐条命中记录"
assert all("rule" in s and "hit" in s for s in v["stages"]), v["stages"]
print("OK")
PY
[ $? -eq 0 ] && ok "6b.1-6b.4 规则层：state 归一化 + 可解释（stages/rule/reason）" \
  || bad "6b 规则层裁决不合法"

# 6b.5 幂等以 name 为键、**跨项目**成立 —— 挡的是「重跑同一批注册」
"$PY" - <<'PY'
import sys, os, tempfile
sys.path.insert(0, os.getcwd())
os.environ["GATEWAY_DB"] = tempfile.mktemp(suffix=".sqlite3")
from admin.gateway.handlers import Gateway
from admin.gateway.store import Store
gw = Gateway(Store(os.environ["GATEWAY_DB"]))

a = gw.register({"name": "dup", "project": "p1", "endpoint": "http://h/1"})
a_id = a["agent"]["agent_id"]
# 同项目重跑 → 幂等
b = gw.register({"name": "dup", "project": "p1", "endpoint": "http://h/1"})
assert b.get("idempotent") is True and b["agent"]["agent_id"] == a_id, b
# 换项目重跑 → **还是幂等**（同名=同一身份，不制造第二份）
c = gw.register({"name": "dup", "project": "p2", "endpoint": "http://h/2"})
assert c.get("idempotent") is True, c
assert c["agent"]["agent_id"] == a_id, "同名却建了第二个身份"
assert "既有 project=p1" in c["note"], c["note"]
# 不是同名的不受影响（反向：幂等不能宽到「谁来都返回同一个人」）
d = gw.register({"name": "other", "project": "p1", "endpoint": "http://h/3"})
assert not d.get("idempotent")
assert d["agent"]["agent_id"] != a_id
assert gw.store.count_agents() == 2, gw.store.count_agents()
os.remove(os.environ["GATEWAY_DB"])
print("OK")
PY
[ $? -eq 0 ] && ok "6b.5 幂等按 name 跨项目成立（且不宽到「谁都返回同一人」）" \
  || bad "6b.5 幂等键不对"

echo "== 第 7 组：降级也要有形状 =="

"$PY" - <<'PY'
import sys, os, json
sys.path.insert(0, os.getcwd())
from admin.contract import degraded, to_wire_text
d = degraded("模拟内部错误", wire_reason="console-internal-error")
assert d["ok"] is False and d["status"] == "error"
assert d["reason"] == "console-internal-error"
assert "模拟内部错误" in d["message"]
t = to_wire_text(d)
assert "status=error" in t and "reason=console-internal-error" in t, t
assert "@@endconsole" in t
print("OK")
PY
[ $? -eq 0 ] && ok "7.1 降级文档有形状（ok:false + reason + 可读文本）" || bad "7.1 降级文档不合法"

# 7.2 起真端口，验证四类失败都返回**有形状的 JSON**（不是裸 500 / HTML）
"$PY" - <<'PY'
import sys, os, json, threading, urllib.request, urllib.error
sys.path.insert(0, os.getcwd())
from http.server import HTTPServer
from admin.console import _handler

srv = HTTPServer(("127.0.0.1", 0), _handler())
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()

# Issue #34 起 `/api/act` 是**鉴权过的写路径**：不带令牌一律 401。
# 这里统一带上 operator 令牌——本组验的是「响应形状」，不是鉴权（鉴权在网关第 7 组）。
OP_TOKEN = os.environ.get("GATEWAY_OPERATOR_TOKEN", "op_local_dev_token")

def call(path, body=None, method="GET", token=True, tokval=None):
    url = f"http://127.0.0.1:{port}{path}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Operator-Token", tokval or OP_TOKEN)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"_raw": raw[:120]}

s, b = call("/api/state"); assert s == 200 and b["wire"] == "admin.wire/v1"
s, b = call("/api/state?format=wire"); assert "pages" in b and "blocks" not in b["pages"][0]
s, b = call("/api/state?format=flat"); assert "blocks" not in b["pages"][0]
s, b = call("/api/nope"); assert s == 404 and b["ok"] is False and "path" in b
s, b = call("/api/act", {"line": "rm -rf /"}, "POST")
assert s == 400 and b.get("grammar"), (s, b)
s, b = call("/api/act", {"action": "gc-collect"}, "POST")
assert s == 403 and "allowed" in b, (s, b)
# 形态不合法 → 400（不是 403）：两层不能混
s, b = call("/api/act", {"line": "gc-collect"}, "POST")
assert s == 400 and b.get("grammar"), (s, b)
s, b = call("/api/act", {"action": "refresh"}, "POST")
assert s == 200 and b["ok"] is True, (s, b)
# 第五类：没有 operator 令牌 → 401，且**形状不变**（仍是有形状的 JSON）
s, b = call("/api/act", {"action": "refresh"}, "POST", token=False)
assert s == 401 and b.get("ok") is False and b.get("code") == 401, (s, b)
# 错的令牌 ≠ 对的令牌：不能「带了就算」
s, b = call("/api/act", {"action": "refresh"}, "POST")
s2, b2 = call("/api/act", {"action": "refresh"}, "POST", tokval="wrong")
assert s2 == 401 and b2.get("ok") is False, (s2, b2)
srv.shutdown()
print("OK")
PY
[ $? -eq 0 ] && ok "7.2 真端口：5 类响应都有形状（含 401 未鉴权 / 400 / 403 / 404）" || bad "7.2 HTTP 响应形状不对"

echo "== 第 8 组：签名口径的「文档承诺 ↔ 代码实现」一致性 =="
# 手册 §6.6 承诺了三件事，凡是承诺就都要能被验，否则下一位会照着错的写客户端。

"$PY" - > "$OUT" 2>&1 <<'PY2'
import os, sys
sys.path.insert(0, os.getcwd())
from admin.gateway import signing as sg, auth

# 8.1 agent 自签：手册说「HMAC 密钥 = salt$sha256(salt|gk_)」，代码必须是同一个
gk = "gk_" + "ab" * 16
salt = "0011223344556677"
mat = sg.key_digest(gk, salt)
assert mat == auth.hash_secret(gk, salt), "key_digest 与库里的哈希算法不一致"
hdr = sg.sign(gk, "GET", "/x", None, key_id=f"agent:agt_1@{salt}")
v = auth._verify_by_hash(auth.hash_secret(gk, salt), hdr, "GET", "/x", None)
assert v["ok"], f"agent 自签验不过：{v['reason']}"
print("OK 8.1")

# 8.2 query 进签名：两种写法（带参 / 排序打乱）必须签出同一串；缺 query 必须不同
a = sg.string_to_sign("GET", "/x?b=2&a=1", None, 1, "n" * 8)
b = sg.string_to_sign("GET", "/x?a=1&b=2", None, 1, "n" * 8)
c = sg.string_to_sign("GET", "/x", None, 1, "n" * 8)
assert a == b, "query 顺序不同签出不同串（客户端与服务端会分叉）"
assert a != c, "带 query 与不带 query 签出同一串（参数没被保护）"
print("OK 8.2")

# 8.3 `ak_` 不能当签名密钥：必须明确返回「这条路走不通」，而不是硬签出坏头
kid, key = sg.signing_material("ak_" + "cd" * 16, "agt_1", salt)
assert kid is None and key is None, f"ak_ 被当成签名密钥了：{kid}"
print("OK 8.3")

# 8.4 key_id 的整串形状（手册让对接方「原样照抄」）
assert sg.parse_agent_key_id(f"agent:agt_1@{salt}") == "agt_1"
assert sg.parse_agent_salt(f"agent:agt_1@{salt}") == salt
assert sg.parse_agent_key_id("operator") is None
print("OK 8.4")
PY2
if grep -q "^OK 8\.1" "$OUT" && grep -q "^OK 8\.4" "$OUT"; then
  ok "8.1 agent 自签口径与手册一致（key_digest == 库里的 salt\$sha256）"
  ok "8.2 query 进签名（顺序无关、缺参不同）"
  ok "8.3 ak_ 不被当作签名密钥（提前说清，而非签出坏头）"
  ok "8.4 key_id 整串可解析（agent:<id>@<salt>）"
else
  bad "8 签名口径与手册不一致"; cat "$OUT"
fi

echo
echo "==== 结果：✅ $pass / ❌ $fail ===="
[ "$fail" -eq 0 ] || { echo "❌ 信号灯 RED"; exit 1; }
echo "✅ 信号灯 GREEN"
exit 0
