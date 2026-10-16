# 信息契约（wire v1）与指令正则

> 面向：想让**脚本 / agent**（不是人）读管理台、驱动管理台的对接方。
> 触发：Issue #32「优化一下界面效果，并且得让 agent 好读取信息，信息明确可分辨，
> 尽量正则化，可以正则匹配绑定脚本。做好信息。」
> 实现：`admin/contract.py`（信息层）+ `admin/order.py`（指令正则层）。
> 人看的界面在 `docs/ADMIN-CONSOLE.md`；接协议在 `docs/AGENT-ONBOARDING.md`。

---

## 0. 这一层解决什么问题

原来的管理台是**给人看的**：HTML 里一堆表格、缩进、颜色。
人能补全语义（哪列是状态、这个数是好是坏、这块是不是缺数据），
**agent 读 JSON 读不到这些**，只能猜 —— 而猜错就是一次错误决策。

所以每页除了「给区块」，还有一份**机器读的投影**：

```
blocks  人看的（表格/键值/提示）
  ↓ 同一份数据，两次投影
facts   结构化事实 [{k, v, status, note}]
text    一行一条，`grep` / 正则直接切
regex   该页的正则模式抄本（想取哪个字段照抄）
cmds    该页可用动作（与 order 注册表同源）
```

**不写两遍数据**。谁改区块，信息层跟着变；不会出现「页面和接口说的不一样」
（第 2.3 / 4.2 组断言在锁这个）。

---

## 1. 三个入口，按你手上有多少带宽选

| 你要干嘛 | 用哪个 | 体量 |
|---|---|---|
| 全量（含 HTML 区块） | `GET /api/state` | 最大 |
| 只要信息层 | `GET /api/state?format=wire` | 小 |
| 窄带宽/移动端 | `GET /api/state?format=flat` | 小（去掉 blocks） |
| `grep` / `awk` | `GET /api/state.txt` | 纯文本 |
| `rg 'gateway'` | `GET /api/facts` | 一行一条 |
| 命令行 | `python3 -m admin --wire / --facts / --json` | — |

`?page=gateway,dispatch` 过滤页面。**过滤只筛渲染，不裁导航** ——
一次请求拿子集，但你仍知道全集长什么样（4.5 组断言）。

---

## 2. 文本契约（`format=wire` / `--wire`）

```
# 管理台 · 契约 v1          ← 第一行永远是这行（带版本），grep 它判协议
@@console
@@page overview status=off source=upstream ok=true valid=false
@@page gateway  status=ok  source=self     ok=true valid=true
@@endconsole

@@page gateway
@title 接入网关
@source self
@avail yes
@@section 接入总览
@kv 接入总览.agent 总数：0
@@note warn 注册表为空——还没有 agent 接进来。
@@table 准入规则 headers=规则 id|说明|准入状态|裁决 rows=5
@row deny-empty|缺 name/project/endpoint 的请求一律拒|retired|deny
@@cmd dispatch.scan POST /api/act
@@endpage
```

### 标记表

| 标记 | 位置 | 含义 |
|---|---|---|
| `# …` | 第 1 行 | 版本口头行，**永远是这一行** |
| `@@console` / `@@endconsole` | 全站 | 页清单区 |
| `@@page <key> status=… source=… ok=… valid=…` | 清单 / 页首 | 页头 |
| `@@endpage` | 页尾 | 页结束 |
| `@title` / `@source` / `@avail` | 页首 | 标题 / 来源类别 / 有没有源 |
| `@@section <标题>` | 节 | 一节开始 |
| `@kv <键>：<值>` | 节内 | 一条事实 |
| `@note <级别> <文本>` | 节内 | 提示（info / warn / error） |
| `@@table <标签> headers=a|b rows=N` + `@row a|b` | 节内 | 表格 |
| `@@cmd <动词> <方法> <路径>` | 节内 | 可执行动作 |

### 取值域（别猜）

```
status   ok | warn | error | off        ← 见 §4
source   self | upstream | none         ← 该页「该」从哪来，不是「此刻有没有」
ok       true | false
valid    true | false                   ← 该页的数据源此刻可不可连
@avail   yes | no
@note    info | warn | error
```

### 切分规则（一条正则就够）

```python
FACT_LINE = r"^@kv[ \t]+(?P<key>[^:：\n]+?)[ \t]*[:：][ \t]*(?P<value>[^\n]*)$"
```

三点要注意：

1. **全角/半角冒号都当分隔符**。值和键里都可能出现另一种冒号 ——
   `@kv 脏.a：键里有冒号: 值里有冒号：都有` 切出来是
   `key=脏.a`、`value=键里有冒号: 值里有冒号：都有`（2.1 组锁着）。
2. **值里的 `|` 转义成 `\|`**。`@row` 的单元格按**未转义**的 `|` 切。
3. **只用 `[ \t]` 和 `[^\n]`，别用 `\s` 和 `.`**。多行模式下 `\s` 会跨行吞，
   `@kv 键：`（空值）会把下一行吃成自己的值。这个坑踩过，有回归锁（M4）。

`@kv` 行只放值。说明性文字另起 `@note` 行 —— 把 `# note` 塞在值后面，
读起来像注释、解析起来是值的一部分，两边就不一致了（M1）。

### 切页：**别用 `split("@@page x")`**

`@@console` 段里的清单行也以 `@@page` 开头。一刀下去会切到清单里，
拿到**上一页**的内容（4.2 组就是被这个红的）。用契约自带的：

```python
from admin.contract import page_blocks
blocks = page_blocks(wire_text)      # {page: 该页正文}
```

Python 侧还可以直接反向解析：

```python
from admin.contract import facts_from_text, FACT_RE, PAGE_RE
facts = facts_from_text(wire_text)   # {"接入总览.agent 总数": "0", ...}
```

---

## 3. JSON 契约（`format=wire`）

```jsonc
{
  "wire": "admin.wire/v1",         // 版本
  "console": "admin-console",
  "ok": true,                      // 顶层 ok —— 自动化第一眼判这个
  "status": "ok",                  // 最差页的状态（有一页 error 就不是 ok）
  "revision": {"v": 1, "note": "增字段不升版；删/改字段名才升 v2"},
  "nav":  [{"page": "gateway", "title": "接入网关", "status": "ok",
            "ok": true, "source": "self", "valid": true}],
  "pages": [{
     "page": "gateway", "title": "接入网关", "desc": "…", "order": 30,
     "status": "ok", "ok": true, "source": "self", "available": true,
     "facts": [{"k": "接入总览.agent 总数", "v": "0", "status": "warn", "note": "…"}],
     "text":  "@@page gateway\n…",     // 该页的 wire 文本
     "regex": {"接入总览.agent 总数": 0},
     "cmds":  [{"verb": "dispatch.scan", "section": "调度控制", "desc": "…"}],
     "crashed": null,
     "blocks": [ … ]                 // format=flat/wire 时不带
  }],
  "facts": [{"page": "gateway", "k": "…", "v": "…", "status": "…"}],
  "summary": {"pages": 8, "by_status": {"ok":2,"warn":0,"error":0,"off":6}, "facts": 26},
  "actions": [{"action": "refresh", "desc": "…", "needs_source": false, "line": "refresh  # …"}],
  "order": {"grammar": {…}, "registry": [ … ]}    // 见 §5
}
```

**顶层 `ok` 的含义**：只要有一页 `status=error`，顶层就是 `ok:false`。
「部分坏了」不报绿（M3）。单页崩了也不会带崩整台 —— 那页变成一条 error 提示，
其余页照常（3.4）。

---

## 4. 四态 `status`：这是**语义**，不是颜色

| status | 人看 | 内含 |
|---|---|---|
| `ok` | 正常 | 该有数据，也有数据 |
| `warn` | 有缺口 | 有数据但空（0 行）／库没建表 |
| `error` | 异常 | **该有却没有**：页面渲染炸了 |
| `off` | 未启用 | 本来就不打算有（无源，且不依赖上游） |

两个最容易混的地方，分开写了：

- **`off` vs `error`**：`off` 是「还没接上」，`error` 是「接上了但坏了」。
  混成一个词，agent 会把「还没接上」当成「出故障」，或反过来。
- **空表 = `warn`，不是 `ok`**。「0 行」和「有 10 行」不该看起来一样（M2）。

`source` 是**声明的来源类别**，不随当下连没连上变：

- `self` = 本仓自持（接入网关、交付物）——**无源时仍然是 `ok`**（3.2）
- `upstream` = 该来自上游 `dongjiagoushi`，没连上时 `status=off`
- `none` = 不来自任何地方

「该来自哪」和「此刻有没有」是两件事。混成一个字段，就没法区分
「这页本来就不依赖上游」和「这页依赖上游但上游没接」。

---

## 5. 动作指令：正则驱动的控制面

### 5.1 一行指令

```
<域>.<动词> [--key=value | --key value | --flag | payload={json}] [# 注释]
```

单段动词仅限 `refresh`（`order.FLAT_VERBS`，显式列出，不做宽松兜底）。

```bash
curl -s localhost:8090/api/act -H 'Content-Type: application/json' \
  -d '{"line": "dispatch.scan --drain  # 扫完顺手放行"}'
```

两种 body 形态，一个白名单：

```jsonc
{"action": "dispatch.scan", "payload": {"dry": true}}   // 结构化
{"line":   "dispatch.scan --payload={\"dry\": true}"}    // 指令行
```

### 5.2 解析器**接受的**写法

| 写法 | 结果 args |
|---|---|
| `dispatch.scan` | `{}` |
| `dispatch.scan --drain` | `{"drain": true}` |
| `dispatch.scan --port 8080` | `{"port": 8080}` |
| `dispatch.scan --port=8080` | `{"port": 8080}` |
| `dispatch.scan --comment="a b"` | `{"comment": "a b"}` |
| `dispatch.scan payload={"n": 3}` | `{"n": 3}` |
| `dispatch.scan` + `  # 注释` | `comment="注释"` |
| `refresh --x --` | `{"x": true}`（孤立 `--` 收下并忽略） |
| `dispatch.scan payload={"a": "b # c"}` | `{"a": "b # c"}`（引号里的 `#` 不是注释） |

### 5.3 解析器**拒绝的**写法（400）

```
rm -rf /                    ← 不是点分动词形态
gc-collect                  ← 不在 FLAT_VERBS 里的单段动词
dispatch.scan | cat         ← shell 元字符
dispatch.scan; rm -rf /     ← 同上
dispatch.scan && x          ← 同上
dispatch.scan $(x)          ← 同上
dispatch.scan > /tmp/f      ← 同上
noVerbHere                  ← 没有动词
```

挡住的判据是「**能不能拼出第二条命令**」，不是「长得像危险符号」——
所以 `{` `}` `[` `]` **不算**元字符（`payload={"n": 1}` 要用它们）。

### 5.4 失败必须**可区分**（这是本层的核心）

| 情况 | code | 回显 | 含义 | 该怎么办 |
|---|---|---|---|---|
| 语法错 | `400` | `grammar` | **不是一条指令**（你写错了） | 改指令 |
| 不在白名单 | `403` | `allowed` | **是一条指令，但不许做**（你不该做） | 换动作 |
| 无源 | 无 `code` | — | 语法对、权限对，但**没有可执行的对象** | 接线上游 |
| **未建表** | 无 `code` | `uninitialized: true` + `hint` | 上游接了，但**运行态的库还没初始化** | 跑 `init_schema()` |

四类必须给出**不同**的 `error` 文本（6.1 组在锁）。混成同一个错误码，
调用方就得靠猜 —— 而「猜是语法问题还是权限问题」会让重试策略写错。

**第四类（未建表）是后补的，值得说一下为什么补**：原先的「无源」这一类会把
「上游就没接上」和「上游接上了但库没建表」混成一类。这两者的**修法正好相反** ——
前者要去接线上游，后者只要跑一次 `init_schema()`。管理台页面上早就分开了（`db_uninit`
与无源各自措辞），但**动作面漏了**：`dispatch.scan` 在有源未建表时返回原始
`OperationalError: no such table`，调用方无从判断该去接线还是该去建表。
现在它会带 `uninitialized: true` + 明确 `hint`。

> 判据与页面同源：`no such table` / `does not exist` 视为「未建表」（`admin/source.py`
> 的 `db_uninit` 用的是同一批措辞）。**判据放两处就会有朝一日不一致**，所以两边都留了
> 注释指向对方；真到要改的时候，两处一起改。

HTTP 状态码与 body 里的 `code` **一致**：400 就是 400，403 就是 403。
「HTTP 200 但 body 里说 403」会让只看状态码的客户端把失败读成成功（M11）。

### 5.5 动作注册表（你要的正则都在这）

```bash
curl -s localhost:8090/api/cmds        # 或 python3 -m admin --cmds
```

```jsonc
{
  "grammar": {
    "form": "<verb> [--key=value | --key value | payload={json}] [# comment]",
    "verb": "[a-z][a-z0-9_]*(?:\\.[a-z][a-z0-9_]*)+",
    "example": ["dispatch.scan", "refresh  # 清缓存", "…"],
    "response": {"ok": true, "verb": "dispatch.scan", "result": {}},
    "errors": {"400": "看不懂的指令（附 grammar）", "403": "动作不在白名单"}
  },
  "registry": [{
    "verb": "dispatch.scan", "desc": "触发上游调度中枢扫一轮事件源",
    "method": "POST", "http": "/api/act",
    "example": "dispatch.scan  # 触发上游调度中枢扫一轮事件源",
    "curl": "curl -s -X POST $BASE/api/act -H 'Content-Type: application/json' -d '{\"action\": \"dispatch.scan\"}'",
    "regex": {
      "argv":      "^[ \\t]*dispatch\\.scan[ \\t]*(?P<argv>(?:[^#\\n]*?))[ \\t]*(?:#[ \\t]*(?P<comment>.*))?[ \\t]*$",
      "fullmatch": "^[ \\t]*dispatch\\.scan[ \\t]*(?:(?:…)[ \\t]*)*(?:#[^\\n]*)?[ \\t]*$",
      "verb":      "^[ \\t]*(?P<verb>dispatch\\.scan)(?![\\w.-])",
      "comment":   "#[ \\t]*(?P<comment>[^\\n]*)$"
    }
  }]
}
```

**这些正则与解析器同结论**：合法行不漏、越界行不放（5.5 组对同一批样例
同时跑正则和解析器，要求两边答案一致）。动词用 `(?![\\w.-])` 钉死，
`dispatch.scanX` 这类前缀绕过会被拒。

拿 `argv` 在你自己的语言里抓参数：

```bash
echo 'dispatch.scan --port 8080  # 扫一轮' \
  | grep -oP '^[ \t]*dispatch\.scan[ \t]*\K[^#]*'
# → --port 8080
```

---

## 6. 自持页：`接入网关` 的准入裁决

`gateway` 页不依赖上游，它读本仓自持的 `.gateway/gateway.sqlite3`。
准入规则是**数据**，可读可换：

```bash
python3 -m admin --json | python3 -c "
import json,sys
d=json.load(sys.stdin)
p=[x for x in d['pages'] if x['page']=='gateway'][0]
print(p['text'])"
```

规则里有两个硬约束，写在代码里不只写在文档里（6b 组在锁）：

1. **`then.state` 只能是 `active` / `pending`**。写别的（`retired` 等）
   一律归一到 `pending`，并在裁决结果里带 `state_normalized: true` **报告**出来。
   静默生效比报错更糟 —— 规则文件是人对的，写错了得让人知道。
   `then.admit=false` 的拒绝规则**不写 `state`**：拒就是不建记录，没有目标状态。
2. **同名幂等以 `name` 为键，跨项目成立**。它挡的是「重跑同一条批量注册」
   这种最常见的误操作；同一个名字在两个项目各注册一次，那才是真的制造重复身份。
   跨项目重名时返回里会说明既有 `project` 是哪个。

裁决结果自解释，不只说「拒了」，还说「哪条规则拒的」：

```jsonc
{"admit": true, "state": "pending", "rule": "review-external",
 "reason": "其余外部 agent 进待验，等人工/流程激活（默认不假绿）",
 "degraded": false, "state_normalized": false,
 "stages": [{"rule": "deny-empty", "hit": false}, …, {"rule": "review-external", "hit": true}]}
```

---

## 7. 信号灯与变异

```bash
bash tests/test_agent_contract.sh      # 7 组 38 条
```

```
1 契约形状      标记齐全、页头配对、取值域、顶层 ok 由最差页决定
2 文本可切分    脏值（冒号/竖线/空值/反引号）、**别用 split 切页**
3 不许假绿      无源=off、自持页不受上游影响、空表=warn、页面崩=error
4 四种投影      HTML / wire / text / flat 来自同一份数据；过滤不裁导航
5 指令正则      14 正例 + 7 反例 + 往返 + **正则与解析器同结论**
6 动作面        语法错/越权/无源三类可区分；页面动作 ⊆ 白名单
6b 规则层       state 归一化 + 报告；幂等按名跨项目
7 降级          管理台自己坏了也要有形状（真起端口验 400/403/404）
```

### 15 发变异，全部 RED（拆掉即转红）

| # | 拆掉什么 | 被哪条抓住 |
|---|---|---|
| M1 | `@kv` 行加回 `# note`（text↔facts 脱钩） | 2.3 / 4.2 |
| M2 | 空表也算 ok | 3.3 |
| M3 | 顶层 ok 恒真 | 1.6 / 3.4 |
| M4 | 事实行用 `\s`（空值吞下一行） | 2.1 |
| M5 | 切页不砍 `@@console` | 4.2b |
| M6 | 页面崩溃不标 error | 3.4 |
| M7 | 白名单外也回 grammar（两层混） | 6.1 |
| M9 | 放行单段动词（`rm` 进语法层） | 5.1 / 6.1 / 7.2 |
| M10 | 对外正则放开元字符约束 | 5.5 |
| M10b | 拆掉 `_VAL` 的元字符排除 | 5.1 / 5.4 |
| M11 | HTTP 忽略 `code`（200 装成功） | 7.2 |
| M12 | 无源页不标 off | 3.1 |
| M13 | 页状态忽略 error 提示 | 3.4 |
| M14 | 违规 `then.state` 不归一 | 6b |
| M15 | 幂等退回「同名同项目」 | 6b.5 |

### 两处「断言正确 ≠ 有鉴别力」（记下来免得下一位重踩）

**① M5 起初是绿的。** 判据是「切出来的页集合 == 页清单」——
但当前产出的清单与正文**完全同集**，所以「不砍 `@@console`」也能得到同样结果。
断言写得对不对？对。锁住东西了吗？没有。
修法是**构造分歧点**：加一条用 `?page=` 过滤的样例 —— 过滤后正文只剩子集、
清单仍是全量，「把清单切进来」当场现形（4.2b）。

**② 「入口元字符预检」整段被删了。** 我加了一道预检，变异它信号灯不红 ——
因为 `leftover`（token 残渣检查）已经挡住了全部样例。那说明它是**冗余**的，
而冗余的守卫只是**没被任何断言证过**的代码。删掉，只留一处能证伪的
（`_VAL` 的词法排除）。宁可少一层，也要每一层都能被拆掉验红。

---

## 8. 已知边界（不假装没有）

| 边界 | 现状 | 该去哪补 |
|---|---|---|
| 契约稳定性 | 只有 `wire` 字段标了版本；字段增删还没走 deprecation | 真要对外发布时加 `deprecated` 清单 + 变更日志 |
| `regex` 自动生成 | 只按 `@kv <键>：<值>` 一条模式给，语义化模式要人写 | 需要更细时在页面里显式声明 |
| 动作参数校验 | 解析器不校验参数**含义**（`--port` 是不是数字只做弱转） | 需要时在 `ACTION_META` 里声明 schema |
| 指令无鉴权 | 与网关同源问题，定位是本机/内网 | 前置反向代理 + 令牌 |
| `@@table` 嵌套结构 | 只支持扁平行，不支持分组行 | 需要时加 `@@group` |
| 文本体量 | 全量 wire 文本随页数线性长 | 用 `?page=` 过滤 |

---

## 9. 一页 checklist（新加子页面时照这个做）

- [ ] `admin/subpages/<key>.py` 导出 `PAGE`，`builder(ctx) -> Block[]`
- [ ] `source=` 声明来源类别（`self` / 留空=upstream）
- [ ] 空数据用 `note(level="warn")` 说明缺什么，**别留白**
- [ ] 给 `table(..., title="…")` —— 信息层会用它做键名
      （`gateway.注册表.rows` 比 `gateway.table3.rows` 有意义得多）
- [ ] 想暴露动作就加 `toolbars()`，并在 `console.ACTIONS` 里登记
- [ ] 跑 `bash tests/test_agent_contract.sh` —— 契约形状、切分、投影一致性自动覆盖
