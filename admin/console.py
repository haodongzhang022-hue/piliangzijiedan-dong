# -*- coding: utf-8 -*-
"""管理台 · 外壳与路由。

一个页面（管理台），侧边栏挂子页面；子页面在 `admin/subpages/` 下**注册即出现**，
不用改这里一行（新增页 = 新增一个文件导出 `PAGE`）。

三条路由：

    GET  /                 管理台（hash 路由到子页面）
    GET  /api/state[?p=k]  当前各子页面数据（JSON，供脚本/其它平台消费）
    POST /api/act          控制动作（真落到上游模块，不是假按钮）**要 operator 令牌**

`/api/act` 是**写路径**（能扫上游队列、放行 auto 意图），Issue #34 起必须带
`X-Operator-Token`。内网没鉴权时它能被同网段随手调——「能造成大麻烦」
指的就是这类副作用点，而不是页面本身。

Issue #34 之后那轮又补了**签名**（`admin/gateway/signing.py`），并顺手收掉了
「把令牌放进查询串」那条路：会进浏览器历史、Referer、书签和任何一层
访问日志——**门开着，钥匙挂在门上**。现在浏览器路径改成：

    1. `POST /api/session` 换一次握手令牌（`X-Operator-Token` 带头，不进 URL）
    2. 之后页面用握手令牌调 `/api/act`；服务端以 `HttpOnly` Cookie 下发
    3. 签名路径仍在：部署方开 `GATEWAY_REQUIRE_SIGNING=1` 时，
       终端/CI 用 `Authorization: Gateway-HMAC ...` 调 `/api/act`

动作白名单写死在本文件，`subpages` 只声明「想做什么」，能不能做由这里判——
权限与副作用点集中，不散在页面里。

## 给 agent 读的那一层（wire v1）

页面是给人看的，接口是给机器读的——这两件事不能共用一份输出。
所以每页除了 `blocks`（人看），还会有由 `admin.contract` 投影出来的
`facts` / `text` / `regex`（机器读）。同一份区块，两种投影，不写两遍数据。

`?format=` 选投影：

    state（默认） 全量 JSON（blocks + wire）
    wire          只出 wire 信封（页面 + 事实 + 正则，最小面）
    text          一行一条事实，`grep`/`rg` 直接用
    flat          不带 blocks 的 JSON（体量小，适合移动端/窄带宽）

## 控制动作可以「说话」

`POST /api/act` 收两种 body：

    {"action": "dispatch.scan", "payload": {...}}          结构化
    {"line":   "dispatch.scan --payload={\"dry\": true}"}   指令行（regex 驱动）

指令行的文法与正则见 `admin/order.py`，注册表可从 `/api/cmds` 取。
"""
import html
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from admin import contract as _contract        # noqa: E402
from admin.gateway import auth as _gw_auth      # noqa: E402
from admin.gateway import signing as _gw_signing  # noqa: E402

#: 浏览器握手用 Cookie 名。`HttpOnly` + `SameSite=Strict`：
#: 页面脚本读不到、跨站请求带不出去 —— 比把它塞进查询串强的地方正在这里。
SESSION_COOKIE = "admin_session"
from admin import render as _render            # noqa: E402
from admin import order as _order              # noqa: E402
from admin import source as _source            # noqa: E402
from admin import subpages as _subpages        # noqa: E402

# ---------------------------------------------------------------------------
# 动作白名单：action -> (说明, 处理函数名)。页面里出现的 action 必须在这里，
# 否则按钮点了也只回 403 —— 「页面能点」与「后端允许」是两件事。
# ---------------------------------------------------------------------------
ACTIONS = {
    "dispatch.scan":    "触发上游调度中枢扫一轮事件源",
    "dispatch.drain":   "放行上游 Action 队列里的 auto 意图",
    "open.webui":       "给出上游实时面板地址（本台不重复实现）",
    "refresh":          "清缓存并重采运行态",
    # Issue #37：模式开关的两个动作。**放在本仓这一侧**（不走上游）——
    # 上游挂了这两个还得能用，否则「降级之后没法恢复」。
    "mode.probe":       "体检一次执行臂（auto 下跌到阈值会当场降级）",
    "mode.reset":       "清失败计数（不清模式；恢复 auto 用 mode.switch）",
}

#: 动作的补充说明（形态给对接方看：哪些参数有意义、落到哪个上游入口）。
#: 不放在 ACTIONS 里是为了让 ACTIONS 保持「一句话说明」的朴素形态——
#: 那份是给人看的白名单，这份是给对接方读的契约。
ACTION_META = {
    "dispatch.scan": {"needs_source": True, "params": ["dry"],
                      "note": "dry=true 时只扫不落库"},
    "dispatch.drain": {"needs_source": True, "params": [],
                       "note": "放行队列里的 auto 意图"},
    "open.webui": {"needs_source": False, "params": ["port"],
                   "note": "上游面板由 dispatcher.webui 提供，本台只报地址"},
    "refresh": {"needs_source": False, "params": [],
                "note": "本台无缓存，refresh 只是语义上的重采"},
    # `needs_source: False` 是关键：这两个动作**不许**依赖上游可用。
    "mode.probe": {"needs_source": False, "params": [],
                   "note": "探针只看执行臂通不通；manual/off 下也照报"},
    "mode.reset": {"needs_source": False, "params": [],
                   "note": "清连续失败计数；恢复自动派单还要切 mode=auto"},
}


# ---------------------------------------------------------------------------
# 数据采集（一次性把各页需要的运行态取齐，页面 builder 只读 ctx）
# ---------------------------------------------------------------------------
def collect(src=None):
    src = src or _source.Source()
    ctx = {"source": src}
    if src.present:
        ctx["dispatch"] = _source.dispatcher_overview(src)
        ctx["collab"] = _source.collab_overview(src)
        ctx["roles"] = _source.team_roles(src)
        ctx["capabilities"] = _source.capability_index(src)
        ctx["pipelines"] = _source.pipelines(src)
        ctx["entries"] = _source.entries_overview(src)
    else:
        missing = {"ok": False, "note": "无 local-agent 源"}
        ctx.update({"dispatch": missing, "collab": missing, "roles": missing,
                    "capabilities": missing, "pipelines": missing,
                    "entries": missing})
    # 模式开关**与上游无关**：上游挂了这一项照样要采到（Issue #37 的核心）。
    ctx["mode"] = _read_mode()
    ctx["capabilities_matrix"] = _capability_matrix(src)
    return ctx


def _read_mode():
    """读本仓自持的模式状态。读不到如实报，不编一个「auto 正常运行中」。"""
    try:
        from admin.gateway.store import Store
        from admin.gateway.mode import ModeRuntime
        st = Store()
        try:
            return {"ok": True, "mode": ModeRuntime(st).status(), "db": st.path}
        finally:
            st.close()
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "note": f"{type(e).__name__}: {e}"}


def _capability_matrix(src):
    """能力矩阵：管理台认得的上游模块，此刻能不能 import。"""
    defs = [
        ("调度中枢", "dispatcher.engine"),
        ("Action 队列", "dispatcher.queue"),
        ("驳回迭代", "dispatcher.reject"),
        ("路由派发", "dispatcher.router"),
        ("协作引擎", "collab.engine"),
        ("协作存储", "collab.store"),
        ("数据层", "data.admin"),
        ("三入口适配", "entries.adapter"),
        ("聚合控制页", "entries.dashboard"),
        ("桥接闭环", "entries.bridge"),
    ]
    out = []
    for name, mod in defs:
        # 可连判据：模块 import 成功 **且** 真的带着我们认识的接口。
        # 只看「不是 None」会让一个空壳模块伪装成「可连」——能力矩阵就失去意义。
        m = src.module(mod)
        probe = src.PROBES.get(mod)
        avail = m is not None and (probe is None or hasattr(m, probe))
        out.append({"name": name, "module": mod, "available": avail,
                    "probe": probe or "",
                    "note": "" if avail else "上游未提供 / 未接线 / 缺接口"})
    return out


def _page_status(ctx, desc, blocks):
    """页级状态：把「这页到底能不能用」压成一个词。

    四态里最容易混的是 off / error：
      - `error` = 该有数据却没有（源在、库没建表，或者页面自己炸了）；
      - `off`   = 这页本来就不打算有数据（无源，且不是本仓职责）。
    混一起会让 agent 把「还没接上」当成「坏了」，或反过来。
    """
    for b in blocks:
        if b.get("kind") == "note" and b.get("level") == "error":
            return "error"
        for inner in (b.get("blocks") or []) if b.get("kind") == "section" else []:
            if inner.get("kind") == "note" and inner.get("level") == "error":
                return "error"
    if desc.get("source") == "self":
        return "ok"
    if desc.get("source") == "none" or not ctx["source"].present:
        return "off"
    # 有源但这次没采到 → 有缺口（可能是库没初始化）
    for key in ("dispatch", "collab", "roles", "capabilities", "pipelines"):
        d = ctx.get(key)
        if isinstance(d, dict) and d.get("db_uninit"):
            return "warn"
    return "ok"


def _page_source(desc):
    """页的数据来源：self（本仓自持）/ upstream（探测上游）/ none（无源）。

    注意这是**声明的来源类别**，不是当下连没连上——没连上时
    `source` 仍是 `upstream`（它本来该来自上游），而 `status` 会是 `off`。
    「该来自哪」和「此刻有没有」是两件事，混成一个字段就没法区分
    「这页本来就不依赖上游」和「这页依赖上游但上游没接」。
    """
    if desc.get("source"):
        return desc["source"]
    return "upstream"


def _wire_nav_filtered(doc, want):
    """`?page=` 过滤：只要某些页。导航保留全量——过滤的是「渲染什么」，
    不是「有哪些页」。这样一次请求拿到子集，但知道全集长什么样。"""
    want = {w for w in (want or []) if w}
    if not want:
        return doc
    doc = dict(doc)
    doc["pages"] = [p for p in doc["pages"] if p["page"] in want]
    doc["facts"] = [f for f in doc["facts"] if f["page"] in want]
    doc["summary"] = dict(doc.get("summary") or {})
    doc["summary"]["pages"] = len(doc["pages"])
    doc["summary"]["facts"] = len(doc["facts"])
    return doc


def state(src=None, pages=None):
    """管理台全量状态：子页面注册表 + 各页数据 + 能力矩阵 + wire 投影。

    单页崩了不能带崩整台——那页会变成一条 error 提示，并在 wire 里
    标成 `status: error`。这比 500 好：500 让调用方失去「其他页还好不好」的信息。
    """
    src = src or _source.Source()
    ctx = collect(src)
    out_pages = []
    for desc in _subpages.registry(src.root):
        page = _subpages.get(desc["key"], src.root)
        try:
            blocks = page.builder(ctx)
            crashed = None
        except Exception as e:  # noqa: BLE001  页面崩了不能带崩整个台子
            crashed = f"{type(e).__name__}: {e}"
            blocks = [{"kind": "note", "level": "error",
                       "text": f"页面渲染异常：{crashed}"}]
        source = _page_source(desc)
        status = _page_status(ctx, desc, blocks)
        env = _contract.envelope(
            page=desc["key"], title=desc["title"], blocks=blocks,
            status=status, source=source, page_desc=desc["desc"],
            order=desc["order"], available=desc["available"],
            page_regex={},
            cmds=_page_cmds(blocks),
            actions=_actions_public(),
            crashed=crashed,
        )
        out_pages.append(env)

    doc = _contract.aggregate(out_pages, console="admin-console", version="0.2.0",
                              source={
                                  "local_agent": src.root,
                                  "present": src.present,
                                  "upstream_repo": _source.upstream_repo(src),
                                  "kind": "upstream" if src.present else "none",
                              },
                              capabilities=ctx.get("capabilities_matrix", []),
                              actions=_actions_public(),
                              order={"grammar": _order.GRAMMAR,
                                     "registry": _order.registry(ACTIONS)})
    return _wire_nav_filtered(doc, pages)


def _page_cmds(blocks):
    """把页面上声明的动作与它所在区块的标题一起报出来（`@@cmd` 行）。"""
    out = []

    def walk(bs, section=""):
        for b in bs:
            if b.get("kind") == "section":
                walk(b.get("blocks") or [], b.get("title") or section)
            elif b.get("kind") == "toolbar":
                for it in b.get("items") or []:
                    out.append({"verb": it.get("action"), "section": section,
                                "desc": it.get("desc") or it.get("label") or ""})

    walk(blocks)
    return out


def _actions_public():
    """动作的对外形态：白名单 + 元信息 + 可复制指令。"""
    out = []
    for k, v in ACTIONS.items():
        meta = ACTION_META.get(k) or {}
        out.append({"action": k, "desc": v, "needs_source": meta.get("needs_source", False),
                    "params": meta.get("params", []), "note": meta.get("note", ""),
                    "line": _order.build_command(k)})
    return out


# ---------------------------------------------------------------------------
# 控制动作（唯一副作用入口）
# ---------------------------------------------------------------------------
def act(action=None, payload=None, src=None, line=None):
    """执行一个动作。

    两个入口共用一个白名单：
      - `action` + `payload`：结构化（面板按钮、脚本）
      - `line`：一行指令（`dispatch.scan --drain  # 注释`），由 `admin.order` 解析

    `line` 解析失败 → `ok:false` + 文法回显；动词不在白名单 → `ok:false` + 白名单回显。
    两条都必须**可区分**：前者是「你写错了」，后者是「你不该做」。
    """
    src = src or _source.Source()
    if line is not None:
        try:
            cmd = _order.parse_command(line)
        except ValueError as e:
            return {"ok": False, "error": str(e), "code": 400,
                    "verb": None, "grammar": _order.GRAMMAR}
        action, parsed = cmd["verb"], cmd["args"]
        payload = dict(payload or {})
        for k, v in parsed.items():
            payload.setdefault(k, v)
    payload = payload or {}
    if action not in ACTIONS:
        return {"ok": False, "error": f"动作不在白名单：{action}", "code": 403,
                "allowed": list(ACTIONS)}
    if action == "refresh":
        return {"ok": True, "note": "重采运行态（本台无缓存）"}
    if action == "open.webui":
        # 端口必须校验：不校验就会拼出 `http://localhost:abc/`、`localhost:-1/`
        # 这类**不存在的地址还回 ok:true** —— 调用方拿着它去点，得到的是一个
        # 打不开的链接，而报告里写的是「成功」。参数错了就回 422，
        # 别把「客户端写错参数」渲染成一个看起来正常的 url。
        raw_port = payload.get("port", 8080)
        try:
            port = int(str(raw_port).strip())
        except (TypeError, ValueError):
            return {"ok": False, "code": 422, "field": "port",
                    "error": f"port 必须是整数，收到 {raw_port!r}",
                    "port_range": [1, 65535]}
        if not 1 <= port <= 65535:
            return {"ok": False, "code": 422, "field": "port",
                    "error": f"port 超出范围 [1,65535]，收到 {port}",
                    "port_range": [1, 65535]}
        return {"ok": True, "note": "上游实时面板由 dispatcher.webui 提供",
                "url": f"http://localhost:{port}/",
                "hint": "python -m local-agent.dispatcher.cli web --port %d" % port}
    if action in ("mode.probe", "mode.reset"):
        # **本仓自持**：不碰上游、不需要 `src.present`。上游挂了这两个动作更要能用
        # —— 降级之后没法恢复，那降级就是死路。
        try:
            from admin.gateway.handlers import Gateway
            gw = Gateway()
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}",
                    "hint": "网关模块不可用时这两个动作只能走 CLI"}
        try:
            if action == "mode.probe":
                return gw.mode_probe(actor="console")
            return gw.mode_reset(actor="console")
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    if action in ("dispatch.scan", "dispatch.drain"):
        if not src.present:
            return {"ok": False, "error": "无 local-agent 源，动作无法执行"}
        mod = src.module("dispatcher.engine")
        if mod is None or not hasattr(mod, "Dispatcher"):
            return {"ok": False, "error": "上游 dispatcher.engine.Dispatcher 不可用"}
        try:
            d = mod.Dispatcher()
            if action == "dispatch.scan":
                report = d.scan_once()
                drained = d.drain()
                return {"ok": True, "scanned": report.get("scanned"),
                        "stats": report.get("stats"), "drained": drained}
            return {"ok": True, "drained": d.drain()}
        except Exception as e:  # noqa: BLE001
            # 第四类失败：「上游接了，但库没建表」——既不是语法错，也不是越权，
            # 更不是无源。混进「无源」会把人指去接线上游，而正确动作是跑 init_schema()。
            # 判据与 admin/source.py 的 db_uninit 同源（同一批措辞）。
            err = f"{type(e).__name__}: {e}"
            if "no such table" in err or "does not exist" in err:
                return {"ok": False, "error": err, "uninitialized": True,
                        "hint": "上游库尚未初始化：先跑一次上游 data.schema.init_schema()"}
            return {"ok": False, "error": err}
    return {"ok": False, "error": "未实现"}


# ---------------------------------------------------------------------------
# HTML 外壳（单文件，无前端依赖；靠 hash 路由在子页面间切）
#
# 一页两个视角，用 Tab 切：
#   「面板」  人看：表格 / 键值 / 提示
#   「契约」  agent 看：wire 文本 + 事实表，含可复制的正则与指令
# 这不是两套 UI —— 是同一份数据（区块）的两种投影，接页面时只写区块。
# ---------------------------------------------------------------------------
_CSS = """
:root{--bg:#0f1419;--panel:#151a22;--panel2:#131820;--line:#2a2f3a;
--fg:#d7dee6;--dim:#7c8b99;--accent:#4fc3f7;--ok:#66bb6a;--warn:#ffb300;
--err:#ef5350;--off:#78909c;
--mono:Menlo,Consolas,"PingFang SC","Microsoft YaHei",monospace;}
*{box-sizing:border-box}
body{margin:0;font:13px/1.65 var(--mono);background:var(--bg);color:var(--fg);
display:flex;min-height:100vh}
nav{width:228px;flex:none;border-right:1px solid var(--line);padding:14px 0;
position:sticky;top:0;height:100vh;overflow:auto;background:#12171e}
nav h1{font-size:14px;color:var(--accent);margin:0 14px 2px;letter-spacing:.5px}
nav .sub{font-size:11px;color:var(--dim);margin:0 14px 6px;line-height:1.5}
nav .sub code{color:#9ab}
nav a{display:block;padding:7px 14px 8px;color:var(--fg);text-decoration:none;
border-left:2px solid transparent}
nav a:hover{background:#1a2029}
nav a.on{border-left-color:var(--accent);background:#1a2029;color:var(--accent)}
nav a .d{display:block;font-size:11px;color:var(--dim);margin-top:1px}
nav a.off{opacity:.6}
nav .dot{font-size:10px;margin-right:5px}
main{flex:1;padding:18px 22px 60px;min-width:0}
header{border-bottom:1px solid var(--line);padding-bottom:10px;margin-bottom:14px}
header h2{margin:0;font-size:17px;color:var(--accent)}
header .meta{margin:5px 0 0;color:var(--dim);font-size:12px;
display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.sec{background:var(--panel);border:1px solid var(--line);border-radius:6px;
padding:12px 14px;margin-bottom:14px;overflow-x:auto}
.sec h3{margin:0 0 10px;font-size:13px;color:var(--ok);font-weight:600;
display:flex;align-items:center;gap:8px}
.sec h3 .n{color:var(--dim);font-weight:400;font-size:11px}
table{border-collapse:collapse;width:100%;font-size:12px}
th,td{border:1px solid var(--line);padding:4px 8px;text-align:left;
vertical-align:top;word-break:break-word}
th{background:#1a2029;color:#9ab;position:sticky;top:0}
tr:nth-child(even) td{background:var(--panel2)}
td.num{text-align:right;font-variant-numeric:tabular-nums}
.kv td:first-child{width:220px;color:var(--dim)}
.kv td:last-child{word-break:break-all}
.note{border-left:3px solid var(--dim);padding:7px 11px;margin:8px 0;
background:var(--panel2);font-size:12px;border-radius:0 4px 4px 0}
.note.warn{border-left-color:var(--warn);background:#1d1a12}
.note.ok{border-left-color:var(--ok);background:#121a14}
.note.error{border-left-color:var(--err);color:#ffb4b0;background:#1e1416}
.note code,pre code{background:#0b0f14;padding:1px 4px;border-radius:3px;
color:#ffd479}
.btn{display:inline-block;margin:4px 8px 0 0;padding:4px 11px;font-size:12px;
border:1px solid var(--line);border-radius:4px;background:#1a2029;color:var(--fg);
cursor:pointer;font-family:inherit}
.btn:hover{border-color:var(--accent);color:var(--accent)}
pre{margin:8px 0 0;padding:9px;background:#0b0f14;border:1px solid var(--line);
border-radius:4px;max-height:340px;overflow:auto;font-size:11.5px;
line-height:1.55;white-space:pre-wrap;word-break:break-word}
.badge{font-size:11px;padding:1px 7px;border-radius:9px;
border:1px solid var(--line);white-space:nowrap}
.badge.ok{color:var(--ok);border-color:var(--ok)}
.badge.warn{color:var(--warn);border-color:var(--warn)}
.badge.err{color:var(--err);border-color:var(--err)}
.badge.off{color:var(--off)}
.badge.self{color:var(--accent);border-color:var(--accent)}
.tabs{display:flex;gap:6px;margin:0 0 14px}
.tabs .tab{padding:4px 12px;border:1px solid var(--line);border-radius:4px;
cursor:pointer;font-size:12px;background:#151a22;color:var(--dim)}
.tabs .tab.on{border-color:var(--accent);color:var(--accent);background:#1a2029}
.view{display:none}.view.on{display:block}
.mono-sm{font-size:11.5px;color:var(--dim)}
a.lnk{color:var(--accent);text-decoration:none}
a.lnk:hover{text-decoration:underline}
"""

_JS = """
function handshake(){
  // 浏览器路径：把令牌**放在头里**换一个 HttpOnly 握手 Cookie，之后按钮靠 Cookie。
  // 为什么不做成查询串参数：URL 会进历史、Referer、任何一层访问日志——
  // 那等于把钥匙挂在门上。页面上也不藏默认令牌（后端 401 会说清要谁的钥匙）。
  var t = (document.getElementById('op-token')||{}).value || '';
  if(!t){ alert('先填 operator 令牌（会以 HttpOnly Cookie 下发，不进 URL）'); return; }
  fetch('/api/session',{method:'POST',headers:{'X-Operator-Token': t}})
    .then(r=>r.json()).then(j=>{
      document.getElementById('act-out').textContent =
        '握手 -> ' + JSON.stringify(j,null,2);
    }).catch(e=>{document.getElementById('act-out').textContent='握手失败 -> '+e;});
}
function act(name){
  // 只带 Cookie（握手后）或头里的令牌；**不再往 URL 里塞令牌**。
  var t = (document.getElementById('op-token')||{}).value || '';
  var h = {'Content-Type':'application/json'};
  if(t) h['X-Operator-Token'] = t;
  fetch('/api/act',{method:'POST',headers:h,
    body:JSON.stringify({action:name})})
  .then(r=>r.json()).then(j=>{
    document.getElementById('act-out').textContent =
      name + ' -> ' + JSON.stringify(j,null,2);
  }).catch(e=>{document.getElementById('act-out').textContent = name+' -> '+e;});
}
function show(key){
  document.querySelectorAll('nav a').forEach(a=>
    a.classList.toggle('on', a.dataset.k===key));
  document.querySelectorAll('section.page').forEach(s=>
    s.style.display = (s.dataset.k===key ? 'block':'none'));
}
function tab(key, which){
  document.querySelectorAll('section.page[data-k="'+key+'"] .view').forEach(
    function(v){ v.classList.toggle('on', v.dataset.v===which); });
  document.querySelectorAll('section.page[data-k="'+key+'"] .tab').forEach(
    function(t){ t.classList.toggle('on', t.dataset.v===which); });
}
function boot(){
  var key = (location.hash||'').replace(/^#\/?/,'') || FIRST;
  if(!document.querySelector('section.page[data-k="'+key+'"]')) key = FIRST;
  show(key);
}
window.addEventListener('hashchange', boot);
window.addEventListener('DOMContentLoaded', boot);
"""


def _esc(v):
    return html.escape(str(v if v is not None else ""))


def _md(text):
    """极简 Markdown：只认行内 code。避免引第三方依赖，也避免 XSS。"""
    import re
    return re.sub(r"`([^`]+)`", r"<code>\g<1></code>", _esc(text))


def _status_badge(status, label_override=None):
    cls, dot = _render.STATUS_BADGE.get(status, ("off", "○"))
    label = label_override or _render.STATUS_LABEL.get(status, status)
    return f'<span class="badge {cls}">{dot} {_esc(label)}</span>'


def _render_block(b):
    kind = b.get("kind")
    if kind == "section":
        inner = "".join(_render_block(x) for x in b.get("blocks", []))
        title = b.get("title")
        extra = b.get("count")
        n = f'<span class="n">{_esc(extra)}</span>' if extra not in (None, "") else ""
        return f'<div class="sec"><h3>{_esc(title)}{n}</h3>{inner}</div>'
    if kind == "table":
        heads = "".join(f"<th>{_esc(h)}</th>" for h in b.get("headers", []))
        body = ""
        ncol = max(1, len(b.get("headers", [])))
        for r in b.get("rows", []):
            tds = ""
            for i, c in enumerate(r):
                cls = ' class="num"' if _is_num(c) else ""
                tds += f"<td{cls}>{_esc(c)}</td>"
            if len(r) < ncol:               # 行短了就补空格，表格不塌
                tds += f'<td colspan="{ncol - len(r)}"></td>'
            body += "<tr>" + tds + "</tr>"
        body = body or f'<tr><td colspan="{ncol}">（空）</td></tr>'
        return f"<table><tr>{heads}</tr>{body}</table>"
    if kind == "note":
        return (f'<div class="note {_esc(b.get("level", "info"))}">'
                f'{_md(b.get("text", ""))}</div>')
    if kind == "kv":
        rows = "".join(f"<tr><td>{_esc(k)}</td><td>{_esc(v)}</td></tr>"
                       for k, v in b.get("pairs", []))
        return f'<table class="kv">{rows}</table>'
    if kind == "handoff":
        return ('<div class="note warn">缺口：%s<br>该去：%s%s</div>'
                % (_md(b.get("what")), _md(b.get("where")),
                   ("<br>原因：" + _md(b.get("why"))) if b.get("why") else ""))
    if kind == "toolbar":
        btns = ""
        for i in b.get("items", []):
            title = _esc(i.get("desc") or i.get("label", ""))
            btns += (f'<button class="btn" onclick="act(&#39;{_esc(i["action"])}&#39;)"'
                     f' title="{title}">{_esc(i.get("label") or i["action"])}</button>')
        return f"<div>{btns}</div>"
    if kind == "link":
        return (f'<div><a class="lnk" href="{_esc(b.get("href"))}" '
                f'target="_blank" rel="noopener">{_esc(b.get("label"))}</a> '
                f'<span class="mono-sm">{_esc(b.get("href"))}</span></div>')
    return f'<div class="note">{_esc(kind)}</div>'


def _is_num(v):
    s = str(v)
    return s.isdigit() or (s.startswith("-") and s[1:].isdigit())


def _wire_view(page):
    """agent 视角：契约文本 + 事实表 + 指令（都带可复制的模式）。"""
    facts = page.get("facts") or []
    frows = [[f["k"], f["v"], f["status"], f.get("note", "")] for f in facts]
    blocks = [
        '<div class="sec"><h3>契约（wire v1 · 可直接复制/正则提取）</h3>'
        f'<pre>{_esc(page.get("text", ""))}</pre></div>',
        '<div class="sec"><h3>事实表'
        f'<span class="n">{len(facts)} 条</span></h3>'
        + _render_block({"kind": "table", "headers": ["键", "值", "状态", "备注"],
                         "rows": frows})
        + '</div>',
    ]
    if page.get("cmds"):
        crows = [[c["verb"], c["section"] or "—", c["desc"]] for c in page["cmds"]]
        blocks.append('<div class="sec"><h3>本页可用动作</h3>'
                      + _render_block({"kind": "table",
                                       "headers": ["动词", "所在区块", "说明"],
                                       "rows": crows})
                      + '<pre>'
                      + _esc("\n".join(_order.build_command(c["verb"], {},
                                                             c["desc"]) for c in page["cmds"]))
                      + '</pre></div>')
    return "".join(blocks)


def render_html(st=None):
    st = st or state()
    nav = ""
    first = None
    for n in st["nav"]:
        first = first or n["page"]
        cls = "" if n["valid"] else " off"
        _, dot = _render.STATUS_BADGE.get(n["status"], ("off", "○"))
        src = _render.SOURCE_LABEL.get(n["source"], n["source"])
        nav += (f'<a href="#{_esc(n["page"])}" data-k="{_esc(n["page"])}" '
                f'class="{cls.strip()}" title="{_esc(src)} · {n["status"]}">'
                f'<span class="dot">{dot}</span>{_esc(n["title"])}'
                f'<span class="d">{_esc(n["status"])} · {_esc(src)}</span></a>')

    pages = ""
    for p in st["pages"]:
        body = "".join(_render_block(b) for b in p["blocks"])
        meta = " ".join([
            _status_badge(p["status"]),
            f'<span class="badge {"self" if p["source"] == "self" else "off"}">'
            f'{_esc(_render.SOURCE_LABEL.get(p["source"], p["source"]))}</span>',
            f'<span class="mono-sm">{len(p.get("facts") or [])} 条事实</span>',
            f'<span class="mono-sm">#/{_esc(p["page"])}</span>',
        ])
        k = _esc(p["page"])
        pages += (
            f'<section class="page" data-k="{k}" style="display:none">'
            f'<header><h2>{_esc(p["title"])}</h2>'
            f'<div class="meta">{meta}</div>'
            f'<div class="meta mono-sm">{_esc(p["desc"])}</div></header>'
            f'<div class="tabs">'
            f'<div class="tab on" data-v="human" onclick="tab(&#39;{k}&#39;,&#39;human&#39;)">面板</div>'
            f'<div class="tab" data-v="wire" onclick="tab(&#39;{k}&#39;,&#39;wire&#39;)">契约</div>'
            f'</div>'
            f'<div class="view on" data-v="human">{body}</div>'
            f'<div class="view" data-v="wire">{_wire_view(p)}</div>'
            f'</section>')

    src = st.get("source") or {}
    src_txt = src.get("local_agent") or "未连上 local-agent（依赖上游的页显示为 off）"
    acts = st.get("actions") or []
    act_btns = "".join(
        f'<button class="btn" onclick="act(&#39;{_esc(a["action"])}&#39;)" '
        f'title="{_esc(a["desc"])}">{_esc(a["action"])}</button>' for a in acts)
    cmds_txt = "\n".join(_order.build_command(a["action"], {},
                                               a.get("note") or a["desc"])
                          for a in acts)
    s = st.get("summary") or {}
    stat = s.get("by_status") or {}

    return f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>管理台 · 协作运行态</title><style>{_CSS}</style></head><body>
<nav>
  <h1>🛠 管理台</h1>
  <div class="sub">
    wire v{_esc(st.get("wire", "?").rsplit("/", 1)[-1][1:])} ·
    <code>?format=wire|text|flat</code><br>
    <span class="mono-sm">{_esc(src_txt)}</span>
  </div>
  {nav}
</nav>
<main>
  <div class="sec"><h3>控制动作<span class="n">白名单 {len(acts)} 个 · 要 operator 令牌</span></h3>
    <div class="mono-sm" style="margin-bottom:6px">
      令牌：<input id="op-token" type="password" placeholder="X-Operator-Token"
        style="width:220px;padding:3px 6px" autocomplete="off">
      <button class="btn" onclick="handshake()">握手（换 Cookie）</button>
      <span style="color:var(--dim)">（令牌只走请求头 / HttpOnly Cookie，<b>不进 URL</b>；
        终端可用 <code>Authorization: Gateway-HMAC</code> 签名路径）</span>
    </div>
    <div>{act_btns}</div>
    <div class="mono-sm" style="margin-top:8px">
      也能直接发一行指令（正则文法见 <code>docs/AGENT-CONTRACT.md</code>）：
    </div>
    <pre>curl -s -X POST localhost:8090/api/act \
  -H 'X-Operator-Token: $GATEWAY_OPERATOR_TOKEN' \
  -H 'Content-Type: application/json' \
  -d '{{"line": "dispatch.scan"}}'

{_esc(cmds_txt)}</pre>
    <pre id="act-out">（动作输出）</pre>
  </div>
  <div class="sec"><h3>状态汇总</h3>
    {_render_block({"kind": "table", "headers": ["状态", "页数"],
                    "rows": [[_render.STATUS_LABEL[k], stat.get(k, 0)]
                             for k in ("ok", "warn", "error", "off")]})}
  </div>
  {pages}
</main>
<script>var FIRST={json.dumps(first or "")};{_JS}</script>
</body></html>"""


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
#: 管理台的防重放窗口。**与网关同一份实现、同一个库** ——
#: 管理台自持一份独立的窗口会出现「网关拒了、管理台还认」这种分叉。
_NONCES = {}


def _signing_nonces():
    """懒加载一个 NonceStore。

    管理台是长驻进程，所以固定持有一个实例（`_NONCES` 缓存）；库路径与网关
    同源（`GATEWAY_DB`），进程重启不丢窗口内的 nonce。
    """
    ns = _NONCES.get("ns")
    if ns is None:
        from admin.gateway.store import Store as _GWStore
        try:
            st = _GWStore()
        except Exception:
            st = None
        ns = _gw_auth.NonceStore(store=st)
        ns.hydrate()
        _NONCES["ns"] = ns
    return ns


def _handler():
    from http.server import BaseHTTPRequestHandler

    class H(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            from urllib.parse import urlparse, parse_qs
            parsed = urlparse(self.path)
            path = parsed.path
            q = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            try:
                if path == "/api/state":
                    self._send(200, json.dumps(self._state_doc(q), ensure_ascii=False,
                                               default=str), "application/json")
                elif path in ("/", "/index.html"):
                    self._send(200, render_html(), "text/html")
                elif path == "/api/cmds":
                    self._send(200, json.dumps(
                        {"ok": True, "grammar": _order.GRAMMAR,
                         "registry": _order.registry(ACTIONS)},
                        ensure_ascii=False, indent=2), "application/json")
                elif path == "/api/state.txt":
                    self._send(200, _contract.to_wire_text(self._state_doc({})),
                               "text/plain")
                elif path == "/api/facts":
                    self._send(200, _contract.to_text(self._state_doc(q)),
                               "text/plain")
                else:
                    self._send(404, json.dumps({"ok": False, "error": "not found",
                                                "path": path}), "application/json")
            except Exception as e:  # noqa: BLE001
                # 500 也要有形状：调用方靠 `ok:false` 判失败，靠 `reason` 判「是代码坏了」
                self._send(500, json.dumps(
                    _contract.degraded(f"{type(e).__name__}: {e}",
                                       wire_reason="console-internal-error"),
                    ensure_ascii=False, default=str), "application/json")

        def _cookie_token(self):
            """从 Cookie 里取握手令牌。**只读 Cookie，不读 query** —— 见上方说明。"""
            from http.cookies import SimpleCookie
            jar = SimpleCookie()
            try:
                jar.load(self.headers.get("Cookie") or "")
            except Exception:
                return ""
            m = jar.get(SESSION_COOKIE)
            return m.value if m else ""

        def _act_deny_reason(self):
            """返回拒绝理由；`""` 表示放行。三种身份判据各自独立、都可断言。"""
            tok = (self.headers.get("X-Operator-Token") or "").strip()
            if tok and _gw_auth.token_ok(tok, _gw_auth.resolve_operator_token()):
                return ""
            if tok:
                return "operator 令牌不正确"
            ck = self._cookie_token()
            if ck and _gw_auth.token_ok(ck, _gw_auth.resolve_operator_token()):
                return ""
            # 签名路径：终端/CI 用（部署方开 GATEWAY_REQUIRE_SIGNING 时的正路）
            sig = (self.headers.get("Authorization") or "").strip()
            if sig:
                # 验签能力在**网关**（`gw_signing_store()`），不在管理台 ——
                # 签名密钥是网关级凭据，不该给观测面自己也发一份（多一个持有人
                # 就多一处泄漏面）。所以这里借网关那把 `NonceStore` 做防重放。
                st = _gw_auth.signing_status(
                    {"Authorization": sig}, None, "POST", "/api/act",
                    self._peek_body() or None)
                if st["ok"]:
                    ns = _signing_nonces()
                    if ns.seen(st["key_id"], st["detail"]["nonce"],
                               at=st["detail"]["ts"]):
                        return "请求签名已被使用过（重放）"
                    ns.remember(st["key_id"], st["detail"]["nonce"],
                                st["detail"]["ts"])
                    return ""
                return f"请求签名无效（{st['reason']}）"
            return "控制动作需要 operator 令牌：带 X-Operator-Token 头或先取握手令牌"

        def _peek_body(self):
            """在不消费流的前提下看一眼 body（签名要绑体，鉴权在读体之前）。"""
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return None
            if not getattr(self, "_peeked", None):
                self._peeked = self.rfile.read(n).decode("utf-8") or "{}"
            try:
                return json.loads(self._peeked)
            except Exception:
                return {"_raw": self._peeked}

        def _do_session(self):
            """浏览器握手：拿头里的 operator 令牌换一个 HttpOnly Cookie。

            为什么不直接让页面把令牌塞进查询串：URL 会进历史、Referer、
            访问日志 —— 等于把钥匙挂门上。Cookie 至少不会随链接泄漏出去，
            且可以 `HttpOnly`（页面脚本读不到）。
            """
            import secrets as _secrets
            tok = (self.headers.get("X-Operator-Token") or "").strip()
            if not _gw_auth.token_ok(tok, _gw_auth.resolve_operator_token()):
                self._send(401, json.dumps({
                    "ok": False, "code": 401,
                    "error": "握手失败：operator 令牌不正确",
                    "note": ("该令牌只作为 HttpOnly Cookie 下发，"
                             "不会出现在 URL 里"),
                }, ensure_ascii=False), "application/json")
                return
            # 网关自己的令牌即握手凭据（不做二次签发 —— 多一层 = 多一处漂移）。
            body = json.dumps({"ok": True, "cookie": SESSION_COOKIE,
                               "note": "握手令牌已下发；页面按钮会带上它"},
                              ensure_ascii=False)
            data = body.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Set-Cookie",
                             f"{SESSION_COOKIE}={tok}; Path=/; HttpOnly; "
                             "SameSite=Strict")
            self.end_headers()
            self.wfile.write(data)

        @staticmethod
        def _state_doc(q):
            """按 `?format=` / `?page=` 决定出哪一版。

            格式选项刻意只有四个，且都是**同一份数据的投影**：
              state(默认) 全量 | wire 最小面 | flat 无 blocks | text 一行一条
            """
            want = [x for x in (q.get("page") or "").split(",") if x]
            doc = state(None, pages=want) if want else state()
            fmt = (q.get("format") or "state").lower()
            if fmt == "wire":
                return {"wire": doc["wire"], "nav": doc["nav"], "pages": [
                    {k: v for k, v in p.items() if k not in ("blocks", "actions")}
                    for p in doc["pages"]], "summary": doc["summary"],
                    "ok": doc["ok"], "status": doc["status"]}
            if fmt == "flat":
                doc = dict(doc)
                doc["pages"] = [{k: v for k, v in p.items() if k != "blocks"}
                                for p in doc["pages"]]
                doc["note"] = "flat：不含 blocks（体量小，适合窄带宽/移动端）"
            return doc

        def do_POST(self):
            path_only = self.path.split("?", 1)[0]
            if path_only == "/api/session":
                self._do_session()
                return
            if path_only != "/api/act":
                self._send(404, json.dumps({"error": "not found"}), "application/json")
                return
            # 鉴权：写动作要 operator 令牌，或一条有效签名。
            #   头 `X-Operator-Token`（脚本 / CI / curl）
            #   Cookie `admin_session`（浏览器：先 POST /api/session，令牌不进 URL）
            #   `Authorization: Gateway-HMAC ...`（终端签名路径，密钥不上链路）
            # **查询串里的令牌已移除**：URL 会进历史/Referer/日志 —— 钥匙不该挂门上。
            _why = self._act_deny_reason()
            if _why:
                self._send(401, json.dumps({
                    "ok": False, "code": 401,
                    "error": _why,
                    "hint": ("浏览器：先 POST /api/session 取握手令牌；"
                             "脚本：带 X-Operator-Token 头；"
                             "终端：带 Authorization 签名头。"),
                }, ensure_ascii=False), "application/json")
                return
            # body 可能已被 `_peek_body()` 读过（签名鉴权要先看体）——
            # 读两次流是拿不到第二次的，所以这里取缓存。
            payload = self._peek_body() if int(
                self.headers.get("Content-Length") or 0) else {}
            if not isinstance(payload, dict):
                payload = {}
            out = act(payload.get("action", ""), payload,
                      line=payload.get("line"))
            # 状态码以 `act()` 给的 `code` 为准，**与 JSON 里的 code 一致**——
            # 「HTTP 200 但 body 里说 403」会让只看状态码的客户端把失败读成成功。
            code = 200 if out.get("ok") else int(out.get("code") or 400)
            self._send(code, json.dumps(out, ensure_ascii=False, default=str),
                       "application/json")

        def log_message(self, *a):
            pass

    return H


def serve(port=8090):
    from http.server import HTTPServer
    srv = HTTPServer(("0.0.0.0", port), _handler())
    print(f"管理台运行于 http://localhost:{port}  （Ctrl-C 停止）")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        srv.server_close()


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="管理台（一个页面 + 若干子页面）")
    ap.add_argument("--serve", action="store_true", help="起 HTTP 服务")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--render", action="store_true", help="渲染 HTML")
    ap.add_argument("--out", default="", help="--render 的输出文件（默认 stdout）")
    ap.add_argument("--json", action="store_true", help="打印全量状态 JSON")
    ap.add_argument("--wire", action="store_true", help="打印 wire 契约文本（agent 读）")
    ap.add_argument("--facts", action="store_true", help="打印 `page.fact = value`（一行一条）")
    ap.add_argument("--pages", default="", help="只出这些页（逗号分隔），配合 --json/--wire")
    ap.add_argument("--cmds", action="store_true", help="打印动作注册表（含正则）")
    ap.add_argument("--registry", action="store_true", help="列出子页面注册表")
    ap.add_argument("--local-agent", default=None, help="上游 local-agent 路径")
    ap.add_argument("--act", default=None, help="执行一个控制动作（动词）")
    ap.add_argument("--line", default=None, help="执行一行指令（`dispatch.scan --drain`）")
    args = ap.parse_args(argv)

    if args.local_agent:
        os.environ["GAPD_LOCAL_AGENT"] = args.local_agent
    src = _source.Source(args.local_agent)
    pages = [x for x in (args.pages or "").split(",") if x]

    def _emit(obj):
        print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))

    if args.registry:
        _emit(_subpages.registry(src.root))
    elif args.cmds:
        _emit({"ok": True, "grammar": _order.GRAMMAR,
               "registry": _order.registry(ACTIONS)})
    elif args.json:
        _emit(state(src, pages=pages or None))
    elif args.wire:
        print(_contract.to_wire_text(state(src, pages=pages or None)))
    elif args.facts:
        print(_contract.to_text(state(src, pages=pages or None)))
    elif args.act or args.line:
        _emit(act(args.act, {}, src, line=args.line))
    elif args.render:
        html_out = render_html(state(src, pages=pages or None))
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(html_out)
            print(f"已写出 {args.out}（{len(html_out)} 字节）")
        else:
            print(html_out)
    elif args.serve:
        serve(args.port)
    else:
        # 默认：看一眼连接态 + 状态汇总（**不打印整份 JSON**——默认输出要能读完）
        st = state(src)
        _emit({"source": st["source"], "summary": st["summary"],
               "status": {n["page"]: n["status"] for n in st["nav"]},
               "subpages": [{"key": n["page"], "title": n["title"]}
                            for n in st["nav"]],
               "next": ["--wire 看 agent 契约", "--facts 看一行一条",
                        "--serve 起页面", "--act/--line 执行动作"]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
