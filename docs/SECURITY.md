# 鉴权与密钥（Issue #34）

> Issue #34：「确实得加鉴权，不然被病毒入侵，这权限能造成大麻烦，完全不够完全，
> 该补全的补全。」
>
> 本文回答两个问题：**原来哪里漏**、**现在怎么堵的**，以及**还剩什么没堵**。

---

## 1. 原来漏在哪（不是猜的，是路由表逐条数出来的）

`admin/gateway/api.py` 的旧路由表里，15 条 `auth=False`：

| 接口 | 当时的理由 | 实际后果 |
|---|---|---|
| `GET /agents`、`/agents/{id}` | 「只读」 | **注册表全景**：谁接进来了、来源项目、批次、能力声明 —— 一份系统地图 |
| `GET /subscriptions` | 「只读」 | 谁在监听什么事件 |
| `GET /messages` | 「只读」 | **别人的消息体**（`payload` 原样在库里） |
| `GET /audit` | 「只读」 | 全部操作流水，含 actor 与 detail |
| `POST /events` | 「上游事件源的行为，由部署方限制网络」 | **任何一方都能伪造事件**，向全体 active agent 扇出任意 payload。伪造一条 `pr.review` = 让 500 个 agent 一起动 |
| `POST /agents`、`/agents/batch`、`/rules/dry-run` | 「注册时还没有凭据」 | **任何一方都能往注册表灌身份**。而且 `allow-self` 规则让 `project=dongjiagoushi` 直接 `active` —— 这个项目名是**可猜的**，免审等于没有门槛（假设攻击者知道这个项目名） |

另外两处不在路由表里，但同样算「权限能造成大麻烦」：

- **管理台 `POST /api/act` 无鉴权** —— 内网随手一个 curl 就能驱动上游调度中枢（`dispatch.scan` 会真扫、真 drain）；
- **`actor` 由 body 传入**（`body.get("actor") or "external"`）—— 调用方能自称任何身份，审计流水退化成一个自述表。

## 2. 现在怎么堵（两个平面，两把钥匙）

```
GET  /api/v1/meta,  /health                → anonymous   自描述 + 规模/告警，无身份细节
POST /api/v1/agents{,/batch}, /events,
     /rules/dry-run, /agents/{id}/rotate|revoke
GET  /api/v1/agents{,/{id}}, /subscriptions,
     /messages, /audit, /rules, /security  → operator    治理面：要 X-Operator-Token
POST /api/v1/agents/{id}/activate|suspend|retire,
     /subscriptions, /messages/{mid}/ack   → agent_or_operator
                                            agent 只能动自己（否则 403）
```

**为什么不「token 不够就降级成 agent」**：显式降级会把「越权失败」变成
「悄悄以更低权限成功」，调用方看不出自己越权了。认证失败就 401，并说清缺哪把钥匙。

**为什么 `/meta` 与 `/health` 还匿名**：对接方要先能看到协议；部署方要能一眼看到
「还在用默认令牌」。所以它们保留匿名，但**只投影出无敏感的三层**——
规模计数 + 一条安全告警。`/security` 里有额度表（等于告诉未认证方「刷多少不会被拦」），
那个要 operator。

## 3. 密钥治理

| 项 | 做法 | 为什么 |
|---|---|---|
| 存储 | `salt$sha256(salt\|secret)`，库里**没有明文** | 库被读走不等于钥匙被读走 |
| 交付 | 明文只在**注册 / 轮换**的响应里给一次 | 之后任何接口都不回传 |
| 对账 | `secret_fp`（前 8 位指纹） | 能回答「这把是不是那把」，但不能当钥匙 |
| 比对 | `hmac.compare_digest` | 常数时间，不喂时序侧信道 |
| 轮换 | `POST /agents/{id}/rotate`，旧哈希立刻被覆盖 | 轮换后旧凭据**当场**失效（信号灯 9.5） |
| 吊销 | `POST /agents/{id}/revoke`，哈希置空 | 失窃第一动作；比退役轻（不丢注册表历史） |
| 幂等重注册 | 同名返回既有 agent，`credential: null` | 明文只签发一次，重跑不会多一把钥匙 |
| 审计 | 轮换/吊销都记 `before_fp`/`after_fp` | 密钥生命周期可追 |

## 4. 令牌

`GATEWAY_OPERATOR_TOKEN`（可选 `GATEWAY_MASTER_KEY`）没设时落到**可预测的内置默认值**。
这不是偷懒，是取舍：

- 随机的默认值一旦没设，本机调试会被锁在门外（而且是随机字符串，没地方查）；
- 可预测的默认值**可以被断言**——「没换 = 没加固」这条进了信号灯（8.2 / 8.3），
  并且 `/health` 与安全态势页都会**自己招认**。

对外部署必须换掉。这句话在手册里是**第一步**，不是「建议」。

## 5. 限流

按主体分档（`admin/gateway/auth.py:RATE_LIMITS`），固定窗口，超了回 `429` + `Retry-After`：

| 身份 | 读 | 写 |
|---|---|---|
| operator | 600/分 | 600/分 |
| master | 300/分 | 300/分 |
| agent | 120/分 | 60/分 |
| anonymous | 60/分 | 0 |

匿名**有**读额度：`/meta` 与 `/health` 就是给未认证方看的，给 0 等于把这两条路也堵上。
挡人的是路由的 `level`，限流管的是「别刷」。

## 6. 剩余缺口（不假装没有）

| 缺口 | 现状 | 影响 |
|---|---|---|
| **无请求签名/防重放** | 共享 secret 直接放头里 | 中间人拿到一次请求就能重放；secret 会进日志/网关访问记录 |
| **无 TLS** | HTTP 明文 | 凭据在网线上明文 |
| **多租户未强制** | `tenant` 只是字段 | 有 operator 钥匙就能看全部租户（治理面本来如此，但**租户级 operator** 不存在） |
| **限流是进程内的** | 内存计数 | 多副本各算各的；重启即清零 |
| **`endpoint` 未做 SSRF 防护** | 只登记，未拨号 | 将来加投递 worker 时必须先过内网地址黑名单 |
| **默认令牌仍会出现在未配置环境** | 设计如此 | 部署清单里必须有一条「设 GATEWAY_OPERATOR_TOKEN」 |

前两条（签名 + TLS）是**生产前必修**，本文不假装它们已经做了。

## 7. 怎么验

```bash
bash tests/test_agent_gateway.sh     # 7-11 组：两个平面 / 限流 / 哈希与吊销 / 事件源 / 审计留痕
bash tests/test_admin_console.sh     # 第 5 组：/api/act 的 401/403/200 + 页面不硬编码令牌
bash tests/test_agent_contract.sh    # 7.2：401 也有形状（不是裸 500/HTML）
```

### 7.1 变异验证（11 发，全 RED）

「断言正确 ≠ 断言有鉴别力」。每条断言都**拆掉它该锁的实现**跑一遍，必须转红：

| 变异 | 拆掉什么 | 转红于 |
|---|---|---|
| M1 | operator 令牌**内容不校验**（带了就算） | 7.5b |
| M2 | 限流闸门 | 8.4 / 8.5 |
| M3 | 响应头里的中文压成 ASCII（`_ascii`） | 29 条（连接被断，页面全白） |
| M4 | `/meta` 不许带运行态 | 10.2 |
| M5 | 管理台 `/api/act` 鉴权 | 管理台 5.1 |
| M6 | 页面按钮带令牌 | 管理台 5.7 |
| M7 | 轮换真的换哈希 | 9.5 / 9.6 / 9.10 |
| M8 | 幂等重注册**不重发**凭据 | 9.1（明文不只一次） |
| M9 | `actor` 只由认证决定（不许 body 传） | 11.4 |
| M10 | 认不出身份**不降级** | 18 条（一切裸奔） |
| M11 | 安全态势如实自报 | 8.2 / 8.3 / 10.5 |

M3 是**踩出来的真 bug**，不是设想的：认证提示里带中文，塞进 HTTP 响应头会让
`send_header` 抛 `UnicodeEncodeError`，客户端只看到 `RemoteDisconnected`。
router 直调**测不出来**——必须起真端口。所以组 10b 专门起端口验「头全 ASCII」。

M10 一次转红 18 条，因为它把「认不出身份」当成「最高权限」——
这也说明这批断言彼此独立：一个错实现会被多条从不同角度抓住。
