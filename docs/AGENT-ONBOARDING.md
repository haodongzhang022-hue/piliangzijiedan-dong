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

## 0.5 先设两把钥匙（**不设就等于没加固**）

网关和本仓管理台现在都有鉴权（Issue #34）。两把钥匙都是 env：

```bash
export GATEWAY_OPERATOR_TOKEN="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"
export GATEWAY_MASTER_KEY="$(python3 -c 'import secrets;print(secrets.token_hex(16))')"  # 可选
```

| 钥匙 | 给谁 | 能做什么 | env |
|---|---|---|---|
| **operator 令牌** | 治理方（你 / 部署方 / 管理台） | 注册、读全景、触发事件、看审计、轮换吊销 | `GATEWAY_OPERATOR_TOKEN` |
| **master key** | 运维脚本（可不设） | 同上（受信操作） | `GATEWAY_MASTER_KEY` |
| **agent 凭据** | 每个接入方 | 只能动自己：生命周期、订阅、自己的消息 | 注册时签发（`ak_`） |
| **签名密钥** | 终端 / CI（要签名的调用方） | **证明请求是你刚发的**（不可重放） | `GATEWAY_OPERATOR_SIGNING_KEY` / 注册时签发的 `gk_` |

**不设会怎样**：会落到一个**可预测的内置默认值**（`op_local_dev_token`）。
这不是「能用就行」——任何读到本仓源码的人都能调治理面。
所以网关会**自己招认**这件事：

```bash
curl -s localhost:8091/api/v1/health | grep operator_token_default
# → true  ← 看到 true 就别对外开
curl -s localhost:8091/api/v1/security -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN"
```

> 为什么默认值不随机：随机的默认值一旦没设，连本机调试都会被锁在门外；
> 而可预测的默认值能**被断言**——「没换 = 没加固」这条进了信号灯（网关组 8.2）。

---

## 1. 起网关（部署方）

```bash
export GATEWAY_OPERATOR_TOKEN=...      # 见 §0.5
python3 -m admin.gateway --serve --port 8091
```

- 默认库 `.gateway/gateway.sqlite3`，可用 `--db /path/x.sqlite3` 或 `GATEWAY_DB` 改；
- 规则集默认内置，可用 `--rules rules.json` 或 `GATEWAY_RULES` 换；
- **无第三方依赖**（纯标准库），`python:3.11` 裸镜像直接跑。

自检：

```bash
curl -s http://localhost:8091/api/v1/meta      # 接口自描述（匿名可读，不含运行态）
curl -s http://localhost:8091/api/v1/health     # 健康 + 规模 + 「是否还在用默认令牌」
curl -s http://localhost:8091/api/v1/agents \
  -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN"   # 注册表全景（要 operator）
```

> **想看「注册进来之后长什么样」**：管理台的「接入网关」页（`python3 -m admin --serve`
> → `#gateway`）就是这套网关的观测面。它的「契约」Tab 出 wire v1 文本，
> 能一行一条地 `grep`（见 [AGENT-CONTRACT.md](AGENT-CONTRACT.md)）。

---

## 2. 对接四步（对接方）

### 第 1 步 · 注册

```bash
curl -s -X POST http://localhost:8091/api/v1/agents \
  -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN" \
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

> **注册要 operator 令牌**（Issue #34 起）。注册是把身份写进注册表，等于发钥匙——
> 这个动作不能匿名做。你要做的只是「把凭据交给对接方」，那一步由治理方做。

返回（**务必存下 `credential`，secret 只在这里给一次**）：

```json
{
  "ok": true,
  "agent": {"agent_id": "agt_...", "state": "active", ...},
  "verdict": {"admit": true, "state": "active", "rule": "allow-self"},
  "credential": {"agent_id": "agt_...", "secret": "ak_...", "secret_fp": "ak_1a2b3c4d",
                 "note": "明文只此一次；库里存的是哈希"}
}
```

注意 `agent` 那一栏**不带明文**（`secret` / `signing_key` 都不在里面）——
它是「注册结果」，会进日志、看板、被贴进 issue。明文只在 `credential` 这一栏出现一次。
这是有意的：**报告**和**交付**是两份数据，混成一个数组等于逼每个调用方自己记得删字段。

CLI 上同理：`--register` 默认**不打印**明文，最后多一行
`secrets_withheld` 告诉你「没给你，要就给 `--reveal-secrets`」。
要交付给别人时加那个开关，它会落一条 `cli.secret.reveal` 审计 ——
因为终端里的东西会进 shell 历史、`tee` 出来的文件、CI 日志。

```bash
python3 -m admin.gateway --register '{"name":"a1","project":"dongjiagoushi","endpoint":"http://h/1"}'
# → credential.secret 是 ***redacted***，另有一行 secrets_withheld
python3 -m admin.gateway --register '...' --reveal-secrets
# → 真给明文，并落一条 cli.secret.reveal 审计
```

**同名重复注册是幂等的，且不重发凭据**（`credential: null`）。要新密钥就显式轮换：

```bash
curl -s -X POST .../api/v1/agents/$AID/rotate -H "X-Operator-Token: $OP"
# 失窃时：先吊销（旧密钥当场作废），再轮换
curl -s -X POST .../api/v1/agents/$AID/revoke -H "X-Operator-Token: $OP" \
  -H 'Content-Type: application/json' -d '{"reason": "secret leaked"}'
```

**`state` 由规则决定，不是你选的：**

| 你的项目命中哪条规则 | 结果 |
|---|---|
| `project` ∈ `dongjiagoushi` / `piliangzijiedan-dong` | 直接 `active`（免审） |
| `project` 以 `trusted-` 开头 | 直接 `active`（组织内批量） |
| 其它 | `pending`（待验，等激活） |
| 缺 name/project/endpoint | 拒（403），带 `rule: deny-empty` |
| `endpoint` 是内网/回环/元数据地址 | 拒（**422**），带 `reason`（见下） |

**`endpoint` 有闸门**：只收 `http`/`https`，且不得指向回环、私有段、链路本地、
云元数据地址。拒的时候给的是**理由码**，不是散文 —— 照着改就行：

| `reason` | 你要改什么 |
|---|---|
| `scheme` | 换成 `http` 或 `https`（`file://` `gopher://` 一律不收） |
| `no_host` | 地址里没主机名，或写成了空串 |
| `bad_port` | 端口不是数字 / 越界（1–65535） |
| `metadata_host` | 云元数据主机名及其别名 / 子域（`metadata` `www.metadata` `documentation` `documentation.help` `instance-data` …，含尾点写法 `metadata.`） |
| `loopback_host` | `localhost` 及其子域 |
| `private_ip` | 字面量 IP 属内网 / 回环 / 保留段（`10.` `192.168.` `127.` `169.254.` `::1` …） |

本机/内网调试确实要用内网地址时，**由部署方**开 `GATEWAY_ALLOW_PRIVATE_ENDPOINT=1`。
开关状态在 `/api/v1/security` 的 `ssrf.allow_private` —— 别自己猜它开没开。
批量接入时 `POST /rules/dry-run` 已经计入这道闸门，预演说 allow 的，真写就是 allow。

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

**触发要 operator 令牌**（Issue #34 起）。原来「任何一方都能触发」是个真缺陷：
一次匿名 POST 就能向全体 active agent 扇出任意事件——`payload` 也会原样进别人的队列。
伪造一条 `pr.review`／`issue.comment` 足以让 500 个 agent 一起动。事件源是**受信方**，
不是公开入口。

```bash
curl -s -X POST http://localhost:8091/api/v1/events \
  -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN" \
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

前缀 `/api/v1`。每个接口都声明了 `level`（**要谁的钥匙**），自描述里也带
（`GET /api/v1/meta` 的 `endpoints[].level`）——对接方不用翻文档就知道该找谁要钥匙。

| 方法 | 路径 | level | 作用 |
|---|---|---|---|
| GET | `/meta` | `anonymous` | 接口自描述（**不含运行态**） |
| GET | `/health` | `anonymous` | 健康 + 规模 + 「是否还在用默认令牌」 |
| GET | `/rules` | `operator` | 当前生效的准入规则（谁被免审 / 谁要人工） |
| POST | `/rules/dry-run` | `operator` | **批量注册预演**（不写库；会暴露注册表规模） |
| GET | `/agents` | `operator` | agent 列表（注册表全景） |
| GET | `/agents/{id}` | `operator_or_self` | 单个 agent 详情（含订阅） |
| GET | `/subscriptions` | `operator` | 订阅列表 |
| GET | `/messages` | `operator` | 消息列表（**含他人消息体** → 治理面） |
| GET | `/audit` | `operator` | 审计流水（append-only，含被拒记录） |
| GET | `/security` | `operator` | 安全态势（凭据存储 / 令牌是否默认 / 限流额度） |
| POST | `/agents` | `operator` | 注册单个 agent（返回凭据） |
| POST | `/agents/batch` | `operator` | **批量注册**（支持 `dry_run`） |
| POST | `/events` | `operator` | **触发事件**（事件源，不能匿名伪造扇出） |
| POST | `/agents/{id}/rotate` | `operator` | 轮换凭据（旧密钥当场失效） |
| POST | `/agents/{id}/revoke` | `operator` | 吊销凭据（不删身份） |
| POST | `/agents/{id}/activate` | `agent_or_operator` | 激活 |
| POST | `/agents/{id}/suspend` | `agent_or_operator` | 暂停 |
| POST | `/agents/{id}/retire` | `agent_or_operator` | 退役（清理订阅） |
| PUT | `/agents/{id}/subscriptions` | `agent_or_operator` | 新增/覆盖订阅（**PUT，不是 POST**） |
| DELETE | `/agents/{id}/subscriptions` | `agent_or_operator` | 删除订阅 |
| GET | `/agents/{id}/messages` | `agent_or_operator` | **拉取自己的待投消息** |
| POST | `/agents/{id}/messages/{mid}/ack` | `agent_or_operator` | 确认消息 |
| POST | `/work` | `operator` | 建单（`title`/`priority`/`payload`/`handoff`/`lease_sec`/`max_attempts`） |
| GET | `/work` | `operator` | 工单目录（priority 降序；`state`/`handoff`/`holder`/`project`/`limit`；**不含 payload**）+ 真实路由名 |
| GET | `/work/stats` | `operator` | 接单池概况（积压 / 在做 / 托管存量） |
| GET | `/work/{id}` | `operator` | 单张工单（payload 默认不给；`?include=payload` 才给且落审计） |
| POST | `/work/claim` | `agent_or_operator`（**但要 agent 身份**） | 领一张（原子；默认只领托管单） |
| POST | `/work/{id}/renew` | `agent_or_operator` | 续租（干得比租约长必须续） |
| POST | `/work/{id}/finish` | `agent_or_operator` | 结单（只有持有人能结） |
| POST | `/work/{id}/handoff` | `operator` | 托管 / 收回托管 |
| POST | `/work/{id}/cancel` | `operator` | 取消（终态） |

**路由名以这张表与 `GET /api/v1/meta` 为准，不以任何一页文档的散文为准。**
本仓真出过一次「文档写的名字路由不存在」：订阅读写成 `POST /agents/{id}/subscriptions`
（实际是 **PUT**），改托管写成再 POST 一次 `/work`（实际是 `/work/{id}/handoff`）。
照文档写会撞 405 或把「改单」当成「建单」—— 而且两种都不报错到该报的地方。
现在有两条兜底：`GET /work` 的返回里带 `docs` 段（把真实名字列出来），
以及一条信号灯（`tests/test_work_pool.sh` 10.1）检查**每一条注册的路由都能撞到自己**
（同名路由遮蔽会让新路由永远不被命中，而 `--endpoints` 里它照样列得出来）。
| POST | `/work/reclaim` | `operator` | 回收租约到期的单 |

工单池的协议细节、三条硬约束、以及**游戏侧该写什么**，见
[WORK-POOL.md](WORK-POOL.md)。一句话：网关管「活的账」，游戏管「人和画面」。

`level` 的含义：

- `anonymous` 谁都能调（**只剩自描述与健康**）；
- `operator` 要 `X-Operator-Token`（`GATEWAY_MASTER_KEY` 也可代）；
- `agent_or_operator` / `operator_or_self` **两把钥匙都能进，但 agent 只能动自己**：
  拿自己的凭据动别人的 agent → `403`（`need` 字段告诉你这条路要什么身份）。

**只读不等于公开**：注册表、订阅、消息体、审计全是「谁在这个系统里、在聊什么」的地图，
所以它们都要 `operator`。`GET /agents` 曾经是 `auth=False`，那是 Issue #34 修掉的最直接一处。

错误形状统一：`{"ok": false, "error": "...", ...}`，配 HTTP 状态码
（`401` 没钥匙/钥匙不对 / `403` 越权或准入拒 / `404` 不存在 / `405` 方法不允许 /
`409` 非法跃迁 / `422` 缺字段 / `429` 超额度）。

写路径会回 `X-RateLimit-Limit` / `X-RateLimit-Remaining` / `X-RateLimit-Kind`；
被限流时回 `429` + `Retry-After`（秒）。默认额度：
operator 600/分、agent 读 120/分 写 60/分、匿名只能读 60/分。

---

## 5. 批量接入（500 个 agent 怎么做）

**先预演，再落库。** 别写完才发现一半进了垃圾桶：

```bash
# 预演：给一批注册请求，看 summary（要 operator 令牌）
curl -s -X POST http://localhost:8091/api/v1/rules/dry-run \
  -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"agents": [
        {"name": "a1", "project": "trusted-org", "endpoint": "http://h/1"},
        {"name": "a2", "project": "acme",        "endpoint": "http://h/2"},
        {"name": "a3", "project": "acme",        "endpoint": ""}
      ]}'
# → summary: {"allow":1, "review":1, "deny":1, "degraded":0}
# → plan.rules: ["allow-trusted-org", "review-new-project", "deny-empty"]   ← 按哪几条规则算的
```

`plan.rules` 是这次预演实际套用的规则清单。同一个请求换个规则集结论就会变，
没有这一项，报告就复现不了（也就没法跟 operator 对上「为什么我这条是 review」）。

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
2. **幂等**：同名重复注册会**返回既有 agent**（`idempotent: true`），不会造重复身份——重跑安全。
   批量里幂等命中的条目落在 **`rejected`**（`rule: idempotent`），**不进** `created`：
   `created` 只数本批真新建的，否则「created: 1」既不在本批次里、也没有新凭据，对不上账；
   也不会顺手改写既有人的 `batch` —— 重放不该把已完成批次的身份挖到新批；
3. **凭据在哪拿**：批量响应的 `created` 是**报告**（不含明文），明文在并行的
   `credentials` 数组里，按 `agent_id` 对。拆开是因为 `created` 会被贴进日志、
   看板、issue —— 报告不该顺手带出 500 把钥匙；
4. **自定义规则**：写 `rules.json`，用 `--rules` 挂上（见下节）。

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
`limits.max_agents`：注册表超上限时**降级为 pending**（不是拒，是等），
返回里带 `degraded: true`。

**计数口径与幂等键一致**：一个 `(project, name)` 是一个名额。
同名**换 project** 是另一个身份，照占名额；而**重跑同一批**（同名同 project）
不占新名额 —— 它不会让注册表变大，所以上限对它没有意义。
两处口径不一致过一次：幂等按全局 `name` 判、上限按 `project` 数人头，
于是重放会先被上限判成 `degraded`、再被幂等报成 `idempotent`，
报告里两句话同时出现，而实际什么都没发生。

**没有任何规则命中 = 默认拒绝**（fail-closed，不 fail-open）。

---

## 6.5 鉴权与密钥（Issue #34 补全的那部分）

这一节是 §0.5 的展开。三条硬口径：

1. **注册 / 触发 / 读全景 = operator**。它们是「发钥匙」「伪造扇出」「看地图」，
   不是接入方日常要做的动作。
2. **agent 只能动自己**。拿自己的凭据去停别人的 agent → `403`，
   `need` 字段告诉你那条路要什么身份。
3. **明文只发一次**。库里存的是 `salt$sha256`；要新密钥走 `rotate`。
   同名重复注册是幂等的，且**不会**重发凭据。

明文会从哪些出口出去，一句话说完（细节见 `docs/SECURITY.md` §5.8）：

| 出口 | 有没有明文 |
|---|---|
| 注册 / 轮换响应的 `credential` | **有**（只此一次） |
| 批量响应的 `credentials` | **有**（与 `created` 分开：报告进日志，交付不进） |
| 详情 / 列表 / 幂等重注册 | 没有（只有 `has_secret` + 指纹） |
| CLI `--register` / `--rotate` | 没有（要 `--reveal-secrets`，且落审计） |
| 审计流水 | 从不（append-only，删不掉，所以更不能带钥匙） |
| 500 响应 | 没有（只给 `error_id`，原文进审计） |

```bash
# 注册（operator）→ 拿到 credential（明文只此一次）
# 激活（agent 自己，或 operator）
curl -s -X POST .../api/v1/agents/$AID/activate \
  -H "X-Agent-Id: $AID" -H "X-Agent-Secret: $SEC"

# 读自己的详情（agent 自己）；读别人的 → 403
curl -s .../api/v1/agents/$AID -H "X-Agent-Id: $AID" -H "X-Agent-Secret: $SEC"

# 轮换 / 吊销（operator）
curl -s -X POST .../api/v1/agents/$AID/rotate -H "X-Operator-Token: $OP"
curl -s -X POST .../api/v1/agents/$AID/revoke -H "X-Operator-Token: $OP" \
  -H 'Content-Type: application/json' -d '{"reason": "leaked"}'
```

完整设计取舍与剩余缺口见 [SECURITY.md](SECURITY.md)。

---

## 6.6 请求签名与防重放（第二道）

上面那节解决的是「**有没有钥匙**」。这一节解决的是「**钥匙不上链路 + 请求不可重放**」：

| 问题 | 症状 | 签名怎么解决 |
|---|---|---|
| 密钥在明文头里 | 任何一层访问日志 / 调试代理都能抄走 `X-Agent-Secret` | 线路里**没有密钥**，只有 HMAC 摘要 |
| 录下来再放 | 中间人把同一条请求重发，网关分不出是你还是他 | 时间戳 + nonce，**同一条头用第二次就拒** |
| 改了 body 看不出来 | 中间人改掉 `payload` 里的仓库名，agent 照做 | 请求体进签名串，改一个字节就 `bad_sig` |

### 签名头

```
Authorization: Gateway-HMAC key_id=operator, nonce=<hex>, ts=<epoch>, sig=<hex>
```

### 待签串（照抄这一段就能在别的语言里实现）

```
GW-HMAC-v1 

<METHOD>   

<path + query>       ← 路径后面跟上**排序过的** query（没有 query 就是裸路径）

sha256(<body 的规范 JSON；无体时是空字节的 sha256>) 

<ts>       

<nonce>
```

**query 必须进签名**（这一版修的）：只签路径的话，「改 `?limit=`」等于改一条被认可的
请求；而客户端与服务端口径不一致时，**所有带参数的 GET 一律 `bad_sig`**
（实跑踩过：`GET /api/v1/agents/<id>/messages?limit=5` 永远 401，去掉参数就通）。
规范化规则：按 key 排序，然后 `urlencode`，`/x?b=2&a=1` 与 `/x?a=1&b=2` 签出同一串。

`body` 的规范 JSON：`ensure_ascii=False, sort_keys=True, separators=(",", ":")`
（**排序 + 无空格**，不然同一份数据两种写法会算出两个签名）。无体与空 `{}` 的
摘要**刻意不同**（`sha256(b"")` vs `sha256(b"{}")`）——否则「删掉体」的中间人
能把一条请求变成另一条合法请求。

一行 Python 算出来（标准库）：

```python
import hashlib, hmac, json, secrets, time
body = {"event_type": "issue.comment", "payload": {"issue": 32}}
raw  = json.dumps(body, ensure_ascii=False, sort_keys=True,
                  separators=(",", ":")).encode()
ts, nonce = int(time.time()), secrets.token_hex(8)
sts = "\n".join(["GW-HMAC-v1", "POST", "/api/v1/events",
                 hashlib.sha256(raw).hexdigest(), str(ts), nonce])
sig = hmac.new(SIGNING_KEY.encode(), sts.encode(), hashlib.sha256).hexdigest()
print(f"Gateway-HMAC key_id=operator, nonce={nonce}, ts={ts}, sig={sig}")
```

不想手写就用本仓给的（**算一条头，拿去 curl**）：

```bash
python3 -m admin.gateway --sign POST --path /api/v1/events \
  --body '{"event_type":"issue.comment","payload":{"issue":32}}' \
  --signing-key "$GATEWAY_OPERATOR_SIGNING_KEY"
# → {"ok": true, "header": "Gateway-HMAC key_id=operator, ...",
#    "string_to_sign": "GW-HMAC-v1\nPOST\n...", "usage": "curl -H 'Authorization: ...'"}
```

### 失败分类（对接方据此决定下一步）

| `signature.reason` | 含义 | 怎么办 |
|---|---|---|
| `absent` | 没带签名头（网关开了强制签名时才算错） | 带上 `Authorization` |
| `malformed` | 头格式不对 | 照上面的文法重拼（不做宽容解析） |
| `bad_sig` | 签名与服务端复算不一致 | 检查密钥 / 待签串 / body 是否原样 |
| `clock_skew` | 时间戳出窗（默认 ±300s，双向） | 先校时；或调 `GATEWAY_SIGN_WINDOW` |
| `replay` | 这个 nonce 用过了 | **换新 nonce**（不要原样重试） |
| `unknown_key_id` | 网关不持有这个 `key_id` 的密钥 | 找部署方要，或改用 `operator` |

拒绝**也是审计事实**：`auth.deny.signature` / `auth.deny.replay` 都会进流水
（`reason` / `key_id` 都在 detail 里）——「谁被挡了、为什么」和「谁做了什么」同等重要。

### 强制签名（部署方开关）

```bash
export GATEWAY_OPERATOR_SIGNING_KEY="$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
export GATEWAY_REQUIRE_SIGNING=1     # 没签名一律 401
```

### agent 自己是签名主体（`agent:<agent_id>@<salt>`）

上面那条路的签名主体是 `operator`（部署方持有明文）。但**接入方自己**也必须能签——
否则一开强制签名，agent 就只剩「把 `ak_` 明文塞进头里」这一条路，签名白加。

agent 自签的规则只有一条，但必须严格遵守：

```
key_id  = agent:<agent_id>@<salt>          ← 注册响应里 credential.key_id，整串照抄
HMAC 密钥 = salt$sha256(salt|gk_)           ← 即 key_digest(gk_, salt)
```

**为什么不是直接拿 `gk_` 当密钥**：网关库里对 `gk_` 只存 `salt$sha256(salt|gk_)`
（不落明文是纪律）。服务端拿这行复算 HMAC；客户端若拿 `gk_` 明文算，两串永远不同
（= `bad_sig`，而且提示会把人指去 `GATEWAY_OPERATOR_SIGNING_KEY`，方向完全错）。
所以口径统一成「**HMAC 的密钥 = 密钥的摘要**」，`salt` 由 `key_id` 带出去。

```python
# 存下这三个值就够（注册 / 轮换响应里都有）
AID, GK, KID = cred["agent_id"], cred["signing_key"], cred["key_id"]
salt = KID.split("@", 1)[1]
material = f"{salt}$" + hashlib.sha256((salt + "|" + GK).encode()).hexdigest()
# 之后按 §6.6 的待签串算 HMAC，key_id 填 KID
```

用示例客户端就是一行：

```bash
python3 docs/examples/agent_client.py --base http://localhost:8091 \
  --agent-id "$AID" --signing-key "$GK" --agency-key-id "$KID" \
  --sign --no-register
```

几条硬边界：

- `ak_`（agent 凭据）**不能**用来签名 —— 网关只认它做 `X-Agent-Secret`；
- 有效签名本身就是身份：`key_id=agent:<id>@<salt>` 验过后，可以不带头里的 `ak_`
  （密钥不上链路的意义就在这里）；但**只能动自己**，越权照样 `403`；
- **轮换后旧 `gk_` 还能用一小段**（历史摘要，服务端留最近 2 条）：
  否则「按一下 rotate」= 该 agent 全部终端当场 401。新 `key_id` 立刻生效。

**签名默认不强制**（既有接入方不用一夜之间全改），但它是**二值开关**：
开了就只有签名能过，**不会「签名和裸密钥两种都收」** —— 两种都收等于没开。
开关状态可自证：`GET /api/v1/security` 的 `security.signing.required`。

### 边界（写在这里，不假装支持）

- **网关不持有 agent 的签名密钥**：库里对 `gk_` 只有哈希（不落明文是纪律），
  所以**验证 agent 自己的签名需要部署方配置 keyring**。当前可用的签名主体是
  `operator`（部署方持有明文）。这条写在 [SECURITY.md](SECURITY.md) §6；
- **签名 ≠ 加密**：签名解决「密钥不上链路 + 不可重放」，解决不了「内容被读」。
  要防读还得套 TLS（两者正交，叠加不替代）。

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
| 鉴权 | ✅ 已做：两平面（operator / agent）+ 自限 + 拒绝留痕（Issue #34） | — |
| 密钥治理 | ✅ 已做：只存哈希、明文只发一次、轮换 + 吊销 | 硬件密钥/KMS 归部署方 |
| 限流 | ✅ 已做：按主体分档，`429` + `Retry-After` | — |
| 请求签名/防重放 | ✅ 已做：operator 与 agent 两条签名主体 + nonce 窗口（Issue #34 续） | — |
| 回调地址 SSRF 闸门 | ✅ 已做：登记期拒非 http(s)/回环/私有段/元数据，`reason` 分类 | 域名解析级校验 + **投递时复验**归投递 worker（DNS rebinding 拦不住） |
| 审计可验证 | ✅ 已做：哈希链 + `GET /api/v1/audit/verify` | 防截尾要外部锚点（定期抄 `head` 出去） |
| nonce 定期清理 | ✅ 有入口（`POST /api/v1/maintenance`），**未挂定时器** | 用 cron / sidecar 驱动 |
| TLS | ❌ 无 | 前置反向代理 |
| 多租户隔离 | ❌ `tenant` 字段已留，**未强制跨租户不可见**：有 operator 钥匙就能看全部 | 加 scoped query（对齐上游 Governed Shared Memory 的坑） |
| 限流是**进程内**的 | ❌ 单实例够用；多副本各算各的 | 换共享存储（Redis 等） |
| 审计导出 | ❌ 只在库/接口 | 需要落盘归档时加 exporter |
| 拨号投递 | ❌ `endpoint` 只是登记，**网关不拨号**（下一条） | 加投递 worker + 重试退避 |
| 事件契约 | ❌ 事件类型未做 schema 校验（上游 M5 有） | 引入 `EVENT_CONTRACT` 式校验 |

**本地中控怎么接**（拉取拓扑、身份怎么分、接不通怎么查）单独一篇：
[`LOCAL-CONSOLE-BRIDGE.md`](LOCAL-CONSOLE-BRIDGE.md)。一句话：现在是**
中控主动拉**，网关**不主动推**——这是两种拓扑，不是配置问题。

这些缺口是**已知欠债**，写在手册里而不是藏起来——对接方按现状用，
用到哪条撞墙了，就来这里找到对应的补法。
