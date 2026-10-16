#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent 对接客户端示例（可直接抄进你的项目）。

只依赖标准库。覆盖全生命周期：
    注册 → （必要时激活）→ 订阅 → 拉消息 → 确认 → 退役

用法：
    # 一次性：注册 + 订阅 + 拉一轮
    python3 docs/examples/agent_client.py --base http://localhost:8091 \
        --name my-agent --project myorg-x --endpoint http://my/hook

    # 常驻轮询
    python3 docs/examples/agent_client.py ... --loop
"""
import argparse
import json
import time
import urllib.error
import urllib.request


class AgentClient:
    """极简网关客户端。把「协议细节」收在一处，业务代码只管 on_event。"""

    def __init__(self, base, agent_id=None, secret=None, timeout=10):
        self.base = base.rstrip("/")
        self.agent_id = agent_id
        self.secret = secret
        self.timeout = timeout

    # ---- 底层 ----
    def _call(self, method, path, body=None, auth=True):
        url = f"{self.base}/api/v1{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        if auth and self.agent_id and self.secret:
            req.add_header("X-Agent-Id", self.agent_id)
            req.add_header("X-Agent-Secret", self.secret)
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
    ap.add_argument("--name", default="example-agent")
    ap.add_argument("--project", default="example-project")
    ap.add_argument("--endpoint", default="http://example.invalid/hook")
    ap.add_argument("--caps", default="")
    ap.add_argument("--interval", type=float, default=5.0)
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--rounds", type=int, default=1, help="非 --loop 时的轮询次数")
    args = ap.parse_args()

    cli = AgentClient(args.base)
    print("接口自描述：", cli.meta().get("gateway"), cli.meta().get("version"))

    out = cli.register(args.name, args.project, args.endpoint,
                       caps=[c for c in args.caps.split(",") if c],
                       subscriptions=[{"event_type": "*"}])
    if not out.get("ok"):
        print("注册失败：", out)
        return 1
    state = out["agent"]["state"]
    print(f"注册成功：{cli.agent_id} 状态={state} 命中规则={out['verdict']['rule']}")

    if state == "pending":
        print("当前为待验态，尝试自激活（若部署方有闸门则需等待审批）…")
        print("激活结果：", cli.activate())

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
