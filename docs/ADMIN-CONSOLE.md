# 管理台（admin console）· 一个页面，下面是子页面

> 触发：Issue #32「继续开发完善，后面我是希望他能当一个页面，
> 放入管理页面下当一个子页面，方便跨平台管理信息」。
> 交付物：`admin/`（外壳 + 子页面注册表 + 数据源探测）+ `tests/test_admin_console.sh`。
> 本文只讲**代码机制**：谁在跑、数据从哪来、坏了怎么看出来。
>
> **给 agent 读的那一层**（wire 契约、指令正则）在
> [`AGENT-CONTRACT.md`](AGENT-CONTRACT.md)。本文讲的是界面与人看的区块。

---

## 1. 它是什么，不是什么

**是**：一个能起 HTTP、能出 HTML、能出 JSON 的**管理壳**。
侧边栏挂子页面；子页面**新增一个文件就出现**，不用改外壳。

**不是**：不是 `dongjiagoushi/local-agent/` 的替代品。
`dispatcher`、`collab`、`entries` 这些零件在上游，本仓没有也不需要它们。
管理台**只探测 + 转述**：连上就出真数据，连不上就写清楚缺什么。

这条边界是硬的，理由有三：

1. 本仓是**交付物仓**（报告 / patch / 复现脚本），重建一套 local-agent 等于制造第二个事实源；
2. 上游 M1–M6 的修法形态就是 **patch**（交上游 apply），本仓复制一份会让 patch 失去落点；
3. 「管理台能不能显示」与「能力有没有」是两件事，混在一起就再也说不清谁坏了。

---

## 2. 分层与运行

```
admin/
├── __init__.py        包入口（导出 console/source/subpages）
├── __main__.py        python3 -m admin
├── console.py         外壳：HTML 渲染 + hash 路由 + 动作白名单 + HTTP 服务
├── contract.py        信息层：区块 → facts/text/regex 投影（wire v1）
├── order.py           指令正则层：动作指令的解析/生成/注册表
├── source.py          数据源：探测上游模块 + 把它的自报状态取出来
├── render.py          渲染原语：block/table/section/note/kv/toolbar/link
└── subpages/          子页面：**一个文件一个页**
    ├── __init__.py    SubPage 声明 + 注册表（收集各文件的 PAGE）
    ├── overview.py    总览：连上什么、连不上什么
    ├── dispatch.py    调度中枢：队列 / 驳回 / 人工闸门
    ├── collab.py      协作引擎：loc:// 实体 / 空间 / 版本
    ├── roles.py       团队名册（读 team.yaml）
    ├── capabilities.py 能力索引（读上游 CAPABILITY_INDEX.md）
    ├── pipelines.py   流水线（读上游 .cnb.yml 的 job/anchor）
    └── deliverables.py 交付物（读本仓 docs/research + scripts，**不依赖上游**）
```

依赖是单向的：`console → subpages → source`。子页面之间不互相 import。

跑起来：

```bash
python3 -m admin                              # 看一眼：连上没、有哪几页、各页什么状态
python3 -m admin --serve --port 8090          # 起管理台
python3 -m admin --render --out /tmp/a.html   # 出静态单文件（可丢给任何平台）
python3 -m admin --json                       # 全量状态 JSON（跨平台管理用这个）
python3 -m admin --wire                       # wire 契约文本（给 agent 读）
python3 -m admin --facts                      # `page.fact = value`，一行一条（给 rg 读）
python3 -m admin --cmds                       # 动作注册表（含可复制的正则）
python3 -m admin --act refresh                # 跑一个控制动作
python3 -m admin --line 'dispatch.scan --drain  # 扫一轮'   # 一行指令
python3 -m admin --registry                   # 子页面注册表
```

上游在哪由 `GAPD_LOCAL_AGENT` 指定：

```bash
GAPD_LOCAL_AGENT=/path/to/dongjiagoushi/local-agent python3 -m admin --serve
```

### 2.1 接口（跨平台管理要的是接口，不只是网页）

| 路由 | 方法 | 说明 |
|---|---|---|
| `/` | GET | 管理台 HTML（单文件，hash 路由切子页面） |
| `/api/state` | GET | 全量状态 JSON：`nav` + `pages[].blocks` + `wire` 投影 + `actions` |
| `/api/state?format=wire` | GET | 只要信息层（不带 blocks） |
| `/api/state?format=flat` | GET | 去掉 blocks，其余不变（窄带宽） |
| `/api/state?page=a,b` | GET | 过滤页面（**只筛渲染，不裁导航**） |
| `/api/state.txt` | GET | wire 契约文本（`text/plain`） |
| `/api/facts` | GET | `page.fact = value`，一行一条（`text/plain`） |
| `/api/cmds` | GET | 动作注册表 + 文法 + 每条的正则与 curl |
| `/api/act` | POST | 控制动作。body `{"action": "...", "payload": {...}}` 或 `{"line": "..."}` |

页面数据是**结构化区块**（`table` / `note` / `kv` / `section` / `toolbar` / `link`），
不是拼好的 HTML。所以同一份数据能出四种投影：

```
blocks ──┬─→ HTML（人看，双 Tab：「面板」/「契约」）
         ├─→ JSON（脚本看）
         ├─→ wire 文本（agent / grep 看）
         └─→ facts（一行一条，rg 看）
```

投影由 `admin/contract.py` 做，**不写两遍数据**。契约细节见
[`AGENT-CONTRACT.md`](AGENT-CONTRACT.md)。

### 2.2 动作白名单

动作**只能**是 `console.ACTIONS` 里的四个：

| action | 作用 | 源 |
|---|---|---|
| `dispatch.scan` | 让上游 `Dispatcher.scan_once()` 扫一轮事件源 | 上游 |
| `dispatch.drain` | 放行上游 Action 队列里的 auto 意图 | 上游 |
| `open.webui` | 给出上游实时面板地址（本台不重复实现 webui） | 上游 |
| `refresh` | 重采运行态（本台无缓存） | 本仓 |

页面只**声明**想做什么，能不能做由外壳判。副作用点集中在一处，
不散进子页面——否则「加个子页面」就成了「加个能写库的入口」。

三种失败**必须可区分**（第 6 组信号灯在锁）：

```
语法错          → 400 + grammar 回显   「不是一条指令」
不在白名单      → 403 + allowed 回显   「是一条指令，但不许做」
无源（执行不了） → ok:false + 说明      「语法对、权限对，但做不了」
```

混成一个错误码，调用方就得靠猜——「猜是语法问题还是权限问题」会让重试策略写错。
HTTP 状态码与 body 里的 `code` **一致**（不会有「200 但 body 说 403」）。

---

## 3. 三类「空」必须分清

这是这套东西最容易做错、也最费事的地方。三种情况**看起来都是空表**，
但修法完全不同，混在一起就会误报：

| 现象 | 真相 | 页面怎么写 | 怎么修 |
|---|---|---|---|
| `source.present == false` | **无源**：上游不在 | 「无源：上游 X 不可用」+ 指路上游 | 设 `GAPD_LOCAL_AGENT` |
| `db_uninit == true` | **没上电**：模块在，库没建表 | 「模块在但库未初始化」 | 跑一次 `schema.init_schema()` |
| 表有、行为空 | **真没数据** | 「表存在但无数据——不是无源」 | 等事件进来 |

判据落在 `source.py`：`no such table` / `does not exist` → 归第二类，
其余取数异常归第一类。测试 3.5 专门锁这条：

> **有源（`available=True`）时，页面里不得出现「无源：上游…」的措辞。**

这条断言是变异测出来的——最早版本把「没建表」写成「无源」，
页面看着没崩，但把「去配环境」误导成了「去接线上游」。

**同一个坑在动作面又踩了一次（本轮补的）。** 页面上三类分得很清，
但 `POST /api/act` 那条路上只有三类失败（语法错/越权/无源），
「有源但未建表」跑出来是裸的 `OperationalError: no such table`——
调用方看不出该去接线上游还是该去跑 `init_schema()`。
现在它归为第四类，带 `uninitialized: true` + `hint`。见
[`AGENT-CONTRACT.md` §5.4](AGENT-CONTRACT.md#54-失败必须可区分这是本层的核心)。

---

## 4. 边界与缺口（写在这里，不留给下一个人猜）

管理台**没有**做的事，以及该去哪儿做：

| 缺口 | 该去哪儿 |
|---|---|
| 无鉴权、无 TLS | 要对外就得前面套反向代理；本台定位为**本机/内网**俯瞰面 |
| 无落盘、无历史 | 历史在上游数据层（`data/`）。本台是**实时视图**，不做第二个存储 |
| 事件流明细 | 上游 `dispatcher.webui` 已经有实时面板，用 `open.webui` 跳过去 |
| 协作写动作（登记实体/提交） | 上游 `collab.engine` 的写路径有 ACL，不该绕过它从页面直写 |
| 图形 / 拓扑图 | 当前只出表。上游 `docs/DASHBOARD.md` 的 Mermaid 是另一条线 |

**为什么不直接把页面嵌进上游？**
因为本仓与上游是两个仓库、两条发布节奏。管理台做成**独立可移植的一层**，
上游愿收就整个搬过去（`admin/` 目录自包含），不愿收也能在本仓当观测面用。

---

## 5. 信号灯

```bash
bash tests/test_all.sh                                      # 一键：探测上游 + 跑齐三套 + 报退出码
bash tests/test_admin_console.sh                            # 无源组（18 PASS + 1 SKIP）
GAPD_LOCAL_AGENT=/path/to/.../local-agent \
  bash tests/test_admin_console.sh                          # 全绿（含「有源真跑」组）

bash tests/test_agent_contract.sh                           # 信息契约（7 组 38 条）
bash tests/test_agent_gateway.sh                            # 接入网关（6 组 39 条）
```

`test_agent_contract.sh` 锁的是「agent 能不能把管理台读对、驱动对」——
wire 标记与取值域、文本切分、四种投影一致性、指令正则、三类失败可区分、
降级形状。它的 15 发变异全 RED，细节见
[`AGENT-CONTRACT.md` §7](AGENT-CONTRACT.md#7-信号灯与变异)。

四组 24 条：

| 组 | 测什么 | 无上游时 |
|---|---|---|
| 1 静态结构 | 包/入口/注册表/白名单/排序/能力矩阵判据 | 跑 |
| 2 无源降级 | 显式 env 优先、不崩、明说无源、写动作被拒 | 跑 |
| 3 有源真跑 | 能力矩阵、名册、能力索引、流水线、空态不混淆 | **SKIP**（显式打印） |
| 4 渲染与动作 | HTML 结构、JSON 接口、交付物页自证 | 跑 |

**第 3 组是 SKIP 不是 PASS。** 没上游就说没跑，不静默绿——
静默绿是本套东西最想避免的东西。

### 5.1 变异结果（每条断言都得有牙齿）

写了但锁不住的断言 = 假绿。所以逐条拆过：

| 变异 | 拆掉什么 | 结果 |
|---|---|---|
| MUT-1 | `local_agent_dir()` 的「显式 env 优先」 | **RED** 2.0 |
| MUT-2 | `console.ACTIONS` 白名单校验 | **RED** 1.6 |
| MUT-3 | 子页面按 `order` 排序 | **RED** 1.7 |
| MUT-4 | 能力矩阵的签名函数冒烟（模块在、接口没有） | **RED** 3.1b |
| MUT-5 | 名册数据取空（`roles = []`） | **RED** 3.2 |
| MUT-6 | 把「没建表」措辞改回「无源：上游…」 | **RED** 3.5 |
| MUT-7 | `/api/act` 的 operator 令牌校验（Issue #34） | **RED** 5.1 |
| MUT-8 | 页面按钮把令牌带上（`op-token`） | **RED** 5.7 |
| MUT-9 | 管理台写路径的**签名**校验 | **RED 签名套 1.5 / 本套 5.x**（跨套才算覆盖，见 SECURITY §7.2 S12） |

MUT-5/6 是本轮补的：这两条断言原先**根本跑不到**——它们读 `p['key']`，
而 JSON 里那个字段叫 `page`，所以每次都 KeyError，被 `|| bad` 吞成
「名册空/错」和「空态混淆」。**看着像「断言在报错」，其实是「断言没在断言」**：
红是真红，但它红的原因是自己的 `KeyError`，不是被测特性坏了。
修法两步：字段名改对（`page`），失败时把 python 的 stderr 打进 `bad` 文本
（原来被吞了，看报错只有「空/错」两个字，查不出根因）。

**MUT-1 踩过的坑（记下来）**：最早 2.0 只是「`GAPD_LOCAL_AGENT` 指空目录 → 应为无源」。
拆掉「显式优先」后它**照样通过**——因为本机本来也没有可被兜底发现的 local-agent，
两种实现给出同一个结果。**断言正确 ≠ 断言有鉴别力。**
修法是人为构造分歧：临时目录里真放一份 local-agent，同时 env 指空目录；
实现正确时空目录赢（`present=False`），实现退化时临时目录被找到（`present=True`）→ 转红。

**MUT-4 同理**：`available` 原本只看 `module is not None`，
而空壳模块也「不是 None」。改成「import 成功 **且** 带签名函数」后，
空壳会掉到 `0/10`，被 3.1b 抓住。

---

## 6. 索引

| 产物 | 位置 |
|---|---|
| 管理台外壳 | `admin/console.py` |
| 数据源探测 | `admin/source.py` |
| 子页面注册表 | `admin/subpages/__init__.py` |
| 信号灯 | `tests/test_admin_console.sh` |
| 上游调度中枢 | `dongjiagoushi:local-agent/dispatcher/` |
| 上游协作引擎 | `dongjiagoushi:local-agent/collab/` |
| 上游聚合控制页 | `dongjiagoushi:local-agent/entries/dashboard.py` |
| 上游实时面板 | `dongjiagoushi:local-agent/dispatcher/webui.py` |

---

## 7. 接入网关子页面（`gateway`）

「接入网关」子页面与其它页**不同**：它不探测上游 `local-agent`，
而是读**本仓自持**的网关库（`.gateway/gateway.sqlite3`）。

这正是 Issue #32 方向上的分界：**管理台从「观测上游」扩到「本仓自己就是控制面」**。

页面内容（五块）：

| 区块 | 内容 |
|---|---|
| 接入总览 | agent 总数 / 订阅数 / 消息数 / 网关库路径 |
| 注册表 | agent_id / 名称 / 来源项目 / 状态 / 能力 / 批次 |
| 准入规则 | 生效规则模板（id / 说明 / 准入状态 / 裁决）——规则是**可读的数据** |
| 生命周期分布 | pending / active / suspended / retired 各多少 |
| 消息队列 | queued / delivered / acked / failed 各多少 |
| 审计流水 | 最后 20 条（append-only） |

网关本身与协议见 [AGENT-ONBOARDING.md](AGENT-ONBOARDING.md)。

### 7.1 与既有子页面的关键差异

其它子页面「连不上上游 = 无源」（`available: false`）；
接入网关页的 `available` 只要 `admin.gateway` 这个**本仓模块**能 import 就是 true——
因为它不依赖上游。库空只是「还没 agent 接进来」，不是「无源」。

| 现象 | 真相 | 怎么修 |
|---|---|---|
| 网关页 `available=false` | 网关模块不可 import（本仓问题） | 检查 `admin/gateway/` |
| 网关页显示「注册表为空」 | **真没数据**（不是无源） | 让 agent 去按手册注册 |
| 网关库不可用（页面报 error） | 库文件损坏/权限 | 删掉 `.gateway/` 重来（库会自动重建） |

---

## 8. 管理台自身的鉴权（Issue #34）

### 8.1 三条路，三种待遇

| 路由 | 性质 | 鉴权 |
|---|---|---|
| `GET /`、`/api/state`、`/api/facts`、`/api/cmds`、`/api/state.txt` | **只读**：运行态快照 | 不鉴权（页面要能打开） |
| `POST /api/session` | 握手：拿令牌换 `HttpOnly` Cookie | **要 operator 令牌（在头里）** |
| `POST /api/act` | **写路径**：能扫上游队列、放行 auto 意图 | **要 operator 令牌**（头 / Cookie）或**有效签名** |

写路径从前没鉴权 —— 内网里同网段随手一个 `curl` 就能驱动上游调度中枢。
Issue #34 那句「这权限能造成大麻烦」指的正是这类**副作用点**，
不是页面本身（页面坏了大不了看不见，动作坏了自己会动）。

### 8.2 令牌怎么带（三条路，都不进 URL）

```bash
# ① 服务/脚本：带头
curl -s -X POST localhost:8090/api/act \
  -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN" \
  -H 'Content-Type: application/json' -d '{"action": "refresh"}'

# ② 浏览器：先在头里换一个 HttpOnly Cookie，之后按钮靠 Cookie
curl -s -X POST localhost:8090/api/session \
  -H "X-Operator-Token: $GATEWAY_OPERATOR_TOKEN"
# → Set-Cookie: admin_session=...; Path=/; HttpOnly; SameSite=Strict

# ③ 终端/CI：签名（部署方开了 GATEWAY_REQUIRE_SIGNING 时的正路）
python3 -m admin.gateway --sign POST --path /api/act --body '{"action":"refresh"}'
curl -s -X POST localhost:8090/api/act -H "Authorization: <上一步的 header>" \
  -H 'Content-Type: application/json' -d '{"action": "refresh"}'
```

页面上有个令牌输入框（`id=op-token`）：填一次 → 点「握手」换 Cookie，
或直接让动作按钮把令牌放在**请求头**里。**页面里没有硬编码任何令牌** ——
那等于把钥匙印在门上（信号灯 5.8 在锁这条）。

**为什么不再支持「地址里带令牌」**：URL 会进浏览器历史、`Referer`、书签和任何一层
访问日志 —— 把钥匙挂在门上。这条同时进了信号灯（签名套 1.5：管理台不许再从
查询串收令牌）。

### 8.3 没设 `GATEWAY_OPERATOR_TOKEN` 时

落到可预测的内置默认值 `op_local_dev_token`：**本机能用，对外是漏洞**。
所以：

- `/api/v1/health` 匿名可读，但会带 `security.operator_token_default: true`；
- 管理台「接入网关」页的安全态势会**红色告警**（不是说明文字）；
- 信号灯 8.2 断言这条必须自报，8.3 断言还得给出补法。

治理面令牌与 agent 凭据的完整口径见
[AGENT-ONBOARDING.md §0.5](AGENT-ONBOARDING.md)。

### 8.4 与网关鉴权的**同一个**事实源

两边共用一个模块 `admin/gateway/auth.py`（`token_ok` / `resolve_operator_token`）。
共用一个而不是各写一份：两份实现迟早会分叉，而「鉴权有两份实现」
意味着有一个地方会先被绕过。
