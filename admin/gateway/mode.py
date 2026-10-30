# -*- coding: utf-8 -*-
"""Agent 网关 · 模式运行时（Issue #37）。

这是「**开不开自动派单这个模式**」的调节旋钮，也是它的**降级回路**。

## 为什么机制要放本仓，而不是放上游

Issue #37 那句：「他不能用的时候，也能正常架构师使用。」

自动派单这套东西，执行臂在上游（`dispatcher` 的常驻驱动 / NPC 事件）。
把开关和降级也押在上游，等于：**上游一抖，这边连「关掉它」都做不到。**
所以这里的分工是硬划的：

    本仓（机制）      开关状态 / 健康判定 / 降级与恢复 / 审计 / 对外契约
    上游（执行臂）    真正去派单。**可插拔、可缺席**

执行臂缺席时，`manual` 模式是**完整可用的闭环**——架构师照常接单、派活、
看板，只是不自动。这不是「降级到残废」，是「降级到人开车」。

## 三个模式

    auto    自动派单开。执行臂不通 → **自动**降到 manual（不静默，带理由）
    manual  人工接管。架构师自己派活，**不依赖任何上游**。默认值就是它。
    off     派单整体停摆（连人工闸门也停）。给「先别动」的场景用。

`auto` 是唯一**依赖外部**的模式，所以它也是唯一会自己掉下来的模式。
`manual` / `off` 不依赖任何东西——这叫「默认安全侧」。

## 降级判据：连续失败，不是单次失败

    单次失败就降级 → 网络抖一下就停机，人会去把阈值调成 0（等于关掉保护）
    永不降级       → 出事了还在自动派单，是最糟的一种「正常运行」

所以：**连续 N 次**探针失败才降级，成功一次就清零。N 由 `GATEWAY_MODE_TRIP_AFTER`
控制（默认 3）。降级**只降不升**：恢复必须有人点头（`--reset` 或 POST /mode/arm），
因为「自己恢复了」和「其实还在抖」长得一模一样，机器分不清，人分得清。

## 降级回路要**有人转**，不能只在「有人来看」时才转

四个入口（`/mode`、`/mode/probe`、`/mode/reset`、POST /mode）都会跑探针，
但 `--serve` 那个常驻进程才是唯一真去派单的形态 —— 执行臂半夜挂了，
不该挂到第二天早上有人打开页面才发现。所以加 `tick()`：**按间隔节流的探针**，
挂在每个 HTTP 请求路径上（`signature` 之后、`authorize` 之前；失败吞掉，不影响请求）。间隔 `GATEWAY_MODE_TICK_SEC`
（默认 60 秒，0 = 关掉）。仍然不是「定时器」：没有请求来 = 没有降级判定，
真无人值守要配 cron 打 `/api/v1/mode/probe`（见 docs/MODE-SWITCH.md §8）。

## 响了要有人听见：通知出口

降级写进审计和看板还不够 —— 审计要人翻、看板要人开，执行臂半夜挂了照样
挂到第二天早上。所以 `Notifier`（`notify.py`）在**状态真的变**时发一条 webhook：

    auto → manual（自动降级）   发 `mode.trip`
    重新切回 auto              发 `mode.recover`
    人工切到 manual / off      发 `mode.stop`（主动停，不是坏了）

三件事刻意如此：**通知失败不改判定**（报警器坏了不等于保护该关掉）、
**同一次事件不发第二遍**（去重 key = 事件 + 结果模式）、
**地址脱敏后才落库**（webhook URL 常带 token，而 `/mode` 是 operator 能读的、
审计是 append-only 的）。没配 `GATEWAY_NOTIFY_URL` 就是不通知，不假装发过。

## 探针是注入的，不是写死的

`ModeRuntime(probe=fn)`：`fn()` 返回 `(ok: bool, detail: str)`。
网关默认探针看三件事：执行臂地址配了没、能不能连上、有没有在报错。
测试注入假探针 → 「降级」这件事本身可被验证（否则只能靠人肉等故障）。
"""
import json
import os
import threading
import time

from . import notify as _notify

#: `auto` 依赖外部执行臂；`manual` / `off` 谁都不依赖。
MODES = ("auto", "manual", "off")
DEFAULT_MODE = "manual"

#: 不依赖外部执行臂的模式（「默认安全侧」——上游挂了也只有这两个还站着）
SELF_CONTAINED = ("manual", "off")

#: 落到这些模式 = 降过级（看板上要显眼，不能和「人主动切的」长得一样）
DEGRADED = ("manual",)

#: 自动降级后，人做了一次「我知道它掉下来了」的确认（`mode_reset`）时，
#: `set_by` 会被改成这个值 —— 页面据此把红灯降成「已确认的降级」。
#: **模式不动**（只降不升），动的只是「这事有人看过了吗」。
ACKED = "auto-trip-acked"

K_MODE = "mode.state"          # 当前模式
K_SET_BY = "mode.set_by"       # 谁切的（operator / auto-trip / cli）
K_REASON = "mode.reason"       # 为什么（降级的理由要能读，不能只说「失败了」）
K_AT = "mode.at"               # 何时切的
K_STREAK = "mode.fail_streak"  # 连续失败计数
K_TRIP = "mode.trip_after"     # 阈值（跟着状态走，重启不丢）
K_LAST = "mode.last_probe"     # 上次探针结果（JSON）
K_TICK = "mode.tick_after"     # 自动探针间隔（秒，跟着状态走）
K_TICKED = "mode.ticked_at"    # 上次自动探针的时刻（节流用）

#: 探针结论的保质期（秒）。见 `freshness()`：过了这个时长，`last_probe` 是**旧账**。
#: 取 300 而不是 60：探测本来就是「请求驱动 + 节流」，一个没人访问的网关
#: 十分钟不探是正常的，不该天天喊旧。喊得太勤的告警等于没有告警。
PROBE_STALE_SEC = 300.0


def _env_int(name):
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def config_source(store=None):
    """配置**从哪儿来的**。三个开关各说一句，不合成一个 `"env"`。

    这件事原先没人管：`trip_after()` 是「env 优先，其次库」，看起来讲道理，
    实际效果是**运维在 CLI 上改的值会被一个没人记得的 env 静默盖掉**，
    而 `--mode-trip-after` 的报告只说了「env 存在时优先」，没说「现在正在被盖」。

    发现它的代价很具体：调阈值调了三次「怎么不生效」，最后才想到 env。
    这类问题的修法不是「去掉 env 优先级」（部署侧确实需要 env），
    而是**让覆盖这件事说出来** —— 状态里带一个 `config_source`，
    值读的是库、而 env 也设着的时候，页面和 CLI 都能直接看见。

    返回 `{键: {"effective", "from", "db", "env", "shadowed"}}`。
    """
    out = {}
    for key, env_name, getter in (
            (K_TRIP, "GATEWAY_MODE_TRIP_AFTER", trip_after),
            (K_TICK, "GATEWAY_MODE_TICK_SEC", tick_interval)):
        dbv = (store.meta_get(key, "") or "").strip() if store is not None else ""
        envv = (os.environ.get(env_name) or "").strip()
        if envv:
            src = "env"
        elif dbv:
            src = "db"
        else:
            src = "default"
        out[key] = {
            "effective": getter(store),
            "from": src,
            "db": dbv,
            "env": envv,
            # 「库里有值、但被 env 盖着」—— 就是那种调了不生效的情形。
            "shadowed": bool(dbv and envv and dbv != envv),
            "env_name": env_name,
        }
    return out


def trip_after(store=None):
    """连续失败多少次触发自动降级。

    环境变量优先（部署侧能调），其次库里（运维在接口上改的），最后默认 3。
    **不允许 0**：0 或负数等于关掉保护，而「关掉保护」和「保护没触发」长得一样，
    这是最不该静默发生的一种配置。

    env 盖住库里那个值的时候，`config_source()` 会报 `shadowed: true`，
    状态里也带着 —— 优先级保留，但**不再静默**。
    """
    raw = (os.environ.get("GATEWAY_MODE_TRIP_AFTER") or "").strip()
    if not raw and store is not None:
        raw = (store.meta_get(K_TRIP, "") or "").strip()
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return 3
    return n if n >= 1 else 3


def tick_interval(store=None):
    """两次自动探针之间至少隔几秒。env 优先，其次库，默认 60。

    **0 是合法值**（= 不在请求路径上自动探），与阈值不同：关掉自动探针
    不会让「保护形同虚设」，只是把驱动权交给 cron / 人来打 —— 所以这里不纠正。
    """
    raw = (os.environ.get("GATEWAY_MODE_TICK_SEC") or "").strip()
    if not raw and store is not None:
        raw = (store.meta_get(K_TICK, "") or "").strip()
    try:
        n = float(raw)
    except (TypeError, ValueError):
        return 60.0
    return n if n >= 0 else 60.0


def may_tick(mode, store):
    """请求路径上「该不该派出这一发」的**唯一**判据。

    收成一处是因为它有两个条件，而它们曾经各写一处（`tick()` 与 `tick_async()`
    各抄一行 `needs_tick`）：抄两遍的后果是改一处忘一处，而变异只能抓住
    「两处同时删」——「只删其中一处」会漏过。本仓 §9 记的就是这类账。

    - 节流：`needs_tick`（按时间算，不按请求算）
    - 停摆：`off` 下不拨上游。`off` 的语义是「现在别动」，那探活也算动。
    """
    if mode == "off":
        return False
    return needs_tick(store)


def needs_tick(store, now=None):
    """这次该不该跑自动探针？**只读，不写** —— 写节流位那条路在 `tick()` 里。

    单独提出来是因为两边都要用：请求路径上要「先问一句再决定要不要开线程」，
    而这一问发生在请求线程里，只要它顺手写了库，代价就跟着留在请求上了。
    """
    sec = tick_interval(store)
    if sec <= 0:
        return False
    try:
        last = float(store.meta_get(K_TICKED, "0") or 0)
    except (TypeError, ValueError):
        last = 0.0
    return (time.time() if now is None else now) - last >= sec


def freshness(last, now=None):
    """上一次探针结论**还算不算数**。

    这件事原先没人管：`status()` 会原样报出最后一次探针的 `ok`，而它可能是
    三天前的。于是 `standing` 会在 `auto` 下**永远**报 `true` —— 凭一条早就不成立
    的旧结论。这正是本仓反复踩过的形状：**结论对 ≠ 结论还有效**。

    返回 `{"at", "age", "stale"}`：
        at     探针时间（float，0 = 从没探过）
        age    距现在几秒（None = 从没探过）
        stale  True = 这条结论已经过期，不许拿它说「执行臂现在通」

    **过期只改「现在通不通」的说法，不改「当时降没降」**：那两次连续失败的账
    是真的，瞒着人只会让人在一条已经不可靠的结论上继续做决定。
    """
    at = last.get("at") if isinstance(last, dict) else None
    try:
        at = float(at or 0)
    except (TypeError, ValueError):
        at = 0.0
    if at <= 0:
        return {"at": 0.0, "age": None, "stale": True}
    age = max(0.0, (time.time() if now is None else now) - at)
    return {"at": at, "age": age, "stale": age > PROBE_STALE_SEC}


def _b(v):
    return str(v).strip().lower() in ("1", "true", "yes", "on")


class _ProbeResult(tuple):
    """探针结果的（ok, detail）二元组 + 一个 `kind` 标签。

    刻意做成 `tuple` 子类：注入式探针的老写法 `lambda: (True, "通")` 一行都不用改，
    `ok, detail = probe()` 仍然成立；要 `kind` 的地方用 `_normalize()` 取。
    """

    def __new__(cls, ok, detail, kind="unknown"):
        self = super().__new__(cls, (bool(ok), detail))
        self.kind = kind
        return self


#: 指向「本机」的地址：这类地址建连成功只证明自己的端口有人听，
#: 不证明上游在跑（见 `_default_probe` 第 2 条）。
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "0.0.0.0", "")


def _is_local_host(host):
    h = (host or "").strip("[]").lower()
    if h in _LOCAL_HOSTS:
        return True
    return h.startswith("127.")


def _stamped(reason):
    """给理由打时间锚点。降级理由是给人排障用的，
    「执行臂连续 3 次不可用」不写是什么时候的事，翻审计还得对时区。"""
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    return f"[{ts}] {reason}" if reason else ""


class ModeRuntime:
    """模式的状态机 + 降级回路。一个进程一个实例（持 store 引用）。"""

    def __init__(self, store, probe=None):
        self.store = store
        self._lock = threading.RLock()
        # 独立一把给 `tick()`：节流判定与「探一次」必须是同一段临界区，
        # 否则两个请求同时看到「间隔到了」，两发探针一起拨上游。
        # 不复用 `_lock` 是因为 `probe()` 自己会拿它，RLock 同线程可重入、
        # 跨线程仍会排队，行为不够直白 —— 分开写更清楚。
        self._tick_lock = threading.Lock()
        self._probe = probe or self._default_probe
        # 通知出口（`notify.py`）：降级/恢复时**状态真的变了**才发一条。
        # 机制仍在旁路：`emit()` 吞掉一切异常，通知坏了不影响判定。
        self.notifier = _notify.Notifier(self.store)

    def _notify(self, event, mode_state, detail="", actor="mode"):
        """发通知的**唯一**入口。吞异常是必须的：这里是主路（判定）调旁路（通知），
        方向不能反过来 —— 报警器打不通就让 `auto` 不降级，等于把「报警坏了」
        变成「保护关掉了」。"""
        try:
            return self.notifier.emit(event, mode_state, detail=detail, actor=actor)
        except Exception:  # noqa: BLE001
            return {"sent": False, "skipped": "notify 自身抛错"}

    # ---------------- 状态读写 ----------------
    def get(self):
        """当前模式。**库里的值不合法就回默认**（manual），不静默沿用垃圾值。"""
        raw = (self.store.meta_get(K_MODE, "") or "").strip()
        return raw if raw in MODES else DEFAULT_MODE

    def _set(self, mode, by, reason=""):
        self.store.meta_set(K_MODE, mode)
        self.store.meta_set(K_SET_BY, by)
        self.store.meta_set(K_REASON, reason or "")
        self.store.meta_set(K_AT, str(time.time()))

    def switch(self, mode, actor="operator", reason=""):
        """人主动切模式。**切到 auto 时顺手清失败计数**：否则上一轮的旧账
        会让它一开就掉下来，人会以为「刚开就坏了」。"""
        m = str(mode or "").strip().lower()
        if m not in MODES:
            raise ValueError(f"不认识的模式：{mode}；可选 {'/'.join(MODES)}")
        with self._lock:
            before = self.get()
            self._set(m, actor or "operator", reason)
            if m == "auto":
                self.store.meta_set(K_STREAK, "0")
            self.store.audit(actor or "operator", "mode.switch", m,
                             {"from": before, "to": m, "reason": reason})
        # 通知只在「自动派单这个能力的状态变了」时发，不是每次切模式都发：
        # auto → manual/off 是「有人主动把它关了」，auto ← 其他是「恢复了」。
        # manual ↔ off 之间来回切跟执行臂没关系，不该吵人。
        if before == m:
            pass
        elif m == "auto":
            self._notify("mode.recover", m, detail=reason or "已切回 auto（有人点头）",
                         actor=actor or "operator")
        elif before == "auto":
            self._notify("mode.stop", m, detail=reason or f"已从 auto 主动切到 {m}",
                         actor=actor or "operator")
        return self.status()

    # ---------------- 探针 ----------------
    def _default_probe(self):
        """默认探针：看执行臂（上游 dispatcher / NPC）通不通。

        **这是唯一一处碰外部的地方**，而且只读不阻塞：不在这里调上游业务接口
        （那会把「探针」变成「又一次派单」）。判据按代价从低到高：

            1. 地址配了没（没配 = 没接执行臂，auto 无意义）
            2. **地址是不是指向本机** —— 是的话建连只验了「自己这台机器
               的 loopback/网卡通不通」，验不到「上游在不在跑」
            3. 能不能建连（300ms 超时——探针不该拖慢请求）

        第 2 条是补的一个坑：`GATEWAY_EXEC_ARM=http://127.0.0.1:8090`
        在「上游和网关同机部署」时是对的，但**探针通过就宣称执行臂健康**是错的——
        同机随便一个进程占了 8090 都会让它绿。所以这种情况**照连**（连不上仍然
        算失败，那是有信息量的），但 `detail` 里写明「只能证明本机端口通」，
        并把判据降级成 `kind=local`，看板上不许把它当「上游已验证」。
        """
        raw = (os.environ.get("GATEWAY_EXEC_ARM") or "").strip()
        if not raw:
            return self._result(False, "未接执行臂（GATEWAY_EXEC_ARM 未设置）",
                                "unset")
        try:
            from urllib.parse import urlparse
            u = urlparse(raw)
            host, port = u.hostname, u.port or (443 if u.scheme == "https" else 80)
            if not host:
                return self._result(False, f"执行臂地址不合法：{raw}", "bad_addr")
            local = _is_local_host(host)
            import socket
            try:
                with socket.create_connection((host, port), timeout=0.3):
                    pass
            except Exception as e:  # noqa: BLE001
                # 本机地址也没通 = 执行臂确实没起（这个结论是硬事实，不是误判）
                raise
            if local:
                return self._result(
                    True,
                    f"本机端口通：{host}:{port} —— 只证明「本机这个端口有人听着」，"
                    "**不证明上游在跑**（GATEWAY_EXEC_ARM 指向本机）", "local")
            return self._result(True, f"执行臂可达：{host}:{port}", "remote")
        except Exception as e:  # noqa: BLE001
            return self._result(
                False, f"执行臂不可达：{type(e).__name__}: {e}", "unreachable")

    def _result(self, ok, detail, kind):
        """探针结果统一形状。`kind` 把「没装 / 本机 / 远程 / 连不上」分开——

        四者的修法完全不同：没装去配 env，本机通去换地址，远程通才谈得上健康，
        连不上查上游。只给一个布尔，看板上就只剩「红/绿」两种话可说。
        """
        return _ProbeResult(bool(ok), detail, kind)

    @staticmethod
    def _normalize(r):
        """注入探针的返回值归一成 (ok, detail, kind)。

        允许两种写法：`(ok, detail)`（老写法，kind 记 unknown）和
        `_ProbeResult`（默认探针，带 kind）。**不强制升级假探针** ——
        信号灯里几十处 `lambda: (False, "断了")` 没理由为这个改。
        """
        kind = getattr(r, "kind", "unknown")
        try:
            ok, detail = r
        except (TypeError, ValueError):
            ok, detail = bool(r), str(r)
        return bool(ok), detail, kind

    def tick(self):
        """**自动探针**：按间隔节流地跑一次 `probe()`。

        为什么需要它：`probe()` 只被四个入口驱动，而 `--serve` 那个常驻进程
        才是唯一真去派单的形态。没有 tick 的话，执行臂半夜挂了，`auto` 会一直
        挂着，直到第二天早上有人打开页面 —— 降级回路等于只在「有人来看」时转。

        三件事刻意如此：

        - **节流**（`GATEWAY_MODE_TICK_SEC`，默认 60s）：请求路径上不能每次都拨
          上游，那等于给执行臂加一份按请求量计的负载。
        - **只改模式相关的账，不改请求的结果**：本函数不抛异常——
          探针坏了不该让一次注册失败。
        - **不是定时器**：没有请求就没有 tick。真无人值守仍要配 cron 打
          `/api/v1/mode/probe`（docs/MODE-SWITCH.md §8 记着）。

        返回 `None` 表示这次被节流掉了、被 `off` 停掉了（或存储层出错）；
        否则返回 `probe()` 的结果。

        节流位（`K_TICKED`）**探完才写**，不先占位：探针最长 300ms，
        先占位的话这个窗口里抢跑的请求全被跳过 —— 单进程 `http.server`
        下只是浪费，一旦换成 `ThreadingHTTPServer` 就是「每轮只有一个请求
        驱动得了探针，其余全跳过」。用 `_tick_lock` 保证同一时刻只有一发在探，
        替代那个「先占位」想解决的惊群问题。
        """
        if not may_tick(self.get(), self.store):
            # 没探就不许让旧结论继续冒充现状：标记**什么时候探的**，
            # 让 `status()` 自己算出「这条结论过期了没」。这里不改任何判定
            # 结果，只保证事实不被藏起来。
            return None
        with self._tick_lock:
            # 拿到锁再判一次：排队期间前一个持锁者可能刚探完，这一发就该作废。
            now = time.time()
            if not may_tick(self.get(), self.store):
                return None
            try:
                out = self.probe()
            except Exception as e:  # noqa: BLE001
                # probe 自己已经兜住探针异常，走到这里是存储层的问题。
                # 记一笔就走，**不往请求路径上抛**。
                self.store.meta_set(K_LAST, json.dumps(
                    {"ok": False, "kind": "error", "at": now,
                     "detail": f"tick 自身失败：{type(e).__name__}: {e}"},
                    ensure_ascii=False))
                return None
            # 成功了才记账：探针半路炸掉不该把下一轮节流掉 60 秒。
            self.store.meta_set(K_TICKED, str(now))
            return out

    def tick_async(self):
        """请求路径专用的 `tick()`：**探针在旁路线程里跑，请求线程不等它**。

        为什么必须这样：`--serve` 是单进程 `http.server`，请求线程就是主线程。
        `tick()` 挂在每个请求上，探针最长 300ms（`create_connection` 的超时），
        而且是**同步**的 —— 执行臂一卡，每个请求都白等这一下，本该「降级之后
        照常能用」的 `manual` 反而被一个探测动作拖住，与 Issue #37 的诉求相反。

        三件事别弄反：

        - **节流判定仍在请求线程里做**，而且是纯读（`needs_tick`）：判定代价是一次
          sqlite 查询，不写库也就不会跟旁路线程抢写锁。
        - **节流位由旁路线程探完再写**（`tick()` 内部那一段，`_tick_lock` 保证同一时刻
          只有一发），所以探针那 300ms 里来的请求会被**跳过**而不是排队 ——
          这正是 `_tick_lock` 想要的：不积压，也不重复拨上游。
        - **守护线程**：探针没跑完就退出，最多丢这一发的账（下一发照样会探），
          而进程不必为一个探测动作卡住退出。反过来说，让探针「一定要记完」没有
          它看起来那么值 —— 它只影响「这一次降级早 60 秒还是晚 60 秒落库」。

        返回 `True` 表示这一发真的派出去了（不代表探针已出结果）。

        判据走 `may_tick()`（节流 + `off` 停摆），**不和 `tick()` 各写一份**：
        两处都抄 `needs_tick` 的话，「只删其中一处」的变异谁都抓不住。
        """
        if not may_tick(self.get(), self.store):
            return False

        def _run():
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                pass  # tick 自己已经兜住了，走到这里是线程层面的意外

        threading.Thread(target=_run, name="mode-tick", daemon=True).start()
        return True

    def probe(self, note_only=False):
        """跑一次探针。**只有 auto 模式才记失败账**：

        manual 下探针失败不该攒计数——否则人在 manual 干活，回头一开 auto
        就被历史欠账立刻弹下来（那种「开了就坏」最难解释）。
        """

        with self._lock:
            mode = self.get()
            try:
                ok, detail, kind = self._normalize(self._probe())
            except Exception as e:  # noqa: BLE001
                ok, detail, kind = False, f"探针自身抛错：{type(e).__name__}: {e}", "error"
            self.store.meta_set(K_LAST, json.dumps(
                {"ok": bool(ok), "detail": detail, "kind": kind,
                 "at": time.time(), "mode": mode}, ensure_ascii=False))

            if ok:
                # 成功一次就清零：连续失败才是信号，累计失败不是。
                if self._streak():
                    self.store.meta_set(K_STREAK, "0")
                return {"ok": True, "detail": detail, "kind": kind,
                        "mode": mode, "tripped": False, "streak": 0}

            if mode != "auto" or note_only:
                return {"ok": False, "detail": detail, "kind": kind,
                        "mode": mode, "tripped": False, "streak": self._streak()}

            streak = self._streak() + 1
            self.store.meta_set(K_STREAK, str(streak))
            n = trip_after(self.store)
            if streak < n:
                return {"ok": False, "detail": detail, "kind": kind,
                        "mode": mode, "tripped": False, "streak": streak,
                        "trip_after": n}

            # ---- 到阈值：自动降级 ----
            self._set("manual", "auto-trip", _stamped(
                f"执行臂连续 {streak} 次不可用（阈值 {n}）：{detail}"))
            self.store.meta_set(K_STREAK, "0")
            self.store.audit("auto-trip", "mode.trip", "manual",
                             {"from": "auto", "to": "manual", "streak": streak,
                              "trip_after": n, "detail": detail})
            # 降级的**用处**在于让人知道它降了。审计和看板都要人去翻/开，
            # 所以这一条必须能自己出网（`GATEWAY_NOTIFY_URL`）。
            self._notify("mode.trip", "manual",
                         detail=f"执行臂连续 {streak} 次不可用（阈值 {n}）：{detail}",
                         actor="auto-trip")
            return {"ok": False, "detail": detail, "kind": kind,
                    "mode": "manual", "tripped": True, "streak": streak,
                    "trip_after": n,
                    "reason": f"执行臂连续 {streak} 次不可用"}

    def _streak(self):
        """连续失败计数。**读不出来就当 0**：这个值只在「本来就该降级」的路上用，
        为一个脏值让探针整体抛错，等于把「该降的级」变成「探针坏了」（永不降级）。"""
        try:
            return int(self.store.meta_get(K_STREAK, "0") or 0)
        except (TypeError, ValueError):
            return 0

    # ---------------- 对外视图 ----------------
    def status(self):
        """看板 / 契约共用的一份状态。

        四个字段刻意分开，因为它们**修法不同**：

            mode       现在是什么（auto/manual/off）
            degraded   是不是「掉下来的」（vs 人主动切的）
            healthy    执行臂现在通不通（manual 下也照报，人要知道上游啥情况）
            reason     为什么——没有理由的降级等于没降级

        整份快照在 `_lock` 里读：外面 `probe()` / `tick()` 都会在同一个线程之外
        改这几个键，不锁就会出现「mode 已经是 manual，可 degraded 还是 auto 那轮
        读到的 false」这种自相矛盾的快照。
        """
        with self._lock:
            return self._status()

    def _status(self):
        mode = self.get()
        by = (self.store.meta_get(K_SET_BY, "") or "")
        reason = (self.store.meta_get(K_REASON, "") or "")
        try:
            at = float(self.store.meta_get(K_AT, "0") or 0)
        except (TypeError, ValueError):
            at = 0.0
        last = {}
        try:
            last = json.loads(self.store.meta_get(K_LAST, "{}") or "{}")
        except Exception:  # noqa: BLE001
            last = {}
        fresh = freshness(last)
        # `degraded` = 「这是机器降下来的，且**没有被人确认过**」。
        #
        # 两个坑都在这一行里堵：
        # ① `by == "auto-trip"` 单独是不够的 —— `mode_reset` 不清 `set_by`
        #    也不清 `reason`，于是人确认过了、页面还红着说「自动降级下来的」。
        #    所以 reset 会显式把标记改成 `auto-trip-acked`。
        # ② `mode in DEGRADED` 也不够：降级后又落到 off 的模式不是「刚从 auto
        #    掉下来的」。两个条件都要，且 `by` 必须是**没被 ack 过**的那种。
        degraded = mode in DEGRADED and by == "auto-trip"
        return {
            "mode": mode,
            "modes": list(MODES),
            "default": DEFAULT_MODE,
            "self_contained": list(SELF_CONTAINED),
            "degraded": degraded,
            "set_by": by or "default",
            "reason": reason,
            "at": at,
            # 时间锚点：理由本身带 `[YYYY-mm-dd HH:MM:SS]` 前缀（`_stamped`），
            # 这里再给一个机器可读的绝对时间，页面上不用去猜这是哪天的旧账。
            "reason_at": (time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(at))
                          if at else ""),
            "fail_streak": self._streak(),
            "trip_after": trip_after(self.store),
            "tick_after": tick_interval(self.store),
            # 「这个值是从哪来的」——见 `config_source()`：
            # env 盖住库里那个值时必须说出来，否则「调了不生效」只能靠猜。
            "config_source": config_source(self.store),
            "last_probe": last,
            # 探针结论的新鲜度（见 `freshness()`）。字段名直接叫 `probe_stale`，
            # 是为了让人在页面上**先看到「这条结论过期了」**，而不是先看到
            # 一个 `ok: true`。旧账不标出来，它就会一直冒充现状。
            "probe_stale": fresh["stale"],
            "probe_age": fresh["age"],
            "probe_at": fresh["at"],
            # 「这个模式能不能自己站着」——一句话回答 Issue #37 的核心诉求：
            # 上游不能用的时候，本仓这边还转不转。
            #
            # `auto` 的自持性**只能**由一条不过期的探针结论支撑：`auto` 等于
            # 「把派活的活交给执行臂」，而它是否还活着，除了探针没人知道。
            # 过期还报 true，就是拿旧结论给现状作保。
            "standing": (mode in SELF_CONTAINED
                         or (bool(last.get("ok")) and not fresh["stale"])),
            "note": ("auto 依赖外部执行臂；manual/off 自持，执行臂缺席照常可用。"
                     "降级只降不升：恢复要人点头。"),
            # 通知出口的状态。**不带地址**（连脱敏后的也不带）：
            # 看板要知道的是「降级会不会有人知道」，不是「打哪个 URL」。
            "notify": self.notifier.status(),
        }
