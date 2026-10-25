# Agent 接入网关 · 设计与凭据

> 触发：Issue #32「为了解除耦合，我们应该本项目就有管理页面，然后可以被一套规则
> 批量允许其他 agent 注册进来，并形成触发机制，消息机制等全生命周期，可能相当于
> fastapi 的一套接口对其他 agent 的项目提供出去，并形成手册，让他们对接就行……
> 不耦合 dongjiagoushi，而是可以更多 agent 快速接入……实际上我们是有 500 个左右的 agent 的」。
> 交付物：`admin/gateway/`（8 模块）+ 管理台子页面 + 对接手册 + 示例客户端 + 信号灯。
> 本文只讲**代码机制与凭据**，不重述手册（手册见 `docs/AGENT-ONBOARDING.md`）。

---

## 0. 结论先行

1. **方向落地了**：本仓现在有一个**自治的接入网关**，任何 agent 项目按 HTTP 协议接入，
   **不耦合 `dongjiagoushi`**（`grep` 证明网关零 import 上游，见 §4.1）。
2. **500 个 agent 靠规则批量放行**，不靠改代码：准入规则是**数据**（可 JSON 化、可换），
   `POST /agents/batch` 分批落库，`dry-run` 先预演。
3. **全生命周期闭环**：注册 → 准入（规则）→ 状态机（pending/active/suspended/retired）
   → 订阅 → 触发扇出 → 消息拉取/确认 → 退役清理。**非法跃迁硬拒，事件不假投**。
4. **接口像 FastAPI，但不引第三方依赖**：声明式路由 + 洋葱中间件 + 统一错误形状，
   纯标准库，`python:3.11` 裸镜像直接跑（对齐本仓「能标准库就不加依赖」纪律）。
5. **39 条断言 + 6 发变异全 RED**，见 §5。

---

## 1. 为什么是「网关」而不是「再写一个管理页」

Issue #32 第一条问的是「发任务有没有人接单」；上一轮（PR #33）做了**观测面**（管理台）。
但观测面不解决耦合：agent 要接进来，仍得改上游 `team.yaml` / 代码。

所以这一轮补的是**控制面**：把「接进来」这件事从「改上游源码」变成「调一套接口」。
耦合的物理形态因此从「import 上游模块」降级为「依赖一份 HTTP 协议」——
**协议可以跨语言、跨仓库、跨部署**，这正是「解耦」的落地含义。

---

## 2. 分层（单向依赖，不循环）

```
admin/gateway/
├── __init__.py    包入口（导出 store/rules/handlers/router）
├── __main__.py    CLI（--serve / --register / --trigger / --agents …）
├── store.py       自持 sqlite：agents / subscriptions / messages / audit
├── rules.py       准入规则：声明式谓词 + 裁决 + 限流（批量放行的核心）
├── handlers.py    业务：注册/激活/暂停/退役/订阅/触发/拉取/确认
├── router.py      FastAPI 风格路由表 + 中间件链（纯标准库）
├── api.py         API 装配：19 条路由 + 3 个中间件 + /api/v1 前缀
└── http.py        stdlib http.server 适配（把 router 挂端口）

        console.py ──用途──> admin/subpages/gateway.py ──读──> gateway.store
```

依赖方向：`http → api → router → handlers → {rules, store}`。
`store` 不反向依赖任何业务；`rules` 是纯函数（可单测）。

---

## 3. 四个关键设计取舍

### 3.1 自持存储，不挂上游库

网关有自己的 `.gateway/gateway.sqlite3`，四张表（agents/subscriptions/messages/audit）。
**不写上游任何表**。这是「解耦」的物理形态，也是可移植性的前提——
`cp -r admin/gateway/ /anywhere/` 即可独立部署。

### 3.2 规则即数据，且 fail-closed

`rules.py` 的 `BUILTIN_RULES` 是**可读的数组**，不是散在 `if` 里：

| 规则 | when | then |
|---|---|---|
| `deny-empty` | 缺 name/project/endpoint | 拒 |
| `deny-loopback-forgery` | endpoint 为空 | 拒 |
| `allow-self` | project ∈ dongjiagoushi 系 | active |
| `allow-trusted-prefix` | project 以 `trusted-` 开头 | active |
| `review-external` | （兜底） | pending |

**按数组顺序，第一条命中即定论**——顺序即优先级，比给规则编数字更不容易错。
**没有任何规则命中 = 默认拒绝**（`evaluate()` 末尾返回 `admit: False`）——
这是刻意的 fail-closed：新增一个来源不明的 project，默认进不来。

规则可换成外部 JSON（`GATEWAY_RULES` / `--rules`），对接方可自带策略。

### 3.3 状态机是硬的

`AGENT_STATES` + `_TRANSITIONS` 表，`transition()` 对任何不在表里的跃迁返回
`error`（→ 409），**不改库**。

```
pending  → active | retired
active   → suspended | retired
suspended→ active | retired
retired  → （终态）
```

为什么硬：状态机松了比错了更难查——退役的 agent 还能收消息、被暂停的还能写，
都是静默的错。宁可 409 大声报错。

### 3.4 触发只投 active，且不假投

`trigger()` 的扇出三条件：事件类型匹配（或 `*`）**且** payload 匹配 `match`
**且** agent 状态 `active`。pending/suspended 收不到，会计入 `skipped_inactive`。

设计意图：**「注册成功」不等于「已接入」**。pending 是「待验」，
没验过就投消息 = 假装它接好了。这正是本仓反复警惕的「假绿」在协议层的形态。

---

## 4. 凭据（不采信自述）

### 4.1 零上游耦合（可执行的证明）

```bash
$ grep -rnE "(import|from)\s+(local_agent|dispatcher|collab|entries|data)\b" admin/gateway/ | wc -l
0
```

这条 grep 进了信号灯（第 1 组 1.7）——**耦合回归即转红**，不靠人记。

### 4.2 无第三方依赖（可执行的证明）

```bash
$ grep -rnE "^\s*(import|from)\s+(fastapi|flask|starlette|uvicorn|pydantic|requests)" \
    admin/gateway/ | wc -l
0
```

同样是信号灯第 1 组 1.6。

### 4.3 端到端实跑（不是自述）

用 `router` 直调（不起端口）跑通全链，信号灯输出：

```
2.1 受信项目免审直接 active          ✅
2.2 外部项目进 pending（不假绿）      ✅
2.3 缺字段拒（403 + 规则 id 可溯）    ✅
2.5 无规则命中 = 默认拒绝（fail-closed）✅
3.x 生命周期合法跃迁通过 / retired 再激活 409  ✅
4.1 触发按订阅扇出，只投匹配事件类型   ✅
4.6 pending agent 拉消息被拒（未泄内容）✅
5.x 404 / 405 / 401 / 错误形状统一     ✅
6.1 预演 summary 准确 / 6.2 预演不写库 ✅
6.3 批量落库 8 建 1 拒 / 6.4 幂等重跑  ✅
==== 结果：✅ 39 / ❌ 0 ====
```

HTTP 线也验过（真起端口 + curl）：`/api/v1/meta` 返回 19 个端点、
register 返回凭据、events 扇出、带凭据拉消息 count=1、错凭据被拒。

### 4.4 变异测试（每条断言都得有牙齿）

拆掉关键实现，看信号灯是否转红。**6 发全 RED**：

| 变异 | 拆掉什么 | 结果 |
|---|---|---|
| MUT-1 | 触发不再过滤 active（`if not a:`） | **RED** |
| MUT-2 | 非法跃迁不再硬拒（`if False:`） | **RED** |
| MUT-3 | 中间件不再校验凭据 | **RED** |
| MUT-4 | 无规则命中改为放行（fail-open） | **RED** |
| MUT-5 | 删除 `deny-empty` 规则 | **RED** |
| MUT-6 | 重复注册不再幂等 | **RED** |

变异已回滚，工作树复跑仍 GREEN（39/0）。

---

## 5. 已知边界（不假装没有）

| 缺口 | 现状 | 补法 |
|---|---|---|
| 鉴权强度 | 共享 secret，无签名/时间戳/防重放 | HMAC 签名 + nonce 中间件 |
| TLS | 无 | 前置反向代理 |
| 拨号投递 | `endpoint` 已登记，默认走**拉取**模式 | 投递 worker + 重试退避 |
| 多租户隔离 | `tenant` 字段已留，**未强制跨租户不可见** | scoped query（对齐上游 Governed Shared Memory 教训：GET-by-id 会绕过子租户作用域） |
| 限流 | 规则里 `rate_per_min` 已声明，**未强制** | 令牌桶中间件 |
| 事件契约 | 事件类型未做 schema 校验 | 引入上游 M5 那种 `EVENT_CONTRACT` 式校验 |
| 审计导出 | 只在库/接口 | 需要归档时加 exporter |

这些写进手册 §9，**对接方按现状用，撞墙了知道去哪补**——不藏。

---

## 6. 与既有产物（PR #33 管理台）的关系

管理台（PR #33）与本网关（本 PR）**同一分支递进**，不是两套：

- 管理台 = **观测面**（看上游 / 看本仓状态）；
- 网关 = **控制面**（让别的 agent 接进来）；
- 「接入网关」是管理台下的**一个新子页面**，读网关自己的库。

两个都是本仓自持，都不 import 上游。合并后本仓既是「交付物仓」，
也是「一个能被人和 agent 同时使用的控制台」。

---

## 7. 索引

| 产物 | 位置 |
|---|---|
| 网关包 | `admin/gateway/` |
| API 装配 | `admin/gateway/api.py` |
| 准入规则 | `admin/gateway/rules.py` |
| 自持存储 | `admin/gateway/store.py` |
| 管理台子页面 | `admin/subpages/gateway.py` |
| 对接手册 | `docs/AGENT-ONBOARDING.md` |
| 示例客户端 | `docs/examples/agent_client.py` |
| 信号灯 | `tests/test_agent_gateway.sh` |
| PR | #33（源分支 `feat/admin-console-subpages`） |
