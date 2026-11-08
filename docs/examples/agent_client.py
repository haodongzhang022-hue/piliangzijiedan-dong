#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 对接客户端示例（可直接抄进你的项目）。

只依赖标准库。覆盖全生命周期：
    注册 → （必要时激活）→ 订阅 → 拉消息 → 确认 → 退役

另有**请求签名**（Issue #34 之后那轮补的）：带 `--operator-signing-key` 时，
每个请求会附一条 `Authorization: Gateway-HMAC ...` 头 ——
线路上**不再出现密钥**，且每条请求一次性（nonce），中间人拿到也放不回去。
签名串与正则见 docs/AGENT-ONBOARDING.md §6.6；网关侧开关
`GATEWAY_REQUIRE_SIGNING=1` 时无签名一律拒。

用法：
    # 一次性：注册 + 订阅 + 拉一轮（**注册要 operator 令牌**）
    python3 docs/examples/agent_client.py --base http://localhost:8091 \
        --operator-token "$GATEWAY_OPERATOR_TOKEN" \
        --name my-agent --project myorg-x --endpoint http://my/hook

    # 已经有凭据：跳过注册，直接用自己那把钥匙拉消息
    python3 docs/examples/agent_client.py --base http://localhost:8091 \
        --agent-id agt_xxx --secret ak_xxx --no-register

    # 常驻轮询
    python3 docs/examples/agent_client.py ... --loop
"""
import argparse
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.request

#: 与网关同一套文法（`admin/gateway/signing.py`）。这里**照抄一份**是刻意的：
#: 对接方不装本仓代码，所以示例必须是自包含、可直接复制的一段 ——
#: 但也因此留了一条「两处文法要同时改」的欠债（手册里标了）。
SIGN_SCHEME = "Gateway-HMAC"
SIGN_SCHEME_V1 = "GW-HMAC-v1"


def _sha256_hex(raw):
    return hashlib.sha256(raw).hexdigest()


def body_digest(body):
    if body is None:
        return _sha256_hex(b"")
    if isinstance(body, (bytes, bytearray)):
        return _sha256_hex(bytes(body))
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")).encode("utf-8")
    return _sha256_hex(raw)


def signed_path(path):
    """**路径 + 排序后的 query** 一起签。

    只签路径有三个后果，实跑都遇到过：改 `?limit=` 等于改一条被认可的请求；
    客户端签裸路径而服务端按带参路径验 → 所有带参数的 GET 一律 `bad_sig`；
    「看起来能通、其实参数没被保护」是最难发现的一种。
    """
    import urllib.parse as _up
    parts = _up.urlsplit(str(path or "/"))
    if not parts.query:
        return parts.path or "/"
    pairs = sorted((k, v[0]) for k, v in
                   _up.parse_qs(parts.query, keep_blank_values=True).items())
    return (parts.path or "/") + "?" + _up.urlencode(pairs)


def string_to_sign(method, path, body, ts, nonce):
    return "\n".join([SIGN_SCHEME_V1, method.upper(), signed_path(path),
                       body_digest(body), str(int(ts)), nonce])


def key_digest(signing_key, salt):
    """`salt$sha256(salt|gk_)` —— 网关库里存的就是这一行。

    **agent 自签必须用摘要，不是 `gk_` 明文**：服务端只存哈希（不落明文是纪律），
    它拿哈希复算 HMAC；客户端若拿明文算，两边永远不是同一串（= `bad_sig`）。
    盐在注册响应的 `credential.key_id` 里（`agent:<id>@<salt>`）。
    """
    return f"{salt}$" + hashlib.sha256(
        (salt + "|" + signing_key).encode("utf-8")).hexdigest()


def sign_header(secret, method, path, body=None, key_id="operator", ts=None,
                nonce=None):
    """算一条签名头。**每次请求都要重算**（nonce 一次性）——不要复用。

    `secret` 有两种合法形态：

      - operator 的部署密钥（明文，与网关 env 里同一把）
      - **agent 的签名材料**：`key_digest(gk_, salt)`，`key_id=agent:<id>@<salt>`
        （注册响应里 `credential.key_id` 直接给整串，别自己拼）

    **`ak_`（agent 凭据）不能拿来签名**：网关只认它做 `X-Agent-Secret`。
    """
    ts = int(ts if ts is not None else time.time())
    nonce = nonce or secrets.token_hex(8)
    sts = string_to_sign(method, path, body, ts, nonce)
    sig = hmac.new(secret.encode("utf-8"), sts.encode("utf-8"),
                   hashlib.sha256).hexdigest()
    return (f"{SIGN_SCHEME} key_id={key_id}, nonce={nonce}, "
            f"ts={ts}, sig={sig}")


class AgentClient:
    """极简网关客户端。把「协议细节」收在一处，业务代码只管 on_event。"""

    def __init__(self, base, agent_id=None, secret=None, timeout=10,
                 operator_token=None, signing_key=None, sign_requests=False,
                 key_id="operator", signing_salt=""):
        self.base = base.rstrip("/")
        self.agent_id = agent_id
        self.secret = secret
        self.timeout = timeout
        # 治理面钥匙（注册/轮换这类动作要）。agent 自己的操作不用它——
        # 「能拿 operator 就别拿 agent」是错的：最小权限反而更安全。
        self.operator_token = operator_token
        # 签名密钥：与上面的令牌**分开**（一把泄漏不等于全线失守）。
        # `sign_requests` 是客户端开关：开了就每条请求都签。
        self.signing_key = signing_key
        self.sign_requests = bool(sign_requests and signing_key)
        self.key_id = key_id
        # agent 自签：`gk_` + 盐 → 签名材料（`key_id` 里已含盐时从这里也能取）
        if signing_key and signing_key.startswith("gk_") and agent_id:
            salt = signing_salt or (key_id.split("@", 1)[1]
                                    if "@" in key_id else "")
            if salt:
                self.signing_key = key_digest(signing_key, salt)
                self.key_id = f"agent:{agent_id}@{salt}"

    # ---- 底层 ----
    def _call(self, method, path, body=None, auth=True):
        url = f"{self.base}/api/v1{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if auth and self.agent_id and self.secret:
            req.add_header("X-Agent-Id", self.agent_id)
            req.add_header("X-Agent-Secret", self.secret)
        if self.operator_token:
            req.add_header("X-Operator-Token", self.operator_token)
        if self.sign_requests:
            # 一次一签：nonce 不复用，重试也是新签名（否则会被当成重放拒掉）
            req.add_header("Authorization",
                           sign_header(self.signing_key, method,
                                       f"/api/v1{path}", body,
                                       key_id=self.key_id))
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            # 网关的错误也是 JSON，带 ok:false + error
            try:
                return json.loads(e.read().decode("utf-8"))
            except Exception:
                return {"ok": False, "error": f"HTTP {e.code}"}

    # ---- 生命周期 ----
    def meta(self):
        return self._call("GET", "/meta", auth=False)

    def register(self, name, project, endpoint, caps=None, tenant="default",
                 subscriptions=None):
        """注册。**要 operator 令牌**（Issue #34 起）——注册等于发钥匙，不能匿名做。"""
        out = self._call("POST", "/agents", {
            "name": name, "project": project, "endpoint": endpoint,
            "caps": caps or [], "tenant": tenant,
            "subscriptions": subscriptions or [{"event_type": "*"}],
        }, auth=False)
        if out.get("ok") and out.get("credential"):
            self.agent_id = out["credential"]["agent_id"]
            self.secret = out["credential"]["secret"]
        return out

    def activate(self):
        return self._call("POST", f"/agents/{self.agent_id}/activate")

    def suspend(self, reason=""):
        return self._call("POST", f"/agents/{self.agent_id}/suspend",
                          {"reason": reason})

    def retire(self, reason=""):
        return self._call("POST", f"/agents/{self.agent_id}/retire",
                          {"reason": reason})

    def subscribe(self, event_type, match=None):
        return self._call("POST", f"/agents/{self.agent_id}/subscriptions",
                          {"event_type": event_type, "match": match or {}})

    def rotate(self):
        """轮换：签发新凭据，旧的当场失效。要 operator 令牌。"""
        out = self._call("POST", f"/agents/{self.agent_id}/rotate")
        if out.get("ok") and out.get("credential"):
            self.agent_id = out["credential"]["agent_id"]
            self.secret = out["credential"]["secret"]
        return out

    def revoke(self, reason=""):
        """吊销（失窃第一步）：该 agent 需重新轮换才能再认证。"""
        return self._call("POST", f"/agents/{self.agent_id}/revoke",
                          {"reason": reason})

    def security(self):
        """安全态势：凭据存储形态 / 令牌是否还是默认值 / 限流额度。要 operator。"""
        return self._call("GET", "/security")

    # ---- 接单池（Issue #45） ----
    # 游戏 / NPC / 中控都能调这几个。**领单要 agent 身份**：租约与账都按
    # 「谁拿着」算，operator 代领会让每一笔账都对不上人（网关会 403）。
    def post_job(self, title, priority=50, payload=None, handoff=False,
                 project="", tags=None):
        """建单（要 operator 令牌）。`handoff=True` 才是「显式托管给 AI」。"""
        return self._call("POST", "/work", {
            "title": title, "priority": priority, "payload": payload or {},
            "handoff": handoff, "project": project, "tags": tags or []})

    def jobs(self, state=None, limit=50):
        """看池子（要 operator 令牌）。"""
        q = f"?limit={limit}" + (f"&state={state}" if state else "")
        return self._call("GET", "/work" + q)

    def claim(self, lease_sec=300, only_handoff=True, project=None,
              priority_min=None):
        """**领一张**。返回 `{"ok","work","reason"}`。

        `reason` 的两种「没领到」要分开处理：
          `empty`     → 池子空，收工
          `contended` → 刚被别人抢走，**接着试**

        把争抢当没活，会让流水线在高峰期自己降速 —— 这是最容易写错的一处。
        """
        body = {"lease_sec": lease_sec, "only_handoff": only_handoff}
        if project:
            body["project"] = project
        if priority_min is not None:
            body["priority_min"] = priority_min
        return self._call("POST", "/work/claim", body)

    def renew(self, work_id, lease_sec=300):
        """续租：活干得比租约长必须续，否则单子会被回收给别人。"""
        return self._call("POST", f"/work/{work_id}/renew",
                          {"lease_sec": lease_sec})

    def finish(self, work_id, ok=True, result="", fail_reason=""):
        """结单。只有持有人能结（治理面代结会记 force）。"""
        return self._call("POST", f"/work/{work_id}/finish",
                          {"ok": ok, "result": result,
                           "fail_reason": fail_reason})

    def handoff(self, work_id, on=True):
        """托管开关（要 operator 令牌）。"""
        return self._call("POST", f"/work/{work_id}/handoff", {"handoff": on})

    # ---- 消息 ----
    def pull(self, limit=50):
        out = self._call("GET", f"/agents/{self.agent_id}/messages?limit={limit}")
        return out.get("messages", []) if out.get("ok") else []

    def ack(self, msg_id, ok=True, note=""):
        return self._call("POST",
                          f"/agents/{self.agent_id}/messages/{msg_id}/ack",
                          {"ok": ok, "note": note})


def main():
    ap = argparse.ArgumentParser(description="Agent 网关对接示例客户端")
    ap.add_argument("--base", default="http://localhost:8091")
    ap.add_argument("--operator-token", default=os.environ.get("GATEWAY_OPERATOR_TOKEN", ""),
                    help="治理面令牌（注册/轮换要；也可用环境变量）")
    ap.add_argument("--agent-id", default="", help="已有凭据时直接给")
    ap.add_argument("--signing-key", default="", help="agent 自签用的 gk_（与 ak_ 两把）")
    ap.add_argument("--secret", default="", help="已有凭据时直接给")
    ap.add_argument("--no-register", action="store_true",
                    help="跳过注册（已持有凭据时用）")
    ap.add_argument("--name", default="example-agent")
    ap.add_argument("--project", default="example-project")
    ap.add_argument("--endpoint", default="http://example.invalid/hook")
    ap.add_argument("--caps", default="")
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--rounds", type=int, default=1, help="非 --loop 时的轮询次数")
    ap.add_argument("--operator-signing-key", default=os.environ.get(
        "GATEWAY_OPERATOR_SIGNING_KEY", ""),
        help="请求签名用的密钥（与 operator 令牌分开两把）")
    ap.add_argument("--signing-salt", default="",
                    help="agent 自签用的盐（在 credential.key_id 的 @ 后面）")
    ap.add_argument("--agency-key-id", default="",
                    help="agent 自签时把注册响应里的 credential.key_id 整串填进来")
    ap.add_argument("--work-once", action="store_true",
                    help="领一张托管单、假装干完、结单（接单池闭环演示）")
    ap.add_argument("--work-loop", type=float, default=0,
                    help="节拍（秒）：循环领单干活，0=不循环")
    ap.add_argument("--post-job", default="",
                    help="先建一张托管单（要 operator 令牌），再领")
    ap.add_argument("--sign", action="store_true",
                    help="开启请求签名（配 --operator-signing-key 或 agent 自己的 "
                         "gk_ + key_id；网关开 GATEWAY_REQUIRE_SIGNING=1 时必须）")
    args = ap.parse_args()

    # 签名密钥可以给两种：operator 的部署密钥（治理面），或 agent 自己的 gk_。
    # agent 自签时把 `credential.key_id` 整串塞进 --agency-key-id（含盐）。
    kid = args.agency_key_id or "operator"
    skey = args.operator_signing_key or args.signing_key
    cli = AgentClient(args.base, agent_id=args.agent_id or None,
                      secret=args.secret or None,
                      operator_token=args.operator_token or None,
                      signing_key=skey or None,
                      sign_requests=args.sign,
                      key_id=kid, signing_salt=args.signing_salt)
    meta = cli.meta()
    print("接口自描述：", meta.get("gateway"), meta.get("version"))
    if meta.get("ok"):
        lv = {e["path"]: e.get("level") for e in meta.get("endpoints", [])}
        print("  注册需要的身份：", lv.get("/api/v1/agents"))

    if not args.no_register:
        out = cli.register(args.name, args.project, args.endpoint,
                           caps=[c for c in args.caps.split(",") if c],
                           subscriptions=[{"event_type": "*"}])
        if not out.get("ok"):
            print("注册失败：", out)
            if out.get("need") == "operator":
                print("  → 这个动作要 operator 令牌，加 --operator-token（或设环境变量）")
            return 1
        state = out["agent"]["state"]
        print(f"注册成功：{cli.agent_id} 状态={state} 命中规则={out['verdict']['rule']}")
        cr = out.get("credential") or {}
        print(f"  凭据指纹 {cr.get('secret_fp')}（明文只此一次，请立刻存进密钥管理）")
        if cr.get("key_id"):
            # 把这行抄下来：下次不注册也能自签（--agency-key-id + --signing-key gk_）
            print(f"  签名用的 key_id：{cr.get('key_id')}")
            print(f"  签名密钥 gk_ 指纹：{cr.get('signing_key_fp')}")

        if state == "pending":
            print("当前为待验态，尝试自激活（若部署方有闸门则需等待审批）…")
            print("激活结果：", cli.activate())

    # ---- 接单池演示（Issue #45）----
    if args.post_job:
        out = cli.post_job(args.post_job, priority=70, handoff=True)
        print("建单：", out.get("work", {}).get("title"), out.get("work", {}).get("state"))

    if args.work_once or args.work_loop > 0:
        def do_one():
            out = cli.claim(lease_sec=120)
            if not out.get("work"):
                print("  没领到：", out.get("reason"))
                return False
            job = out["work"]
            print(f"  ← 领到 [{job['priority']}] {job['title']} "
                  f"（租约剩 {out.get('lease', {}).get('sec')}s）")
            # 干得比租约长的项目在这里续一下：
            #   cli.renew(job["work_id"], lease_sec=120)
            print("    干活…", json.dumps(job.get("payload") or {},
                                          ensure_ascii=False)[:80])
            print("  结单：", cli.finish(job["work_id"], ok=True,
                                          result="example-client").get("ok"))
            return True

        if args.work_loop > 0:
            print(f"接单循环：每 {args.work_loop}s 一拍（Ctrl-C 结束）")
            try:
                while True:
                    do_one()
                    time.sleep(args.work_loop)
            except KeyboardInterrupt:
                print("停止。")
        else:
            do_one()

    rounds = 0
    while True:
        msgs = cli.pull()
        for m in msgs:
            print(f"  ← [{m['event_type']}] {json.dumps(m['payload'], ensure_ascii=False)}")
            cli.ack(m["msg_id"], ok=True, note="handled by example")
        if not msgs:
            print("  （无待投消息）")
        rounds += 1
        if not args.loop and rounds >= args.rounds:
            break
        time.sleep(args.interval)

    if args.loop:
        print("退役：", cli.retire("示例结束"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
