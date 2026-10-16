# -*- coding: utf-8 -*-
"""管理台 · 外壳与路由。

一个页面（管理台），侧边栏挂子页面；子页面在 `admin/subpages/` 下**注册即出现**，
不用改这里一行（新增页 = 新增一个文件导出 `PAGE`）。

三条路由：

    GET  /                 管理台（hash 路由到子页面）
    GET  /api/state[?p=k]  当前各子页面数据（JSON，供脚本/其它平台消费）
    POST /api/act          控制动作（真落到上游模块，不是假按钮）

动作白名单写死在本文件，`subpages` 只声明「想做什么」，能不能做由这里判——
权限与副作用点集中，不散在页面里。
"""
import html
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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
    ctx["capabilities_matrix"] = _capability_matrix(src)
    return ctx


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


def state(src=None):
    """管理台全量状态（子页面注册表 + 各页数据 + 能力矩阵）。"""
    src = src or _source.Source()
    ctx = collect(src)
    if ctx.get("capabilities_matrix"):
        ctx["capabilities"] = ctx.get("capabilities")
    pages = []
    for desc in _subpages.registry(src.root):
        page = _subpages.get(desc["key"], src.root)
        try:
            blocks = page.builder(ctx)
        except Exception as e:  # noqa: BLE001  页面崩了不能带崩整个台子
            blocks = [{"kind": "note", "level": "error",
                       "text": f"页面渲染异常：{type(e).__name__}: {e}"}]
        pages.append({"key": desc["key"], "title": desc["title"],
                      "desc": desc["desc"], "available": desc["available"],
                      "blocks": blocks})
    return {
        "console": "admin-console",
        "version": "0.1.0",
        "source": {
            "local_agent": src.root,
            "present": src.present,
            "upstream_repo": _source.upstream_repo(src),
        },
        "capabilities": ctx.get("capabilities_matrix", []),
        "nav": _subpages.nav_items(src.root),
        "pages": pages,
        "actions": [{"action": k, "desc": v} for k, v in ACTIONS.items()],
    }


# ---------------------------------------------------------------------------
# 控制动作（唯一副作用入口）
# ---------------------------------------------------------------------------
def act(action, payload=None, src=None):
    src = src or _source.Source()
    payload = payload or {}
    if action not in ACTIONS:
        return {"ok": False, "error": f"动作不在白名单：{action}",
                "allowed": list(ACTIONS)}
    if action == "refresh":
        return {"ok": True, "note": "重采运行态（本台无缓存）"}
    if action == "open.webui":
        port = payload.get("port", 8080)
        return {"ok": True, "note": "上游实时面板由 dispatcher.webui 提供",
                "url": f"http://localhost:{port}/",
                "hint": "python -m local-agent.dispatcher.cli web --port 8080"}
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
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    return {"ok": False, "error": "未实现"}


# ---------------------------------------------------------------------------
# HTML 外壳（单文件，无前端依赖；靠 hash 路由在子页面间切）
# ---------------------------------------------------------------------------
_CSS = """
:root{--bg:#0f1419;--panel:#151a22;--line:#2a2f3a;--fg:#d0d8e0;--dim:#78909c;
--accent:#4fc3f7;--ok:#66bb6a;--warn:#ffb300;--err:#ef5350;}
*{box-sizing:border-box}
body{margin:0;font:13px/1.6 Menlo,Consolas,"PingFang SC",monospace;
background:var(--bg);color:var(--fg);display:flex;min-height:100vh}
nav{width:210px;flex:none;border-right:1px solid var(--line);padding:14px 0;
position:sticky;top:0;height:100vh;overflow:auto}
nav h1{font-size:14px;color:var(--accent);margin:0 14px 4px}
nav .sub{font-size:11px;color:var(--dim);margin:0 14px 12px}
nav a{display:block;padding:7px 14px;color:var(--fg);text-decoration:none;
border-left:2px solid transparent;font-size:13px}
nav a:hover{background:#1a2029}
nav a.on{border-left-color:var(--accent);background:#1a2029;color:var(--accent)}
nav a .d{display:block;font-size:11px;color:var(--dim)}
nav a.off{opacity:.55}
main{flex:1;padding:18px 22px;min-width:0}
header{border-bottom:1px solid var(--line);padding-bottom:10px;margin-bottom:16px}
header h2{margin:0;font-size:17px;color:var(--accent)}
header p{margin:4px 0 0;color:var(--dim);font-size:12px}
.sec{background:var(--panel);border:1px solid var(--line);border-radius:6px;
padding:12px 14px;margin-bottom:14px;overflow:auto}
.sec h3{margin:0 0 10px;font-size:13px;color:var(--ok);font-weight:600}
table{border-collapse:collapse;width:100%;font-size:12px}
th,td{border:1px solid var(--line);padding:4px 8px;text-align:left;
vertical-align:top;word-break:break-word}
th{background:#1a2029;color:#9ab}
tr:nth-child(even) td{background:#131820}
.kv td:first-child{width:190px;color:var(--dim)}
.note{border-left:3px solid var(--dim);padding:6px 10px;margin:8px 0;
background:#131820;font-size:12px}
.note.warn{border-left-color:var(--warn)}
.note.ok{border-left-color:var(--ok)}
.note.error{border-left-color:var(--err);color:var(--err)}
.btn{display:inline-block;margin:4px 8px 0 0;padding:4px 10px;font-size:12px;
border:1px solid var(--line);border-radius:4px;background:#1a2029;color:var(--fg);
cursor:pointer;font-family:inherit}
.btn:hover{border-color:var(--accent);color:var(--accent)}
pre{margin:8px 0 0;padding:8px;background:#0b0f14;border:1px solid var(--line);
border-radius:4px;max-height:280px;overflow:auto;font-size:11px}
.badge{font-size:11px;padding:1px 6px;border-radius:8px;border:1px solid var(--line)}
.badge.ok{color:var(--ok);border-color:var(--ok)}
.badge.off{color:var(--dim)}
"""

_JS = """
function act(name){
  fetch('/api/act',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({action:name})})
  .then(r=>r.json()).then(j=>{
    document.getElementById('act-out').textContent =
      name + ' → ' + JSON.stringify(j,null,2);
  }).catch(e=>{document.getElementById('act-out').textContent = name+' → '+e;});
}
function show(key){
  document.querySelectorAll('nav a').forEach(a=>
    a.classList.toggle('on', a.dataset.k===key));
  document.querySelectorAll('section.page').forEach(s=>
    s.style.display = (s.dataset.k===key ? 'block':'none'));
}
function boot(){
  var key = (location.hash||'').replace(/^#\\/?/,'') || FIRST;
  if(!document.querySelector('section.page[data-k="'+key+'"]')) key = FIRST;
  show(key);
}
window.addEventListener('hashchange', boot);
window.addEventListener('DOMContentLoaded', boot);
"""


def _esc(v):
    return html.escape(str(v if v is not None else ""))


def _render_block(b):
    kind = b.get("kind")
    if kind == "section":
        inner = "".join(_render_block(x) for x in b.get("blocks", []))
        return f'<div class="sec"><h3>{_esc(b.get("title"))}</h3>{inner}</div>'
    if kind == "table":
        heads = "".join(f"<th>{_esc(h)}</th>" for h in b.get("headers", []))
        body = ""
        for r in b.get("rows", []):
            body += "<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in r) + "</tr>"
        body = body or f'<tr><td colspan="{len(b.get("headers", []))}">（空）</td></tr>'
        return f"<table><tr>{heads}</tr>{body}</table>"
    if kind == "note":
        return f'<div class="note {_esc(b.get("level","info"))}">{_md(b.get("text",""))}</div>'
    if kind == "kv":
        rows = "".join(f"<tr><td>{_esc(k)}</td><td>{_esc(v)}</td></tr>"
                       for k, v in b.get("pairs", []))
        return f'<table class="kv">{rows}</table>'
    if kind == "handoff":
        return ('<div class="note warn">缺口：%s<br>该去：%s%s</div>'
                % (_esc(b.get("what")), _esc(b.get("where")),
                   ("<br>原因：" + _esc(b.get("why"))) if b.get("why") else ""))
    if kind == "toolbar":
        btns = "".join(
            f'<button class="btn" onclick="act(\'{_esc(i["action"])}\')">{_esc(i["label"])}</button>'
            for i in b.get("items", []))
        return f"<div>{btns}</div>"
    return f'<div class="note">{_esc(kind)}</div>'


def _md(text):
    """极简 Markdown：只认行内 code，避免引第三方依赖。"""
    import re
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", _esc(text))


def render_html(st=None):
    st = st or state()
    nav = ""
    first = None
    for n in st["nav"]:
        first = first or n["key"]
        cls = "" if n["available"] else " off"
        nav += (f'<a href="#{_esc(n["key"])}" data-k="{_esc(n["key"])}" class="{cls.strip()}">'
                f'{_esc(n["title"])}<span class="d">{_esc(n["desc"])}</span></a>')
    pages = ""
    for p in st["pages"]:
        badge = ('<span class="badge ok">有源</span>' if p["available"]
                 else '<span class="badge off">无源</span>')
        body = "".join(_render_block(b) for b in p["blocks"])
        pages += (f'<section class="page" data-k="{_esc(p["key"])}" style="display:none">'
                  f'<header><h2>{_esc(p["title"])} {badge}</h2>'
                  f'<p>{_esc(p["desc"])}</p></header>{body}</section>')
    src = st["source"]
    src_txt = src["local_agent"] or "未连上 local-agent（各页显示为无源）"
    return f"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>管理台 · 协作运行态</title><style>{_CSS}</style></head><body>
<nav>
  <h1>🛠 管理台</h1>
  <div class="sub">admin-console v{_esc(st['version'])}<br>{_esc(src_txt)}</div>
  {nav}
</nav>
<main>
  <div class="sec"><h3>控制动作</h3>
    <div>{''.join(f'<button class="btn" onclick="act(&#39;{_esc(a["action"])}&#39;)" title="{_esc(a["desc"])}">{_esc(a["action"])}</button>' for a in st["actions"])}</div>
    <pre id="act-out">（动作输出）</pre>
  </div>
  {pages}
</main>
<script>var FIRST={json.dumps(first or "")};{_JS}</script>
</body></html>"""


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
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
            path = self.path.split("?", 1)[0]
            try:
                if path == "/api/state":
                    self._send(200, json.dumps(state(), ensure_ascii=False,
                                               default=str), "application/json")
                elif path in ("/", "/index.html"):
                    self._send(200, render_html(), "text/html")
                else:
                    self._send(404, json.dumps({"error": "not found"}), "application/json")
            except Exception as e:  # noqa: BLE001
                self._send(500, json.dumps({"error": f"{type(e).__name__}: {e}"},
                                           ensure_ascii=False), "application/json")

        def do_POST(self):
            if self.path.split("?", 1)[0] != "/api/act":
                self._send(404, json.dumps({"error": "not found"}), "application/json")
                return
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n).decode("utf-8") if n else "{}"
            try:
                payload = json.loads(raw or "{}")
            except Exception:
                payload = {}
            out = act(payload.get("action", ""), payload)
            self._send(200 if out.get("ok") else 400,
                       json.dumps(out, ensure_ascii=False, default=str),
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
    ap.add_argument("--registry", action="store_true", help="列出子页面注册表")
    ap.add_argument("--local-agent", default=None, help="上游 local-agent 路径")
    ap.add_argument("--act", default=None, help="执行一个控制动作")
    args = ap.parse_args(argv)

    if args.local_agent:
        os.environ["GAPD_LOCAL_AGENT"] = args.local_agent
    src = _source.Source(args.local_agent)

    if args.registry:
        print(json.dumps(_subpages.registry(src.root), ensure_ascii=False, indent=2))
    elif args.json:
        print(json.dumps(state(src), ensure_ascii=False, indent=2, default=str))
    elif args.act:
        print(json.dumps(act(args.act, {}, src), ensure_ascii=False, indent=2, default=str))
    elif args.render:
        html_out = render_html(state(src))
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(html_out)
            print(f"已写出 {args.out}（{len(html_out)} 字节）")
        else:
            print(html_out)
    elif args.serve:
        serve(args.port)
    else:
        # 默认：看一眼注册表 + 连接态
        print(json.dumps({"source": src.root, "present": src.present,
                          "subpages": _subpages.registry(src.root)},
                         ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
