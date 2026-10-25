# 本地中控 ⇄ 网关：怎么接通（协议 + 判据 + 欠债）

> 触发：Issue #32 / #34 之后的一轮对接——「缺管理台的网关那些似乎现在没法给你，
> 相当于本地中控的部分……不太清楚 cnb 怎么和我本地的这部分中控直接连通，
> 实现信息对齐，产生订单后路由分配和接单。似乎还是之前的信息桥就行，但好像不够」。
>
> 本文回答三件事：**已经通的是什么**、**需要谁做什么**、**没通的是什么（不假装有）**。

---

## 1. 一句话：通的是「拉」，不是「推」

网关和本地中控之间**只有一条已经实现的路**：中控主动拉。

```
订单产生（任何地方）
      │  POST /api/v1/events      ← 事件源（要 operator 钥匙）
      ▼
   网关：按订阅扇出 → 每个 active agent 一条消息（status=queued）
      │
      │  GET /api/v1/agents/<id>/messages?limit=N   ← 中控自己来拉（要自己的 gk_）
      ▼
   本地中控：接单 / 路由分配 → POST .../messages/<mid>/ack   ← 闭环，status=acked
```

「网关主动 POST 到中控的 `endpoint`」——**没有实现**（见 §5）。`endpoint` 现在是
登记信息，不是投递目标。所以：

- ✅ 现在能接：中控是一个**客户端**，轮询拉取；
- ❌ 现在不能接：中控是一个**服务端**，等网关戳它。

这不是「差一点」，是两种拓扑。要「产生订单后实时推给中控」，得先补投递 worker（§5 第 1 条）。

---

## 2. 中控要做的四步（照抄即可）

前置：治理方给中控**一个 agent 身份**（§3 讲为什么不是每台终端各注册一个）。

```bash
# ① 注册（治理方做一次，operator 钥匙；中控不需要 operator 权限）
curl -s -X POST http://<gw>/api/v1/agents \
  -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"name":"local-console","project":"piliangzijiedan-dong",
       "endpoint":"http://127.0.0.1:9999/hook",
       "subscriptions":[{"event_type":"order.created"},
                        {"event_type":"order.assigned"}]}'
```

响应里存三个值（**明文只此一次**）：

```json
{"credential": {
   "agent_id":    "agt_...",
   "signing_key": "gk_...",                    ← 签名密钥（不是 ak_）
   "key_id":      "agent:agt_...@<salt>"        ← 整串原样存，别自己拼
}}
```

```bash
# ② 拉消息（中控自己的钥匙；网关开了强制签名时这条是唯一可用的路）
python3 - <<'PY'
import sys; sys.path.insert(0, "docs/examples")
from agent_client import key_digest, sign_header
import json, urllib.request

AID, GK, KID = "agt_...", "gk_...", "agent:agt_...@<salt>"
SALT = KID.split("@", 1)[1]
MAT  = key_digest(GK, SALT)          # = 网关库里那一行（salt$sha256）
path = f"/api/v1/agents/{AID}/messages?limit=50"
req = urllib.request.Request("http://<gw>" + path,
        headers={"Authorization": sign_header(MAT, "GET", path, None, key_id=KID)})
print(json.load(urllib.request.urlopen(req)))
PY

# ③ 处理完确认（不确认会一直停在 delivered）
#    签名要**重算**（nonce 一次性），path 与 body 都要进签名
```

```bash
# ④ 万一强制签名把中控锁在门外，先把开关关掉、修好再开
export GATEWAY_REQUIRE_SIGNING=0     # 根治是修 key_id/盐，不是长期裸奔
```

**中控侧的最小状态**：`agent_id` / `gk_` / `key_id` 三个字符串 + 一个轮询循环。
不需要拿 operator 令牌，也不需要 import 网关代码（`docs/examples/agent_client.py`
是自包含的标准库客户端，可直接抄）。

---

## 3. 身份怎么分：一个中控 = 一个 agent

不要把「每台终端」都注册成 agent。理由：

1. **消息是给「谁处理」的**，不是给「哪台机器」的。订单路由的语义单位是处理者；
2. 500 个终端 = 500 个身份，每个都要一把 `gk_`、一条订阅、一份轮换记录；
3. 中控本来就是**一个**（它才是路由分配的那一层）。

所以：`local-console` 一个 agent，订阅它关心的全部事件类型；由中控自己在本地
决定「这单给谁」。网关只管「有没有把消息交到你手上」，不管「你内部怎么派」。
这条边界让网关保持通用（它不认识「订单」「接单人」这些领域概念）。

---

## 4. 信息对齐：现在只有「事件」一种对齐

「信息对齐」有三个层次，当前状态：

| 层次 | 现在 | 说明 |
|---|---|---|
| **事件对齐**（有新订单） | ✅ 有 | `POST /events` → 扇出 → 中控拉取 |
| **状态对齐**（这单处理到哪一步） | ⚠️ 半有 | 只能靠中控回发 `ack`（`ok/note`）；没有「进度」字段 |
| **结构对齐**（订单/接单人的字段定义） | ❌ 没有 | `payload` 是任意 JSON，网关不校验 schema |

第三条是最容易出事的：网关不校验 `payload`，中控和事件源各自改字段名不会有任何一方报错，
只会「消息收到了但没接住」。上游 M5 有 `EVENT_CONTRACT`（事件契约）的做法，
网关**没接**（见 `AGENT-ONBOARDING.md` §9 最后一行）。想稳，二选一：

- 短期：在 `docs/` 里把 `payload` 字段写成一张表，两边共用这份表当唯一源；
- 长期：把上游 M5-A 的事件契约搬进网关的 `/events` 入口做校验（422 + 缺哪个字段）。

---

## 5. 没做的（不假装有）

| 缺口 | 现在的样子 | 补法 |
|---|---|---|
| **网关主动投递** | `endpoint` 只是登记，**网关不拨号** | 加投递 worker：`queued` → POST endpoint → 失败退避重试 → `delivered/failed`；要配发出签名头 |
| **中控 → 网关的「回传」** | 只有 `ack{ok,note}` | 加 `POST /agents/{id}/reports`（进度/结果），或让中控把结果写成事件回灌 `/events` |
| **跨网段/内网穿透** | 网关在 CNB，中控在本地 | 中控出站拉取（现在就能通，因为**方向是中控发起**）；要推送就必须有可达地址 |
| **多实例限流/防重放** | 进程内计数 + 库内 nonce | 换共享存储（Redis 等）；单机中控场景不构成问题 |
| **TLS** | 无 | 前置反向代理；签名解决「密钥不上链路」，解决不了「内容被读」 |

**为什么「以前的信息桥不够」**：信息桥解决的是「把消息搬到对面」，而订单落地还需要
**谁接、接了算谁的、没接怎么办**。这三件事网关没有（`endpoint` 不拨号、
没有接单归属、没有超时重派）。所以要么补投递 + 归属，要么就接受「中控自己拉、
自己管派单」——后者现在就能跑，只是延迟 = 轮询间隔。

---

## 6. 这一轮修掉的对接口缺陷（本地中控一开强制签名就撞上）

四条都是实测复现后修的，判据已进信号灯：

| 缺陷 | 症状 | 现在 |
|---|---|---|
| agent 手里有 `gk_` 却签不过 | 一开 `GATEWAY_REQUIRE_SIGNING=1`，**所有 agent 401** | `key_id=agent:<id>@<salt>` → 网关按库里的哈希验（`tests/test_agent_signing.sh` 1.5.x） |
| 带 query 的签名永远 `bad_sig` | `GET .../messages?limit=5` 永远 401，去掉参数就通 | 签名串覆盖 **path + 排序后的 query**（1.5.5 / 1.5.6） |
| `limit=abc` → 500 | 参数写错被报成服务端故障 | 422 + 取值范围（gateway 10c.2–10c.4） |
| 队列是「最新优先」 | 先触发的订单排在最后 | 先入先出（10c.1） |

`gk_` 为什么不能直接当 HMAC 密钥：网关库里只有 `salt$sha256(salt|gk_)`，
拿明文算 HMAC 与拿哈希复算**永远不是同一串**。所以口径统一成
「HMAC 的密钥 = 密钥的摘要」，盐由注册响应里的 `key_id` 带出去。
细节见 `AGENT-ONBOARDING.md` §6.6.1。

---

## 7. 自检清单（接不通时按这个顺序查）

```bash
# 1 网关活着吗（匿名）
curl -s http://<gw>/api/v1/health

# 2 我的身份在那个状态吗（要 operator；pending/suspended 收不到消息）
curl -s "http://<gw>/api/v1/agents?limit=10" -H "X-Operator-Token: ..."

# 3 我的订阅匹配这个事件吗
curl -s http://<gw>/api/v1/subscriptions -H "X-Operator-Token: ..."

# 4 消息到底有没有生成（有 queued 就是没拉；没有就是没扇出）
curl -s "http://<gw>/api/v1/messages?limit=10" -H "X-Operator-Token: ..."

# 5 签名错在哪（reason 直接给下一步）
curl -s "http://<gw>/api/v1/audit?limit=20" -H "X-Operator-Token: ..." | grep auth.deny
```

`auth.deny.signature` 的 `reason` 对照表在 `AGENT-ONBOARDING.md` §6.6。
**最常见的两个**：`bad_sig` = 盐拿错或路径带了 query 却没进签名；
`absent` = 网关开了强制签名，而这条请求没带 `Authorization`。
