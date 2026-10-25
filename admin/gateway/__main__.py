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
    ap.add_argument("--audit-verify", action="store_true",
                    help="校验审计哈希链（改过行会指到断在第几行）")
    ap.add_argument("--maintenance", action="store_true",
                    help="清理过期 nonce（窗口外的 nonce 本来就过不了校验）")
    ap.add_argument("--nonce-keep-sec", type=int, default=None,
                    help="配合 --maintenance：保留多少秒内的 nonce（默认 2×窗口）")
    ap.add_argument("--sign-request", action="store_true",
                    help="给 CLI 的写动作带一条 requests 签名头（配合 --signing-key）")
    # ---- 第二道：请求签名（Issue #34 之后那轮） ----
    ap.add_argument("--sign", default=None, metavar="METHOD",
                    help="算一条请求签名并打印（配 --path/--body/--sign-key-id）")
    ap.add_argument("--path", default="/api/v1/meta", help="配合 --sign：请求路径")
    ap.add_argument("--body", default=None, help="配合 --sign：请求体（JSON 串）")
    ap.add_argument("--sign-key-id", default="operator",
                    help="配合 --sign：key_id（默认 operator；"
                         "agent 自己签用 agent:<agent_id>，密钥给 gk_）")
    ap.add_argument("--signing-key", default=None,
                    help="签名密钥明文（默认取 GATEWAY_OPERATOR_SIGNING_KEY；"
                         "agent 自签时给自己的 gk_）")
    ap.add_argument("--verify-sign", default=None,
                    help="验一条签名头（要 --signing-key 或 env）")
    args = ap.parse_args(argv)

    if args.db:
        os.environ["GATEWAY_DB"] = args.db
    if args.signing_key and not os.environ.get("GATEWAY_OPERATOR_SIGNING_KEY"):
        os.environ["GATEWAY_OPERATOR_SIGNING_KEY"] = args.signing_key
    if args.rules:
        os.environ["GATEWAY_RULES"] = args.rules

    gw = Gateway(Store(os.environ.get("GATEWAY_DB")) if args.db else None,
                 ruleset=args.rules)

    try:
        if args.sign:
            from . import signing as _signing
            key = (args.signing_key
                   or os.environ.get("GATEWAY_OPERATOR_SIGNING_KEY") or "")
            if not key:
                _out({"ok": False,
                      "error": "没给签名密钥：加 --signing-key 或设 "
                               "GATEWAY_OPERATOR_SIGNING_KEY"})
                return 1
            body = json.loads(args.body) if args.body else None
            # key_id 可以是 `agent:<agent_id>`：那时用**该 agent 自己那把 gk_**签名，
            # 网关按库里的哈希验（不需要明文）。这条是「终端 / 本地中控」的路子：
            # 中控手里只有自己的 gk_，不该也不该拿到 operator 的部署密钥。
            header = _signing.sign(key, args.sign, args.path, body,
                                   key_id=args.sign_key_id)
            _out({"ok": True, "header": header,
                  "string_to_sign": _signing.string_to_sign(
                      args.sign, args.path, body,
                      _signing.parse_auth(header)["ts"],
                      _signing.parse_auth(header)["nonce"]),
                  "usage": f"curl -H 'Authorization: {header}' "
                           f"-X {args.sign.upper()} <base>{args.path}"})
        elif args.verify_sign:
            from . import signing as _signing
            key = (args.signing_key
                   or os.environ.get("GATEWAY_OPERATOR_SIGNING_KEY") or "")
            if not key:
                _out({"ok": False, "error": "没给签名密钥"})
                return 1
            body = json.loads(args.body) if args.body else None
            v = _signing.verify(key, args.verify_sign, args.sign or "GET",
                               args.path, body)
            _out({"ok": v["ok"], "verify": {k: v[k] for k in
                                            ("ok", "reason")}})
            return 0 if v["ok"] else 1
        elif args.serve:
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
        elif args.audit_verify:
            _out({"ok": True, "audit_chain": gw.store.audit_verify()})
        elif args.maintenance:
            _out(gw.maintenance(nonce_keep_sec=args.nonce_keep_sec))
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
