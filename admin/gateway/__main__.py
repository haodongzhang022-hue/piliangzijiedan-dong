# -*- coding: utf-8 -*-
"""`python3 -m admin.gateway` 入口（CLI）。

不起端口也能用——测试与运维大量用这些子命令。参见 docs/AGENT-ONBOARDING.md。
"""
import argparse
import json
import os
import sys
import time

from . import mode as _mode
from . import redact as _redact
from .api import build_router
from .handlers import Gateway, GatewayError
from .store import Store


#: 明文密钥在 CLI 输出里要不要露出来。
#:
#: **默认不露**。理由不是「终端里没人看」，而是终端里的东西会去别的地方：
#: CI 日志、`tee` 出来的文件、截图、粘贴进 issue。一把钥匙只要落过一次锚点，
#: 它就再也不是「只在这一次响应里」了 —— 而注册/轮换的整套纪律（明文只给一次、
#: 库里只有哈希）正是建立在「只此一次」上的。
#:
#: 真需要交付给别人时显式加 `--reveal-secrets`，那一下是**人的决定**，
#: 并且会落一条审计（`cli.secret.reveal`）。默认不打，是让「习惯」和「纪律」同向。
ENV_REVEAL = "GATEWAY_CLI_REVEAL_SECRETS"


def _reveal():
    return str(os.environ.get(ENV_REVEAL) or "").strip().lower() in (
        "1", "true", "yes", "on")


def _audit_reveal(gw, what, subject=""):
    """明文被打印到终端时记一笔。**不记内容，只记这件事发生了。**

    为什么值得一条审计：明文「只此一次」的纪律靠两件事撑着 ——
    ① 库里只有哈希；② 明文只在签发响应里出现过。
    第 ② 条在 CLI 上一旦被 `tee` 出去就不再是「一次」了。所以这个动作要留痕：
    事后要查「这把钥匙是什么时候、从哪个入口漏出去的」，这是唯一能查的地方。
    """
    try:
        gw.store.audit("cli", "cli.secret.reveal", str(subject),
                       {"what": what, "via": "--reveal-secrets",
                        "note": "明文打印到终端（会进 shell 历史 / CI 日志）"})
    except Exception:  # noqa: BLE001
        pass  # 记不上账不该让「已经打印出去的东西」报错——账是补的，不是门的条件


def _out(obj, allow_secret=None):
    """打印结果。`allow_secret=None` → 跟随 `--reveal-secrets` / env。

    `allow_secret=False` 用于「这份输出**永远**不该带明文」的子命令
    （总览、列表、审计）—— 那些路径上没有「需要交付钥匙」的正当理由。
    """
    reveal = _reveal() if allow_secret is None else bool(allow_secret)
    if not reveal:
        scrubbed = _redact.scrub(obj, allow=("public", "internal"))
        # 「没给你」必须说出来。悄悄少给一个字段，人会以为「网关没这个概念」，
        # 然后去翻文档找那个不存在的字段 —— 比多一行提示更费人。
        if scrubbed != obj:
            if isinstance(scrubbed, dict):
                scrubbed["secrets_withheld"] = (
                    "明文密钥未打印（终端/CI 日志会留档）。要交付给别人时加 "
                    "--reveal-secrets（会落一条审计）。")
        obj = scrubbed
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
    # ---- 模式开关（Issue #37）----
    ap.add_argument("--mode", nargs="?", const="__show__", default=None,
                    metavar="auto|manual|off",
                    help="看 / 切模式（不带值=看；reset = 清失败计数）")
    ap.add_argument("--mode-probe", action="store_true",
                    help="体检一次执行臂（auto 下跌到阈值会当场降级）")
    ap.add_argument("--mode-tick-sec", type=float, default=None, metavar="SEC",
                    help="请求路径上自动探针的间隔（0=关；默认取 "
                         "GATEWAY_MODE_TICK_SEC，最后 60）")
    ap.add_argument("--mode-trip-after", type=int, default=None, metavar="N",
                    help="连续失败多少次自动降级（默认 3；0/负数会被当 3 —— "
                         "关掉保护和保护没触发不许长得一样）")
    ap.add_argument("--notify", action="store_true",
                    help="看通知出口状态（配没配、上次发什么了）")
    ap.add_argument("--notify-test", action="store_true",
                    help="真发一条测试通知到 GATEWAY_NOTIFY_URL（不配则不发，如实说）")
    # ---- 工单池（Issue #45：外部调度方领活）----
    ap.add_argument("--work-create", default=None,
                    help='建单（JSON: {"title":...,"priority":80,"handoff":true}）')
    ap.add_argument("--work", nargs="?", const="__list__", default=None,
                    metavar="ID", help="看一张工单（不给值 = 列队列）")
    ap.add_argument("--work-state", default=None,
                    help="配合 --work 列表：queued/claimed/done/failed/cancelled")
    ap.add_argument("--work-limit", type=int, default=50)
    ap.add_argument("--work-claim", default=None, metavar="AGENT_ID",
                    help="【调试用】替某 agent 领一张单。HTTP 接口不接受 operator "
                         "代领（租约要算到真人头上），CLI 这条路是给本地排查的，"
                         "必须点名是谁在领")
    ap.add_argument("--work-finish", default=None, metavar="ID",
                    help="结单（配 --result / --fail）")
    ap.add_argument("--work-handoff", default=None, metavar="ID",
                    help="托管给 AI（配 --no-handoff 收回）")
    ap.add_argument("--work-reclaim", action="store_true",
                    help="回收租约到期的单（占坑不干活回池）")
    ap.add_argument("--work-stats", action="store_true", help="接单池概况")
    ap.add_argument("--result", default="", help="配合 --work-finish：结果摘要")
    ap.add_argument("--fail", action="store_true", help="配合 --work-finish：判失败")
    ap.add_argument("--no-handoff", action="store_true",
                    help="配合 --work-handoff：收回托管（AI 不再领这张）")
    ap.add_argument("--any-work", action="store_true",
                    help="配合 --work-claim：人的单也领（显式越线，会留痕）")
    ap.add_argument("--reveal-secrets", action="store_true",
                    help="在输出里打印明文密钥（注册/轮换交付用；默认不打印，"
                         "因为终端与 CI 日志会留档）")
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

    if args.reveal_secrets:
        os.environ[ENV_REVEAL] = "1"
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
            out = gw.register(json.loads(args.register))
            if _reveal():
                _audit_reveal(gw, "register", (out.get("agent") or {}).get("agent_id"))
            _out(out)
        elif args.register_batch:
            out = gw.register_batch(json.loads(args.register_batch),
                                    dry_run=args.dry_run)
            if _reveal() and (out.get("credentials") or []):
                _audit_reveal(gw, "register.batch", out.get("batch", ""))
            _out(out)
        elif args.trigger:
            spec = json.loads(args.trigger)
            _out(gw.trigger(spec.get("event_type"), spec.get("payload") or {}))
        elif args.audit_verify:
            _out({"ok": True, "audit_chain": gw.store.audit_verify()})
        elif args.maintenance:
            _out(gw.maintenance(nonce_keep_sec=args.nonce_keep_sec))
        elif args.mode is not None:
            if args.mode in ("__show__", ""):
                _out(gw.mode_status())
            elif args.mode == "reset":
                _out(gw.mode_reset(actor="cli"))
            else:
                _out(gw.mode_switch(args.mode, actor="cli", reason=args.reason))
        elif args.mode_probe:
            _out(gw.mode_probe(actor="cli"))
        elif args.notify:
            _out({"ok": True, "notify": gw.mode.notifier.status()})
        elif args.notify_test:
            r = gw.mode.notifier.emit(
                "mode.notify_test", gw.mode.get(),
                detail="测试通知（CLI --notify-test）", actor="cli",
                dedup_key=f"mode.notify_test:{time.time()}")
            gw.store.audit("cli", "mode.notify_test", "", {"result": r})
            # 没配地址时**不许报 ok**：`--notify-test` 有人说「没反应」，先要看这个
            _out({"ok": bool(r.get("ok")), "notify": r,
                  "notify_status": gw.mode.notifier.status()})
            # 退出码跟上 `ok`：脚本里 `--notify-test && 开工` 是它的真实用法，
            # 通道没通却返回 0，等于让「通道坏了」长成「通道好了」。
            if not r.get("ok"):
                return 1
        elif args.mode_tick_sec is not None:
            gw.store.meta_set(_mode.K_TICK, str(args.mode_tick_sec))
            gw.store.audit("cli", "mode.tick_after", "",
                           {"sec": args.mode_tick_sec})
            _out({"ok": True, "tick_after": _mode.tick_interval(gw.store)})
        elif args.mode_trip_after is not None:
            # 落了什么就报什么：写进去 0 而实际生效 3 的时候，报告里必须显示 3，
            # 否则运维会以为「阈值调好了」。（`trip_after` 会把 0 纠正回 3。）
            gw.store.meta_set(_mode.K_TRIP, str(args.mode_trip_after))
            eff = _mode.trip_after(gw.store)
            gw.store.audit("cli", "mode.trip_after", "",
                           {"raw": args.mode_trip_after, "effective": eff})
            src = _mode.config_source(gw.store)[_mode.K_TRIP]
            _out({"ok": True, "trip_after": eff,
                  "requested": args.mode_trip_after,
                  "corrected": eff != args.mode_trip_after,
                  # 「写进去了不等于生效了」。env 盖着的时候必须当场说 ——
                  # 否则运维会以为阈值调好了，然后对着一个不降级的网关查半天。
                  "effective_from": src["from"],
                  "shadowed_by_env": src["shadowed"],
                  # 先说「这次写进去的值生效了没」，再说「有没有被 env 盖着」——
                  # 两件事都会让 `trip_after != requested`，混成一句就会归错因
                  # （本轮第一版就把「0 被纠正成 3」报成了「被 env 盖着」）。
                  "note": "；".join(
                      [x for x in (
                          ("0 / 负数等于关掉保护，会被纠正成 "
                           f"{eff}") if eff != args.mode_trip_after else "",
                          (f"⚠️ 环境变量 {src['env_name']}={src['env']} "
                           f"盖住库里的值，生效的是 {eff}") if src["shadowed"] else "",
                          "" if src["shadowed"] else f"已生效（来源 {src['from']}）",
                      ) if x])})
        elif args.work_create:
            _out(gw.work_create(json.loads(args.work_create), actor="cli"))
        elif args.work and args.work != "__list__" and not args.work_claim:
            _out(gw.work_get(args.work))
        elif args.work_claim:
            body = {"only_handoff": not args.any_work}
            _out(gw.work_claim(args.work_claim, body, actor="cli"))
        elif args.work_finish:
            _out(gw.work_finish(args.work_finish,
                               {"ok": not args.fail, "result": args.result},
                               actor="cli", force=True))
        elif args.work_handoff:
            _out(gw.work_handoff(args.work_handoff, on=not args.no_handoff,
                                 actor="cli"))
        elif args.work_reclaim:
            _out(gw.work_reclaim(actor="cli"))
        elif args.work_stats:
            _out(gw.work_stats())
        elif args.work is not None or args.work_state is not None:
            _out(gw.work_list(state=args.work_state, limit=args.work_limit))
        elif args.security:
            _out({"ok": True, "security": gw.security_posture()})
        elif args.rotate:
            out = gw.rotate_secret(args.rotate, actor="operator")
            if _reveal():
                _audit_reveal(gw, "rotate", args.rotate)
            _out(out)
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
