# 接单池（work pool）：外部调度方领活的协议与边界

> 面向：**游戏**（或任何本地调度器 / 中控 / NPC 编排器）想让自己的 NPC 领活。
> 触发：Issue #45 ——「这部分功能做一个适配，让他能调度、能纳入游戏里编排 AI；
> 分清哪些是当前接单功能要完善的，哪些是适合游戏内开发的」。
> 实现：`admin/gateway/`（本仓自持）。本文是**分界书 + 协议手册**，不是源码说明。

---

## 0. 一句话先把界线画清

| | 谁做 | 在哪 |
|---|---|---|
| **谁有活 / 谁能领 / 领到了没 / 干完没 / 占着不干活怎么办** | 本仓（网关） | `admin/gateway/` |
| **NPC 长什么样 / 走哪条路 / 播什么动画 / 玩家看到什么** | 游戏 | 你的工程里 |
| **NPC 拿到活之后具体怎么做**（AI 编排、工具调用、对话） | 游戏（可调本仓 NPC 能力） | 你的工程里 |

一句话：**网关管「活的账」，游戏管「人和画面」。**
账本放游戏里迟早要重写（并发、租约、审计、幂等这些和渲染无关的事会互相拖累）；
画面放网关里则永远做不好（它不是游戏引擎）。

---

## 1. 接线图

```
   游戏主循环 / NPC tick
        │
        │ ① POST /api/v1/work/claim        （带自己的 ak_；一次一张）
        ▼
   本仓网关  .gateway/gateway.sqlite3
        │  原子领取（一条带守卫的 UPDATE）→ 租约 → 审计
        │
        │ ② 返回 work{work_id,title,payload,priority,lease_until}
        ▼
   游戏：把活派给某个 NPC，NPC 干活（AI 编排在你那边）
        │
        ├─ ③ POST /api/v1/work/{id}/renew    （活比租约长：续租）
        └─ ④ POST /api/v1/work/{id}/finish   （回传 ok/failed + result）
```

另一头（谁放活）：

```
   玩家面板 / 一句话指令 / 你的任务系统
        │ POST /api/v1/work {title, priority, handoff}
        ▼
   池子（按 priority 降序排队）
```

**事件是旁路**：建单/领单/结单都会发 `work.created` / `work.claimed` /
`work.done` / `work.failed` 事件，订阅了就能收到（`POST /agents/{id}/subscriptions`）。
但**别把事件当唯一真相** —— 它可能因为模式、限流、订阅不匹配而收不到；
要判断「现在有什么活」请以 `GET /api/v1/work` 为准（事件是通知，查询是事实）。

---

## 2. 三个硬约束（这就是「双主防护」的代码形态）

### ① 原子性：一张单**不可能**被两个人拿到

领单不是「先查再写」，而是**一条带状态守卫的 UPDATE**：

```sql
UPDATE work_items SET state='claimed', claimed_by=?, lease_until=?
 WHERE work_id=? AND state='queued'      -- ← 守卫在这
```

判据是 `rowcount == 1`，不是「我以为」。撞上了就换下一张，**绝不覆盖**。
外层再套 `BEGIN IMMEDIATE` 让并发写者在事务边界排队。

为什么非要这样：先查后写（TOCTOU）在并发下必然重复，锁只能把窗口压窄。
信号灯 9.1 会把守卫拆掉重跑一遍并发 —— 拆掉后立刻撞出几十次重复领取，
说明这条断言真的在断言（不是「写了行注释就算防住了」）。

**回账侧同一条约束**：`finish` / `renew` 的 UPDATE 在 `force=False` 时也带
`AND claimed_by=?`。只判 `state='claimed'` 是不够的 —— `get_work()` 判过持有人之后、
这条 UPDATE 之前，单子可能被租约回收再被别人领走，此时状态**仍是** `claimed`，
只是持有人换了；只判状态的守卫会照样 `rowcount=1`，把别人手上的单结掉。
判据同样是 `rowcount`，不是「我刚刚查过」。

### ② 默认不抢人的单：`handoff`

- 建单默认 `handoff=false` = **人的单**；
- `handoff=true` 才是「显式托管给 AI」；
- 领单默认 `only_handoff=true` = 只碰托管的单；
- 要碰人的单必须显式传 `only_handoff=false` —— 那一下是**人的决定**，
  而且审计里看得出来。

托管随时可收：`POST /api/v1/work/{id}/handoff {"handoff": false}`。

### ③ 不瞬发：一次调用只领一张

网关**不替你定速**。`claim` 一次最多返回一张，没有「一建就推」「内部连领 N 张」。
节拍在调用方（游戏主循环的 tick / NPC 的思考间隔）。

这条看着像限制，实际是接口该有的样子：**节拍是游戏的手感参数**，
不该被塞进一个跨项目的服务里（10 人的小游戏和 500 个 NPC 的项目，
想要的节拍差两个数量级）。

---

## 3. 租约：占坑不干活要能自动回池

领单 = 「我先拿着」。拿着的人可能崩了、断线了、被限流卡住了。
没有回收，一张单会被一个**已经不存在的人**永久锁死 ——
池子看起来有活、实际谁都不干，这是最难查的一类停摆。

规则：

- `lease_sec`（默认 300，上限 86400）到期即回收，单子回 `queued`；
- **回收有次数上限**（`attempts >= max_attempts`，默认 3，判 `failed`）—— 不无限转，
  否则「有问题的单」会伪装成「在排队」；
- 干得比租约长 → **必须续租**（`/renew`）。不续就是「我把活让出去了」，
  别人领走之后你还在干，两边都在花钱。

回收由 `POST /api/v1/work/reclaim` 显式触发，`claim` 也会顺手回收一次
（不额外付钱：那是一次 SQL）。**没有后台定时器** —— 本仓是单进程标准库，
加定时器会让「同一套逻辑在两种入口下行为不同」，那比不做更糟。

---

## 4. 接口（v1）

| 方法 | 路径 | 要谁的钥匙 | 干嘛 |
|---|---|---|---|
| POST | `/api/v1/work` | operator | 建单（`title`/`priority`/`payload`/`handoff`/`project`/`tags`） |
| GET | `/api/v1/work` | operator | 队列（按 priority 降序、同优先级按创建序） |
| GET | `/api/v1/work/stats` | operator | 积压/在做/托管存量 |
| GET | `/api/v1/work/{id}` | operator | 单张详情 |
| POST | `/api/v1/work/claim` | **agent** | 领一张（原子 / 默认只领托管单 / 一次一张） |
| POST | `/api/v1/work/{id}/renew` | agent（持有人） | 续租 |
| POST | `/api/v1/work/{id}/finish` | agent（持有人） | 结单（`ok`/`result`/`fail_reason`） |
| POST | `/api/v1/work/{id}/handoff` | operator | 托管 / 收回托管 |
| POST | `/api/v1/work/{id}/cancel` | operator | 取消（终态） |
| POST | `/api/v1/work/reclaim` | operator | 回收租约到期的单 |

参数错误是 **422 + `field`**，不是 500：`priority_min` / `lease_sec` / `priority`
这类数字字段传了非整数，会被解析成 `GatewayError(code=422, field=...)`，
调用方看到的是「你哪个参数写错了」，不是一个需要拿去查 bug 的 `error_id`。

**为什么领单要 agent 身份、不要 operator 代领**：
租约、回收、审计全都按「**谁拿着**」算账。operator 代表治理方，不代表某个干活的人；
代领的回单一多，「这张单到底是谁做的」就查不出来了。
（本地排查可以用 CLI `--work-claim <agent_id>`，那条路**必须点名**是谁在领。）

**两把钥匙都带的常见形态**：一个常驻客户端往往同时持有 operator 钥匙（建单、看池）
和自己的 `ak_`（领活）。认证层按「最高权限优先」只认 operator，于是这条**合法**的
领单会被判成「operator 代领」→ 403。所以规则是：

- 带了**验得过**的 `X-Agent-Id` + `X-Agent-Secret` → 按那个 agent 记账（`claimed_by` 是它）；
- 只带 operator → 403（代领的口子不开）；
- operator + **验不过**的 agent 凭据 → 403（不许蒙）。

这条 403 在 `claim` / `renew` / `finish` 三条路上**口径一致**。
尤其是结单：把它静默当成「治理面代结」会让一把错凭据在 `claim` 吃 403、
在 `finish` 吃 200，而且审计里记成 `force: true` ——
「认不出的身份」被写成了「operator 按的确认键」。认不出就明说认不出。

要按治理面操作，就**不要**带 `X-Agent-Id` / `X-Agent-Secret`。

这不是「降级」，也不是「代领」——他手里确实有那把钥匙。审计里 `actor` 会是
`agent:<id>`，不是 `operator`，所以「谁做的」查得出来。

---

## 5. 游戏侧要写的代码（约 40 行）

只有一个循环，别把它写复杂：

```python
def npc_tick(cli, npc):
    """游戏主循环里每拍调一次。返回这一拍派的活（没有就 None）。"""
    out = cli.claim(lease_sec=120)          # 一次一张，节拍由你定
    if not out.get("work"):
        return None                          # 没活：正常，不是错误
    job = out["work"]
    npc.assign(job)                          # ← 你的游戏：动画/寻路/对话
    try:
        npc.do(job["payload"])               # ← 你的游戏：真正干这件事
        cli.finish(job["work_id"], ok=True, result="done")
    except Exception as e:
        cli.finish(job["work_id"], ok=False, fail_reason=str(e)[:200])
    return job
```

要区分的两种「没领到」：

- `reason: "empty"` → 池子空。收工。
- `reason: "contended"` → 这张被别人先拿了。**接着试**，别当收工
  （把争抢当没活，会让整条流水线在高峰期自己降速）。

活比租约长就在循环里 `cli.renew(job_id)` 续一下；不用另起线程，
续租一次是一次 HTTP，放在你处理进度的地方顺手做就行。

---

## 6. 「游戏内 AI 协作」怎么接

网关只管派活，**不规定 NPC 怎么想**。两条现成的路子：

1. **NPC 自己就是一个 agent**：注册一个（`POST /api/v1/agents`），
   拿 `ak_` 来领单 —— 账天然按 NPC 记（谁领的、谁结的、谁占坑了）。
2. **一个「调度器」当一个 agent，NPC 是它内部的线程/协程**：
   领单集中在调度器，NPC 之间怎么分工留在游戏里。
   适合 NPC 数量大、你不想一个 NPC 一个凭据的场景。

两条可以混：调度器当 agent 领单，再把活分给具体的 NPC 实体。

**玩家放活**：`POST /api/v1/work` 要 operator 钥匙 ——
别把 operator 钥匙塞进游戏客户端。正确形态是游戏服务端持有它，
客户端调你自己的服务端，你的服务端再去建单。

**事件订阅**（可选）：想让游戏一有活就知道（而不是等下一拍），
让调度器 agent 订阅 `work.created` 并 `pull`。收到事件后**仍然要 claim**
—— 事件只是通知，领单还是要走原子那条路（否则两个订阅者会一起冲）。

---

## 7. 分配：谁做什么（可直接照着分）

### 本仓（已完成，`bcffaac` 之后这一轮补齐）

- [x] 工单池存储 + 状态机（`queued/claimed/done/failed/cancelled`）
- [x] **原子领取**（带守卫 UPDATE + `BEGIN IMMEDIATE`，信号灯并发真打验证）
- [x] 优先级降序 + 同优先级按创建序（顺序 = 调度）
- [x] `handoff` 托管开关 + **默认只领托管单**
- [x] 租约 + 续租 + 到期回收 + 超次数判 failed
- [x] 结单归属（只有持有人能结；治理面代结带 `force` 留痕）
- [x] 事件回流 `work.created/claimed/done/failed`（只发脱敏投影）
- [x] 身份分级（建单/读池 operator，领/结 agent；operator 不能代领）
- [x] `off` 模式一致（不领新单，但手上的活照旧能结）
- [x] CLI（`--work-create/--work/--work-claim/--work-finish/--work-reclaim`）
- [x] 管理台「接单池」页（谁先干、谁在干、谁能抢）
- [x] 信号灯 `tests/test_work_pool.sh`（39 条 + 3 条变异验证）

### 游戏侧（要你那边做，本仓不碰）

- [ ] **NPC 实体与表现**：谁去干、怎么走过去、播什么动画、玩家看到什么
- [ ] **AI 编排**：拿到 `payload` 之后怎么拆解、调哪些工具、说什么话
- [ ] **节拍参数**：几秒一拍、一台机器同时几个 NPC 干活（这是手感，不是协议）
- [ ] **凭据保管**：`ak_` / `gk_` 存哪（别进客户端包、别进日志）
- [ ] **建单入口**：玩家的「派活」按钮 / 一句话拆单，经你服务端转成 `POST /work`
- [ ] **进度显示**：`claimed` 的单在 UI 上怎么表现（本仓只管账，不管界面）
- [ ] **失败重试策略**：`failed` 的单是重派、改参数、还是丢弃 —— 策略在你这
- [ ] **多游戏/多服隔离**：用 `project` 字段区分，或一个服一个网关实例

### 两边要对齐的（一次说清，之后不用再谈）

- `payload` 的**字段约定**：网关当不透明 JSON 存，语义归你。建议带
  `{"kind": "...", "params": {...}}`，`kind` 用你在游戏里认得的动词。
- `priority` 的**数值意义**：建议 0–100，越大越先。网关只做降序排序，
  不给数值赋予别的含义。
- `result` 的**格式**：现在是截断到 2000 字符的自由文本。要结构化就自己约定
  JSON 字符串 —— 网关不解析它（解析了就成了「网关懂业务」，那是耦合）。

---

## 8. 不做的（不假装有）

- **不排「谁该干哪张」**：网关只按 priority 出队，不做技能匹配、负载均衡、
  亲和性调度。要这些，在你的调度器里做（它知道 NPC 的状态，网关不知道）。
- **不存大块产物**：`result` 是摘要（<2000 字符）。产物放你的存储，回传一个引用。
- **不做定时推进**：没有「到点自动派」的后台线程。要定时，用系统的 cron 打
  `POST /work`，或用游戏主循环自己发。
- **不做跨网关同步**：一个网关一个库。多服部署就是多个库，别指望它自己合。
- **不做 payload 校验**：网关不解析 `payload` 的语义，也不校验它。
  「这个活参数对不对」是你的语言、你的规则。
