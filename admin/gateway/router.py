# -*- coding: utf-8 -*-
"""Agent 网关 · 路由层（FastAPI 风格，纯标准库）。

## 为什么自己写路由，而不用 FastAPI

Issue #32 说「可能相当于 fastapi 的一套接口」。**接口形态**要像 FastAPI
（声明式路由 + 中间件 + 结构化 JSON），但**不引第三方依赖**：
本仓的 .cnb.yml 跑在 `python:3.11` 裸镜像上，且本仓一贯纪律是「能标准库解决
就不加依赖」（上游 11 处入口、复现脚本全是标准库）。装 fastapi 会让
「克隆下来就能跑」变成「先 pip 安装」。

于是这里给出 **声明式路由表 + 中间件链**，形态与 FastAPI 对齐：

    router = Router()
    router.middleware(auth_middleware)          # 中间件（洋葱模型）
    router.add("GET", "/api/v1/agents", h_list) # 声明式路由
    resp = router.dispatch("GET", "/api/v1/agents", query={}, body=None, ctx={})

差别只在实现手段（`re` 路由而非 Starlette），接口语义（方法/路径/中间件/
状态码/JSON）与 FastAPI 一致——对接方按 HTTP 语义写就行，不感知底层。
"""
import json
import re


#: 500 的措辞上限。**内部细节不上链路** —— 但「什么都没说」同样不可接受：
#: 排障的人手里只有一个 500，他会去翻网关日志；那就得给他一个能翻到的把手，
#: 所以回一个 `error_id`，原文只落审计（append-only，别人删不掉也不该看得到）。
INTERNAL_DETAIL_MAX = 300


def _internal_error(req, exc):
    """未预期异常 → 500。**说「有个 id」，不说「是什么栈」。**

    原先这里回的是 `f"{type(e).__name__}: {e}"` —— 一句 `RuntimeError: ...`
    就把异常消息原样递给了调用方。异常消息里有什么是不确定的：
    sqlite 的报错会带**库文件路径**，参数校验的报错会带**入参原文**，
    第三方库的报错会带**它读到的环境变量**。有一条真实路径：把注册请求里
    `secret` 传错类型，异常消息里就有那个明文 —— 于是「500 页面」成了一条泄漏面。

    现在：响应只给 `error_id`（12 位）+ 一句人话；原文进审计
    （`gateway.internal_error`）。审计是 operator 才能读的，而且它是 append-only 的
    —— 泄漏面从「所有能发请求的人」收窄到「能读审计的人」。
    """
    import uuid as _uuid
    eid = _uuid.uuid4().hex[:12]
    name = type(exc).__name__
    detail = f"{name}: {exc}"
    if len(detail) > INTERNAL_DETAIL_MAX:
        detail = detail[:INTERNAL_DETAIL_MAX] + "…"
    ctx = req.get("ctx") or {}
    store = ctx.get("store")
    if store is not None:
        try:
            store.audit((ctx.get("principal") and
                         getattr(ctx["principal"], "actor", "anonymous"))
                        or "anonymous", "gateway.internal_error",
                        req.get("path", ""),
                        {"error_id": eid, "detail": detail,
                         "method": req.get("method", "")})
        except Exception:  # noqa: BLE001
            pass   # 记不上账也要把 500 发出去：这是两条独立的失败
    return Response(500, {
        "ok": False,
        "error": "网关内部错误（详情已记入审计，凭 error_id 查）",
        "error_id": eid,
        "error_type": name,
        "hint": f"`python3 -m admin.gateway --audit --audit-limit 50` 里找 {eid}",
    })


class Response:
    def __init__(self, status=200, body=None, headers=None):
        self.status = status
        self.body = body if body is not None else {}
        self.headers = headers or {}

    def to_json(self):
        return json.dumps(self.body, ensure_ascii=False, default=str)

    @staticmethod
    def ok(body, status=200):
        return Response(status, body)


class Route:
    def __init__(self, method, path, handler, *, auth=True, desc="",
                 level=None, middleware=()):
        self.method = method.upper()
        self.path = path
        self.handler = handler
        # `auth=True/False` 保留成对外的布尔表述（自描述要用它，人类读得懂）；
        # 内部按 `level` 判——因为「要不要凭据」不够，还得问「要多高的身份」。
        self.auth = auth
        self.level = level if level is not None else (
            "agent" if auth is True else "anonymous")
        self.desc = desc
        self.middleware = list(middleware)
        # 路径参数：/api/v1/agents/{agent_id} → (?P<agent_id>[^/]+)
        pat = re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", path)
        self.regex = re.compile("^" + pat + "/?$")


class Router:
    def __init__(self):
        self._routes = []
        self._mw = []          # 全局中间件（按注册顺序，洋葱模型）

    # ---- 注册 ----
    def middleware(self, fn):
        """全局中间件：fn(request, next) -> Response。

        request = {"method","path","query","body","ctx","headers"}
        """
        self._mw.append(fn)
        return fn

    def add(self, method, path, handler, **kw):
        r = Route(method, path, handler, **kw)
        self._routes.append(r)
        return r

    def get(self, path, handler=None, **kw):
        return self._deco_or_add("GET", path, handler, kw)

    def post(self, path, handler=None, **kw):
        return self._deco_or_add("POST", path, handler, kw)

    def patch(self, path, handler=None, **kw):
        return self._deco_or_add("PATCH", path, handler, kw)

    def delete(self, path, handler=None, **kw):
        return self._deco_or_add("DELETE", path, handler, kw)

    def _deco_or_add(self, method, path, handler, kw):
        # 支持 @router.get("/x") 装饰器与 router.get("/x", fn) 两种写法
        if handler is None:
            def deco(fn):
                self.add(method, path, fn, **kw)
                return fn
            return deco
        return self.add(method, path, handler, **kw)

    # ---- 派发 ----
    def dispatch(self, method, path, query=None, body=None, headers=None, ctx=None):
        req = {"method": method.upper(), "path": path.split("?")[0],
               "query": query or {}, "body": body, "headers": headers or {},
               "ctx": ctx if ctx is not None else {}}
        route, params = self._find(req["method"], req["path"])
        if route is None:
            # 405 还是 404？路径存在但方法不对 → 405（更准确）
            if self._find_any(req["path"]):
                return Response(405, {"ok": False, "error": "方法不允许",
                                      "path": req["path"], "method": req["method"]})
            return Response(404, {"ok": False, "error": "无此路由",
                                  "path": req["path"]})
        req["params"] = params
        req["route"] = route

        chain = list(self._mw) + list(route.middleware)

        def call(i):
            if i >= len(chain):
                try:
                    out = route.handler(req)
                except Exception as e:  # noqa: BLE001
                    from .handlers import GatewayError
                    if isinstance(e, GatewayError):
                        return Response(e.code, e.to_dict())
                    return _internal_error(req, e)
                if isinstance(out, Response):
                    return out
                return Response(200, out if out is not None else {})
            return chain[i](req, lambda: call(i + 1))

        return call(0)

    def _find(self, method, path):
        for r in self._routes:
            if r.method != method:
                continue
            m = r.regex.match(path)
            if m:
                return r, m.groupdict()
        return None, None

    def _find_any(self, path):
        for r in self._routes:
            if r.regex.match(path):
                return r
        return None

    # ---- 自描述（对接方看这个就知道有哪些接口）----
    def describe(self):
        """自描述。同时给 `auth`（布尔，人读）与 `level`（机器判）。

        两个都给是刻意的：`auth` 说「要不要钥匙」，`level` 说「要谁的钥匙」。
        只给 `auth` 时对接方会以为「注册接口不需要凭据」——那是旧口径，
        现在注册要 operator 钥匙，这条在手册里是最容易踩的一个变化。
        """
        return [{"method": r.method, "path": r.path, "auth": r.auth,
                 "level": r.level, "desc": r.desc} for r in self._routes]
