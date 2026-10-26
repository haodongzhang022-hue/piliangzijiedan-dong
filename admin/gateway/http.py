# -*- coding: utf-8 -*-
"""Agent 网关 · HTTP 适配层（stdlib http.server）。

把 `router.Router` 挂到一个真实端口。刻意不上 WSGI/ASGI——
本仓要的是「克隆下来 `python3 -m admin.gateway --serve` 就能跑」，
不装任何东西。将来要接 uvicorn/gunicorn，只需把 `route_request()` 包成
ASGI 的 `app(scope, receive, send)` 即可，业务与路由层不用动。
"""
import json
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer


def route_request(router, method, path, query=None, body=None, headers=None):
    """纯函数：一次 HTTP 请求 → 一个 Response。便于测试不起端口。"""
    return router.dispatch(method, path, query=query or {}, body=body,
                           headers=headers or {})


def handler_class(router, gateway):
    class H(BaseHTTPRequestHandler):
        server_version = "agent-gateway/0.1"

        def _send(self, resp):
            data = resp.to_json().encode("utf-8")
            self.send_response(resp.status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            for k, v in resp.headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(data)

        def _read_body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return None
            raw = self.rfile.read(n).decode("utf-8")
            try:
                return json.loads(raw or "{}")
            except Exception:
                return {"_raw": raw, "_parse_error": True}

        def _handle(self, method):
            parsed = urllib.parse.urlparse(self.path)
            query = {k: v[0] for k, v in
                     urllib.parse.parse_qs(parsed.query).items()}
            headers = {k: v for k, v in self.headers.items()}
            body = self._read_body() if method in ("POST", "PATCH", "PUT") else None
            resp = route_request(router, method, parsed.path, query, body, headers)
            self._send(resp)

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

        def do_PATCH(self):
            self._handle("PATCH")

        def do_DELETE(self):
            self._handle("DELETE")

        def log_message(self, *a):
            pass

    return H


def serve(router, gateway, port=8091, host="0.0.0.0"):
    srv = HTTPServer((host, port), handler_class(router, gateway))
    print(f"Agent 网关运行于 http://localhost:{port}")
    print(f"接口自描述：curl http://localhost:{port}/api/v1/meta")
    print(f"对接手册：docs/AGENT-ONBOARDING.md")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        srv.server_close()
