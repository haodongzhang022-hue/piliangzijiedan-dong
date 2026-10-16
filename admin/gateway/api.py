# -*- coding: utf-8 -*-
"""Agent 网关 · API 装配（路由表 + 中间件 + 版本前缀）。

把 `handlers.Gateway` 的业务挂成 HTTP 接口。所有接口走 `/api/v1/` 前缀——
版本前缀是给「500 个 agent 各自在不同时间对接」准备的地基：将来变更协议
可以并行开 `/api/v2/`，不用把所有客户端拉齐。

## 中间件链（顺序即执行序）

    1. request_id    给每个请求打 id（日志/审计可追）
    2. auth          写操作校验 agent 凭据（X-Agent-Id / X-Agent-Secret）
    3. error_shape   统一错误 JSON 形状（不让异常裸奔成 HTML）

## 接口清单见 `router.describe()` 与 `docs/AGENT-ONBOARDING.md`
"""
import json
import os
import time
import uuid

from . import rules as _rules
from .handlers import Gateway, GatewayError
from .router import Response, Router

API_PREFIX = "/api/v1"


def build_router(gateway=None):
    gw = gateway or Gateway()
    r = Router()

    # ---------------- 中间件 ----------------
    @r.middleware
    def request_id(req, nxt):
        rid = req["headers"].get("X-Request-Id") or uuid.uuid4().hex[:12]
        req["ctx"]["request_id"] = rid
        resp = nxt()
        resp.headers["X-Request-Id"] = rid
        return resp

    @r.middleware
    def auth(req, nxt):
        """写操作凭据校验。

        外部调用（写路径）必须带 `X-Agent-Id` + `X-Agent-Secret`；
        只读接口与 `register` / `register.batch` / `trigger` 例外——
        注册时还没有凭据，触发是「上游事件源」的行为（由部署方限制网络）。
        这条「例外表」写在路由的 `auth=False` 上，集中可见。
        """
        route = req.get("route")
        if route is not None and not route.auth:
            return nxt()
        aid = req["headers"].get("X-Agent-Id")
        sec = req["headers"].get("X-Agent-Secret")
        if not aid or not sec:
            return Response(401, {"ok": False,
                                  "error": "缺少凭据：X-Agent-Id / X-Agent-Secret",
                                  "hint": "注册接口返回的 credential 里带这两个值"})
        req["ctx"]["agent_id"] = aid
        req["ctx"]["secret"] = sec
        return nxt()

    @r.middleware
    def error_shape(req, nxt):
        resp = nxt()
        if not isinstance(resp.body, (dict, list)):
            resp.body = {"ok": True, "data": resp.body}
        return resp

    # ---------------- 只读：自描述 ----------------
    def h_meta(req):
        return {"ok": True, "gateway": "agent-gateway", "version": "0.1.0",
                "api_prefix": API_PREFIX,
                "endpoints": r.describe(),
                "rule_templates": [x.get("id") for x in _rules.load_rules()],
                "handbook": "docs/AGENT-ONBOARDING.md"}

    def h_health(req):
        return {"ok": True, "time": time.time(),
                "overview": gw.store.overview()}

    def h_rules(req):
        return {"ok": True, "rules": _rules.load_rules()}

    def h_rules_dry(req):
        """预演：给一批注册请求，看会不会被放行（不写库）。"""
        body = req["body"] or {}
        reqs = body.get("agents") or []
        if not reqs:
            raise GatewayError("缺 agents 数组", code=422)
        plan = _rules.batch_plan(reqs, gw.ruleset,
                                 existing=gw.store.list_agents(limit=100000))
        return {"ok": True, "plan": plan, "summary": plan["summary"]}

    # ---------------- 注册 ----------------
    def h_register(req):
        body = req["body"] or {}
        return gw.register(body, actor=body.get("actor") or "external")

    def h_register_batch(req):
        body = req["body"] or {}
        reqs = body.get("agents") or []
        if not reqs:
            raise GatewayError("缺 agents 数组", code=422)
        return gw.register_batch(reqs, actor=body.get("actor") or "external",
                                 dry_run=bool(body.get("dry_run")),
                                 batch=body.get("batch"))

    # ---------------- 生命周期 ----------------
    def h_list_agents(req):
        q = req["query"]
        return gw.list_agents(state=q.get("state"), tenant=q.get("tenant"),
                              batch=q.get("batch"), project=q.get("project"),
                              limit=int(q.get("limit") or 1000))

    def h_get_agent(req):
        return gw.get_agent(req["params"]["agent_id"])

    def h_activate(req):
        return gw.activate(req["params"]["agent_id"], actor="external",
                           secret=req["ctx"].get("secret"))

    def h_suspend(req):
        body = req["body"] or {}
        return gw.suspend(req["params"]["agent_id"], reason=body.get("reason", ""),
                          actor="external", secret=req["ctx"].get("secret"))

    def h_retire(req):
        body = req["body"] or {}
        return gw.retire(req["params"]["agent_id"], reason=body.get("reason", ""),
                         actor="external", secret=req["ctx"].get("secret"))

    # ---------------- 订阅 ----------------
    def h_subscribe(req):
        body = req["body"] or {}
        return gw.subscribe(req["params"]["agent_id"],
                            body.get("event_type") or "*",
                            body.get("match") or {},
                            secret=req["ctx"].get("secret"))

    def h_unsubscribe(req):
        q = req["query"]
        return gw.unsubscribe(req["params"]["agent_id"], q.get("event_type"),
                              secret=req["ctx"].get("secret"))

    def h_subscriptions(req):
        return gw.list_subscriptions(req["query"].get("agent_id"))

    # ---------------- 触发 + 消息 ----------------
    def h_trigger(req):
        body = req["body"] or {}
        et = body.get("event_type")
        if not et:
            raise GatewayError("缺 event_type", code=422)
        return gw.trigger(et, body.get("payload") or {},
                          actor=body.get("actor") or "external")

    def h_pull(req):
        q = req["query"]
        return gw.pull(req["params"]["agent_id"],
                       limit=int(q.get("limit") or 50),
                       secret=req["ctx"].get("secret"))

    def h_ack(req):
        body = req["body"] or {}
        return gw.ack(req["params"]["agent_id"], req["params"]["msg_id"],
                      ok=body.get("ok", True), note=body.get("note", ""),
                      secret=req["ctx"].get("secret"))

    def h_messages(req):
        q = req["query"]
        return gw.messages(q.get("agent_id"), q.get("status"),
                           int(q.get("limit") or 100))

    def h_audit(req):
        q = req["query"]
        return gw.audit_tail(int(q.get("limit") or 50), q.get("action"))

    # ---------------- 挂路由 ----------------
    # 只读 / 自描述：不要求凭据（auth=False）
    r.get(f"{API_PREFIX}/meta", h_meta, auth=False, desc="接口自描述（对接方先看这个）")
    r.get(f"{API_PREFIX}/health", h_health, auth=False, desc="健康与总览")
    r.get(f"{API_PREFIX}/rules", h_rules, auth=False, desc="准入规则模板（可读）")
    r.post(f"{API_PREFIX}/rules/dry-run", h_rules_dry, auth=False,
           desc="批量注册预演（不写库）")
    r.get(f"{API_PREFIX}/agents", h_list_agents, auth=False, desc="agent 列表")
    r.get(f"{API_PREFIX}/agents/{{agent_id}}", h_get_agent, auth=False,
          desc="单个 agent 详情（含订阅）")
    r.get(f"{API_PREFIX}/subscriptions", h_subscriptions, auth=False,
          desc="订阅列表")
    r.get(f"{API_PREFIX}/messages", h_messages, auth=False, desc="消息列表")
    r.get(f"{API_PREFIX}/audit", h_audit, auth=False, desc="审计流水（append-only）")

    # 注册 / 触发：注册时尚无凭据，触发是事件源行为 → auth=False
    r.post(f"{API_PREFIX}/agents", h_register, auth=False,
           desc="注册一个 agent（按规则准入，返回凭据）")
    r.post(f"{API_PREFIX}/agents/batch", h_register_batch, auth=False,
           desc="批量注册（500 个 agent 主入口，支持 dry_run 预演）")
    r.post(f"{API_PREFIX}/events", h_trigger, auth=False,
           desc="触发事件 → 按订阅扇出消息")

    # 需凭据（agent 自操作自己的状态/收消息）
    r.post(f"{API_PREFIX}/agents/{{agent_id}}/activate", h_activate,
           desc="激活（pending→active，需凭据）")
    r.post(f"{API_PREFIX}/agents/{{agent_id}}/suspend", h_suspend,
           desc="暂停（需凭据）")
    r.post(f"{API_PREFIX}/agents/{{agent_id}}/retire", h_retire,
           desc="退役（终态，清理订阅，需凭据）")
    r.post(f"{API_PREFIX}/agents/{{agent_id}}/subscriptions", h_subscribe,
           desc="新增/覆盖订阅（需凭据）")
    r.delete(f"{API_PREFIX}/agents/{{agent_id}}/subscriptions", h_unsubscribe,
             desc="删除订阅（需凭据）")
    r.get(f"{API_PREFIX}/agents/{{agent_id}}/messages", h_pull,
          desc="拉取待投消息（需凭据）")
    r.post(f"{API_PREFIX}/agents/{{agent_id}}/messages/{{msg_id}}/ack", h_ack,
           desc="确认消息（需凭据）")

    return r, gw
