# -*- coding: utf-8 -*-
"""Agent 网关 · 降级与恢复的**通知出口**（Issue #37 §8 第三条）。

`mode.py` 已经会把「自动降级」写进审计和看板。但审计要人去翻、看板要人去开 ——
**执行臂半夜挂了，到第二天早上才被发现**，那降级回路等于只生效了「停下来」，
没生效「让人知道它停下来了」。

所以这里补的是**一个出口**，不是一个系统：

    ModeRuntime 判定（降还是没降）
        └─ Notifier.emit(...)  ← 本文件：失败账、去重、脱敏、留痕
              └─ sender(url, body) ← 注入点：默认 stdlib urllib POST JSON

## 三条纪律，都是「不这么做会怎样」倒推出来的

1. **通知失败绝不影响模式判定。** 判定是主路，通知是旁路。webhook 打不通
   就让 `auto` 不降级，是把「报警器坏了」变成「保护关掉了」—— 最糟的一种耦合。
   实现上：`emit()` 吞掉一切异常，只把结果记在状态里。

2. **同一次事件不发第二遍。** `timeout 3s × 并发` 打不通时，每个探针都会想发一次；
   通知的用处在于「发出去」，不在于「发几次」。所以按 `trigger: <mode>` 去重，
   只有状态**真的变了**才发（`reset` 的确认单独一个 key）。

3. **地址要脱敏后才落库。** webhook 地址常带 token（`https://hooks.x/s/abcd1234`），
   而 `/mode` 是 operator 能读的接口、审计是 append-only 的流水。
   把完整地址写进去等于给所有能看板的人发了一把钥匙。
   所以库里只存 `scheme://host/…`，路径用 `…` 替掉。

## 不做什么（别把它当告警平台）

- 不重试、不排队、不落库待发。发不出去就是发不出去，报出来给人看。
- 不做签名（webhook 是对端自己的鉴权形态，各不相同；URL 里带 token 是常见做法，
  所以第 3 条才必须）。
- 不是定时器。它只跟着 `ModeRuntime` 的判定走 —— 判定不动，它也不动。
"""
import json
import os
import threading
from urllib.parse import urlparse

ENV_URL = "GATEWAY_NOTIFY_URL"        # 没配 = 不通知（默认关，与「默认 manual」同调）
ENV_TIMEOUT = "GATEWAY_NOTIFY_TIMEOUT"
ENV_DRY = "GATEWAY_NOTIFY_DRY"        # 1 = 只记账不真发（信号灯与演示用）

K_LAST_EVENT = "notify.last_event"    # 上一次发出去的事件（去重用，重启不丢）
K_LAST_RESULT = "notify.last_result"  # 上一次发送的结果（给看板 / 排障）

#: 这些原因里的地址不许原样露出来。
_SECRET_KEYS = ("token", "key", "secret", "sign", "password")


def mask_url(url):
    """把 webhook 地址压成「能认出是哪台机器、认不出钥匙」的形态。

    `https://hooks.example.com/services/T000/B000/XXXX` → `https://hooks.example.com/…`

    **保留 scheme 与 host**：排障第一个要问的是「这台机器出网了吗」，
    那需要知道打的是谁。**丢掉 path / query**：钥匙基本都在那里。
    query 里就算出现 `host=` 之类看着无害的字段也一并丢 ——
    「挑着保留」是这类脱敏最常见的破法。
    """
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        u = urlparse(raw)
    except Exception:  # noqa: BLE001
        return "…"
    if not u.scheme or not u.hostname:
        return "…"
    host = u.hostname
    if u.port:
        host = f"{host}:{u.port}"
    return f"{u.scheme}://{host}/…"


def notify_url():
    return (os.environ.get(ENV_URL) or "").strip()


def timeout_sec():
    """发送超时。默认 3 秒 —— 它跑在旁路线程里，但线程也是资源，
    一个挂死的对端不该把进程的线程数慢慢吃掉。写 0/负数按默认算。"""
    try:
        n = float((os.environ.get(ENV_TIMEOUT) or "").strip())
    except (TypeError, ValueError):
        return 3.0
    return n if n > 0 else 3.0


def enabled():
    """配了地址才算开。**没配就是不通知**，不假装「通知过了」。"""
    return bool(notify_url())


def _dry():
    return str(os.environ.get(ENV_DRY) or "").strip().lower() in ("1", "true", "yes", "on")


def _default_sender(url, payload, timeout):
    """默认出口：stdlib POST JSON。**只发一次，不重试。**

    返回 `(ok, detail)`。不抛异常 —— 调用方（`emit`）已经兜了，但这一层也兜，
    因为「默认实现不炸」是它作为默认实现的本分。
    """
    if _dry():
        return True, "dry-run（未真发）"
    try:
        import urllib.request
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={"Content-Type": "application/json; charset=utf-8",
                     "User-Agent": "piliang-gateway-notify/1"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            code = getattr(resp, "status", None) or resp.getcode()
        ok = 200 <= int(code) < 300
        return ok, f"HTTP {code}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"


class Notifier:
    """降级 / 恢复的通知出口。一个 `ModeRuntime` 配一个。

    `sender(url, payload, timeout) -> (ok, detail)` 与探针同理：**注入的**。
    信号灯里塞假 sender，就能验「降级会不会发」「发几次」「地址有没有漏」——
    否则这三件事只能靠人肉挂个真 webhook 去看。
    """

    def __init__(self, store, sender=None, url=None, clock=None):
        self.store = store
        self._sender = sender or _default_sender
        self._url_override = url            # 测试/CLI 可覆盖；None = 读 env
        self._clock = clock
        self._lock = threading.Lock()

    # ---------------- 配置 ----------------
    def url(self):
        return (self._url_override if self._url_override is not None
                else notify_url())

    def configured(self):
        return bool(self.url())

    # ---------------- 发送 ----------------
    def emit(self, event, mode_state, detail="", actor="mode", dedup_key=None, extra=None):
        """发一条通知。**永不抛异常，永不改模式。**

        返回 `{"sent": bool, "skipped": str, "ok": bool, "detail": str}`。
        `skipped` 非空 = 没发，且原因写在里面（没配 / 已发过 / dry-run 之外的意外）。

        `dedup_key` 默认是 `事件名: 当前模式` —— 「同一件事」的判据是
        「同一个事件 + 同一个结果状态」。不带模式的话，`auto → manual` 与
        `off → manual` 会被当成同一件事吞掉一朵；带模式就分得开。
        """
        key = dedup_key or f"{event}:{mode_state}"
        out = {"sent": False, "skipped": "", "ok": False, "detail": ""}
        url = self.url()
        if not url:
            out["skipped"] = "未配 webhook（GATEWAY_NOTIFY_URL）"
            return out
        with self._lock:
            # 去重：同一次事件不发第二遍。放在锁里是必须的 ——
            # 探针跑在旁路线程，两发并发判定会在「读 key → 写 key」之间双开。
            if (self.store.meta_get(K_LAST_EVENT, "") or "") == key:
                out["skipped"] = f"已发过（{key}）"
                return out
            payload = {
                "event": event,
                "mode": mode_state,
                "actor": actor,
                "detail": detail,
                "at": (self._clock() if self._clock else None),
                # 脱敏后写进 payload，也写进库 —— 两个出口用同一份，
                # 免得「库里脱了、发给对端的那份没脱」。
                "source": mask_url(url),
            }
            payload.update(extra or {})
            try:
                ok, msg = self._sender(url, payload, timeout_sec())
            except Exception as e:  # noqa: BLE001
                ok, msg = False, f"sender 抛错：{type(e).__name__}: {e}"
            self.store.meta_set(K_LAST_RESULT, json.dumps(
                {"event": event, "mode": mode_state, "ok": bool(ok),
                 "detail": msg, "source": mask_url(url)},
                ensure_ascii=False, default=str))
            out.update(sent=True, ok=bool(ok), detail=msg)
            if ok:
                # **成功才记去重标记**。失败还记的话，对端恢复后就再也不会收到
                # 这一条了 —— 那等于把「发失败」变成「永不补发」。
                self.store.meta_set(K_LAST_EVENT, key)
            return out

    # ---------------- 对外视图 ----------------
    def status(self):
        """看板用：有没有配、上一次发什么了。

        **地址不出现** —— 只给 `configured` 和上次发出去的结果。
        连脱敏后的地址都不给：看板不需要知道打哪个 URL，排障去看审计。
        """
        last = {}
        try:
            last = json.loads(self.store.meta_get(K_LAST_RESULT, "{}") or "{}")
        except Exception:  # noqa: BLE001
            last = {}
        return {
            "configured": self.configured(),
            "channel": "webhook",
            "enabled_env": ENV_URL,
            "last": last,
            "note": ("配 GATEWAY_NOTIFY_URL 即开，不配就是不通知；"
                     "通知失败不影响模式判定，也不会自动重试。"),
        }
