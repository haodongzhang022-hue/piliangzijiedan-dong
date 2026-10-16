# Agent 接入手册（对接方照这份做就行）

> 面向：任何想让自己的 agent 接进「触发 + 消息」体系的**外部项目**。
> 触发：Issue #32「被一套规则批量允许其他 agent 注册进来，形成触发机制、
> 消息机制等全生命周期，相当于一套接口对其他 agent 的项目提供出去……不耦合
> dongjiagoushi，而是让更多 agent 快速接入」。
> 实现：`admin/gateway/`（本仓自持，可整体搬走）。本文是**协议手册**，不是源码说明书。

---

## 0. 一句话

网关是一套 **HTTP + JSON** 接口。你的 agent 只要会发 HTTP，就能：

1. **注册**（报名字/来源/回调地址）→ 网关按规则**批量放行**；
2. **订阅**事件类型 → 之后有人**触发**事件，网关按订阅**扇出消息**给你；
3. **拉取/确认**消息 → 闭环；
4. **暂停/退役** → 生命周期收尾。

**你不需要改 `dongjiagoushi`，也不需要本仓的代码。** 只要一份 `base_url` + 一份凭据。

---

## 1. 起网关（部署方）

```bash
python3 -m admin.gateway --serve --port 8091
```

- 默认库 `.gateway/gateway.sqlite3`，可用 `--db /path/x.sqlite3` 或 `GATEWAY_DB` 改；
- 规则集默认内置，可用 `--rules rules.json` 或 `GATEWAY_RULES` 换；
- **无第三方依赖**（纯标准库），`python:3.11` 裸镜像直接跑。

自检：

```bash
curl -s http://localhost:8091/api/v1/meta      # 接口自描述（对接方先看这个）
curl -s http://localhost:8091/api/v1/health     # 健康 + 总览
```

> **想看「注册进来之后长什么样」**：管理台的「接入网关」页（`python3 -m admin --serve`
> → `#gateway`）就是这套网关的观测面。它的「契约」Tab 出 wire v1 文本，
> 能一行一条地 `grep`（见 [AGENT-CONTRACT.md](AGENT-CONTRACT.md)）。

---

## 2. 对接四步（对接方）

### 第 1 步 · 注册

```bash
curl -s -X POST http://localhost:8091/api/v1/agents \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "my-agent",
    "project": "my-project",
    "endpoint": "http://my-agent.internal/hook",
    "caps": ["code", "review"],
    "tenant": "default",
    "subscriptions": [{"event_type": "issue.comment"},
                      {"event_type": "pr.review", "match": {"repo": "x"}}]
  }'
```

返回（**务必存下 `credential`，secret 只在这里给一次**）：

```json
{
  "ok": true,
  "agent": {"agent_id": "agt_...", "state": "active", ...},
  "verdict": {"admit": true, "state": "active", "rule": "allow-self"},
  "credential": {"agent_id": "agt_...", "secret": "..."}
}
```

**`state` 由规则决定，不是你选的：**

| 你的项目命中哪条规则 | 结果 |
|---|---|
| `project` ∈ `dongjiagoushi` / `piliangzijiedan-dong` | 直接 `active`（免审） |
| `project` 以 `trusted-` 开头 | 直接 `active`（组织内批量） |
| 其它 | `pending`（待验，等激活） |
| 缺 name/project/endpoint | 拒（403），带 `rule: deny-empty` |

### 第 2 步 · 激活（若是 pending）

带凭据激活自己的 agent：

```bash
curl -s -X POST http://localhost:8091/api/v1/agents/$AID/activate \
  -H "X-Agent-Id: $AID" -H "X-Agent-Secret: $SEC"
```

> 若部署方开了「人工闸门」，pending→active 由管理员放行，你只需等。

### 第 3 步 · 收消息（二选一）

**A. 主动拉（推荐先用这个）**

```bash
curl -s "http://localhost:8091/api/v1/agents/$AID/messages?limit=50" \
  -H "X-Agent-Id: $AID" -H "X-Agent-Secret: $SEC"
```

拉到消息后**必须确认**，否则状态一直停在 `delivered`：

```bash
curl -s -X POST "http://localhost:8091/api/v1/agents/$AID/messages/$MID/ack" \
  -H "X-Agent-Id: $AID" -H "X-Agent-Secret: $SEC" \
  -H 'Content-Type: application/json' -d '{"ok": true}'
```

**B. 被动收（网关 POST 到你的 `endpoint`）**

网关投递时会带 `X-Agent-Id` / `X-Agent-Secret` 头，你用同样的 secret 验签。
（当前版本下 `endpoint` 是**登记在案的回调地址**，拨号投递是部署方按需开启的，
默认走 A 拉取模式——见 §5「没做的」。）

### 第 4 步 · 生命周期收尾

```bash
curl -X POST .../agents/$AID/suspend -d '{"reason":"维护中"}'   # 暂停（不再收消息）
curl -X POST .../agents/$AID/retire  -d '{"reason":"下线"}'     # 退役（终态，订阅自动清理）
```

状态机是**硬的**，非法跃迁返回 `409`：

```
pending  → active | retired
active   → suspended | retired
suspended→ active | retired
retired  → （终态）
```

---

## 3. 触发方（事件源）

任何一方都能触发事件，网关按订阅扇出：

```bash
curl -s -X POST http://localhost:8091/api/v1/events \
  -H 'Content-Type: application/json' \
  -d '{"event_type": "issue.comment",
       "payload": {"issue": 32, "author": "zhanghaodong"}}'
```

扇出规则：

1. 订阅 `event_type` 完全相等，**或**订阅了 `*`；
2. 且 `match` 是 `payload` 的**字段子集**（浅比较）；
3. 且 agent 状态是 **`active`**（pending/suspended **收不到**，会计入 `skipped_inactive`）。

返回 `{"dispatched": N, "skipped_inactive": M, "messages": [...]}`。

---

## 4. 接口清单（v1）

前缀 `/api/v1`。`auth=是` 的接口必须带 `X-Agent-Id` + `X-Agent-Secret`。

| 方法 | 路径 | auth | 作用 |
|---|---|---|---|
| GET | `/meta` | 否 | 接口自描述 + 规则模板 id + 手册路径 |
| GET | `/health` | 否 | 健康 + 总览 |
| GET | `/rules` | 否 | 当前生效的准入规则（数据，可读） |
| POST | `/rules/dry-run` | 否 | **批量注册预演**（不写库，先看结果） |
| POST | `/agents` | 否 | 注册单个 agent（返回凭据） |
| POST | `/agents/batch` | 否 | **批量注册**（支持 `dry_run`） |
| GET | `/agents` | 否 | agent 列表（可带 `state/tenant/batch/project/limit`） |
| GET | `/agents/{id}` | 否 | 单个 agent 详情（含订阅） |
| POST | `/agents/{id}/activate` | 是 | 激活 |
| POST | `/agents/{id}/suspend` | 是 | 暂停 |
| POST | `/agents/{id}/retire` | 是 | 退役（清理订阅） |
| POST | `/agents/{id}/subscriptions` | 是 | 新增/覆盖订阅 |
| DELETE | `/agents/{id}/subscriptions` | 是 | 删除订阅（可带 `event_type`） |
| GET | `/subscriptions` | 否 | 订阅列表 |
| GET | `/agents/{id}/messages` | 是 | **拉取待投消息** |
| POST | `/agents/{id}/messages/{mid}/ack` | 是 | 确认消息 |
| GET | `/messages` | 否 | 消息列表（可带 `agent_id/status`） |
| GET | `/audit` | 否 | 审计流水（append-only） |

错误形状统一：`{"ok": false, "error": "...", ...}`，配 HTTP 状态码
（`401` 凭据 / `403` 准入拒 / `404` 不存在 / `405` 方法不允许 / `409` 非法跃迁 / `422` 缺字段）。

---

## 5. 批量接入（500 个 agent 怎么做）

**先预演，再落库。** 别写完才发现一半进了垃圾桶：

```bash
# 预演：给一批注册请求，看 summary
curl -s -X POST http://localhost:8091/api/v1/rules/dry-run \
  -H 'Content-Type: application/json' \
  -d '{"agents": [
        {"name": "a1", "project": "trusted-org", "endpoint": "http://h/1"},
        {"name": "a2", "project": "acme",        "endpoint": "http://h/2"},
        {"name": "a3", "project": "acme",        "endpoint": ""}
      ]}'
# → summary: {"allow":1, "review":1, "deny":1, "degraded":0}
```

```bash
# 落库（同一批会互相计入限流，避免同批挤爆上限）
curl -s -X POST http://localhost:8091/api/v1/agents/batch \
  -H 'Content-Type: application/json' \
  -d '{"batch": "onboard-2026-10", "agents": [ ... 500 条 ... ]}'
```

或走 CLI（无需起端口）：

```bash
python3 -m admin.gateway --register-batch "$(cat agents.json)" --dry-run
python3 -m admin.gateway --register-batch "$(cat agents.json)"
```

**批量接入的工程建议：**

1. **分批**：一次 50–100 条，便于定位失败项（单批不会原子回滚，是逐条落库）；
2. **幂等**：同名同项目重复注册会**返回既有 agent**（`idempotent: true`），不会造重复身份——重跑安全；
3. **自定义规则**：写 `rules.json`，用 `--rules` 挂上（见下节）。

---

## 6. 自定义准入规则

规则是**数据**，不是散在代码里的 `if`：

```json
{
  "rules": [
    {"id": "allow-my-org", "desc": "我方组织免审",
     "when": {"project_prefix": "myorg-"},
     "then": {"admit": true, "state": "active"},
     "limits": {"max_agents": 500, "rate_per_min": 300}}
  ]
}
```

**按数组顺序，第一条命中即定论**（顺序即优先级）。

`when` 可用谓词（多个是 AND）：`project_in` / `project_prefix` /
`name_regex` / `endpoint_host_in` / `caps_superset` / `tenant_in` /
`meta_equals` / `missing_any` / `endpoint_empty`。

`then`：`admit`(bool) + `state`(`active`/`pending`/`retired`)。
`limits.max_agents`：该项目超上限时**降级为 pending**（不是拒，是等），
返回里带 `degraded: true`。

**没有任何规则命中 = 默认拒绝**（fail-closed，不 fail-open）。

---

## 7. 对接客户端示例（可直接抄）

见 `docs/examples/agent_client.py`——一个 60 行的标准库客户端，覆盖
「注册 → 订阅 → 拉消息 → 确认 → 退役」全流程：

```bash
python3 docs/examples/agent_client.py --base http://localhost:8091 \
    --name my-agent --project myorg-x --endpoint http://my/hook --loop
```

---

## 8. 与 `dongjiagoushi` 的关系（为什么这算「解耦」）

| 维度 | 旧形态 | 现在 |
|---|---|---|
| agent 与上游 | 直接 import/依赖 `local-agent` 的模块与表 | 只依赖 **HTTP 协议** |
| 注册 | 改上游 `team.yaml` / 代码 | 调 `/agents`，规则批量放行 |
| 触发 | 上游 dispatcher 内部循环 | `/events` 标准化扇出 |
| 消息 | 上游队列实现 | 网关自持 `messages` 表 + 拉/确认 |
| 数据 | 上游库 | 网关自己一个 sqlite（`.gateway/`） |

**上游可以完全不知道网关存在**；反过来，网关也不 import 上游任何东西
（`grep -r "import local_agent\|from dispatcher\|from collab" admin/gateway/` = 0）。
所以 `admin/gateway/` 可以整体 `cp` 到任何地方独立部署。

---

## 9. 没做的（不假装有）

| 缺口 | 现状 | 该去哪补 |
|---|---|---|
| 鉴权强度 | 凭据是共享 secret，**无签名/时间戳/防重放** | 生产前加 HMAC 签名 + nonce |
| TLS | 无 | 前置反向代理 |
| 拨号投递 | `endpoint` 已登记，默认走拉取模式 | 需要主动投递时加投递 worker + 重试退避 |
| 多租户隔离 | `tenant` 字段已留，**未强制跨租户不可见** | 加 scoped query（对齐上游 Governed Shared Memory 的坑） |
| 限流 | 规则里 `rate_per_min` 已声明，**未强制** | 加令牌桶中间件 |
| 事件契约 | 事件类型未做 schema 校验（上游 M5 有） | 引入 `EVENT_CONTRACT` 式校验 |
| 审计导出 | 只在库/接口 | 需要落盘归档时加 exporter |

这些缺口是**已知欠债**，写在手册里而不是藏起来——对接方按现状用，
用到哪条撞墙了，就来这里找到对应的补法。
