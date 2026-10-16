# -*- coding: utf-8 -*-
"""`python3 -m admin.gateway` 入口（CLI）。

不起端口也能用——测试与运维大量用这些子命令。参见 docs/AGENT-ONBOARDING.md。
"""
import argparse
import json
import os
import sys

from .api import build_router
from .handlers import Gateway, GatewayError
from .store import Store


def _out(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="python3 -m admin.gateway",
        description="Agent 接入网关：注册 / 触发 / 消息 / 生命周期")
    ap.add_argument("--serve", action="store_true", help="起 HTTP 网关")
    ap.add_argument("--port", type=int, default=8091)
    ap.add_argument("--db", default=None, help="网关库路径（默认 .gateway/gateway.sqlite3）")
    ap.add_argument("--rules", default=None, help="规则集 JSON 路径")
    ap.add_argument("--overview", action="store_true", help="总览")
    ap.add_argument("--rules-templates", action="store_true", help="列出准入规则")
    ap.add_argument("--agents", action="store_true", help="列出 agent")
    ap.add_argument("--audit", action="store_true", help="审计流水尾部")
    ap.add_argument("--audit-limit", type=int, default=20)
    ap.add_argument("--register", default=None, help="注册一个 agent（JSON 字符串）")
    ap.add_argument("--register-batch", default=None, help="批量注册（JSON 数组字符串）")
    ap.add_argument("--dry-run", action="store_true", help="配合 --register-batch：只预演")
    ap.add_argument("--trigger", default=None, help="触发事件（JSON: {event_type,payload}）")
    ap.add_argument("--endpoints", action="store_true", help="打印 API 自描述")
    ap.add_argument("--security", action="store_true", help="安全态势（凭据/令牌/限流）")
    ap.add_argument("--rotate", default=None, help="轮换某 agent 的凭据（agent_id）")
    ap.add_argument("--revoke", default=None, help="吊销某 agent 的凭据（agent_id）")
    ap.add_argument("--reason", default="", help="配合 --revoke：吊销原因")
    args = ap.parse_args(argv)

    if args.db:
        os.environ["GATEWAY_DB"] = args.db
    if args.rules:
        os.environ["GATEWAY_RULES"] = args.rules

    gw = Gateway(Store(os.environ.get("GATEWAY_DB")) if args.db else None,
                 ruleset=args.rules)

    try:
        if args.serve:
            from .http import serve
            router, _ = build_router(gw)
            serve(router, gw, port=args.port)
        elif args.rules_templates:
            _out({"ok": True, "rules": __import__(
                "admin.gateway.rules", fromlist=["x"]).load_rules(args.rules)})
        elif args.overview:
            _out(gw.overview())
        elif args.agents:
            _out(gw.list_agents())
        elif args.audit:
            _out(gw.audit_tail(args.audit_limit))
        elif args.register:
            _out(gw.register(json.loads(args.register)))
        elif args.register_batch:
            _out(gw.register_batch(json.loads(args.register_batch),
                                   dry_run=args.dry_run))
        elif args.trigger:
            spec = json.loads(args.trigger)
            _out(gw.trigger(spec.get("event_type"), spec.get("payload") or {}))
        elif args.security:
            _out({"ok": True, "security": gw.security_posture()})
        elif args.rotate:
            _out(gw.rotate_secret(args.rotate, actor="operator"))
        elif args.revoke:
            _out(gw.revoke_secret(args.revoke, reason=args.reason, actor="operator"))
        elif args.endpoints:
            router, _ = build_router(gw)
            _out({"ok": True, "endpoints": router.describe()})
        else:
            ap.print_help()
    except GatewayError as e:
        _out(e.to_dict())
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
