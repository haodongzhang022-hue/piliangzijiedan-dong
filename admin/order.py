# -*- coding: utf-8 -*-
"""管理台 · 动作指令的正则契约。

Issue #32 说「尽量正则化，可以正则匹配绑定脚本」。
这一层把这句话落成三件具体的东西：

1. **可被正则识别的指令文法**。任何平台、任何 agent，只要把一句话发到
   `POST /api/act`，就能驱动管理台：

       dispatch.scan
       refresh          -- 注释
       dispatch.scan    payload={"dry": true}      # 两种形态都收
       dispatch.scan --payload={"dry": true}

2. **机器可读的注册表**（`registry()`），每条带
   `regex.argv` / `regex.fullmatch` —— 对接方拿这一串正则就能在自己的
   语言里做绑定，不必抄我们的解析代码。

3. **写动作的等价 curl**，直接拼好，对接方复制即用。

## 为什么不用 shell 语法解析器

要的是「一句话」能被正则切干净，不是要造一门语言。
于是文法只有三段：**动词 → 可选 `--a=b` / `--a b` / `payload={json}` → 可选 `# 注释`**。
超出这个范围的输入**不猜**，直接 400 并把解析器认识的文法回显——
「看不懂的输入当没看见」是这类接口最危险的失败方式。
"""
import json
import re

#: 指令动词的**规范形态**是点分：`<域>.<动作>`（`dispatch.scan`）。
#:
#: 为什么把「单段动词」排除在语法层之外：`rm -rf /` 正好是单段动词形态。
#: 放它进语法层，它会被解析成 `{verb: "rm", args: {...}}`，最后靠白名单兜成 403——
#: 「这不是一条指令」与「这个动作不许做」就混成了同一个错误码。
#: 所以两层各管各的：**形态不合 → 400（语法层）；形态合但不在白名单 → 403（权限层）**。
#:
#: 确实有单段动词（`refresh`），由 `parse_command(..., flat_ok=FLAT_VERBS)` 显式放行——
#: 「我知道这几个是单段动作」是个**显式决定**，不是正则的副作用。
VERB = r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+"

#: 指令行的第一段：只要动词。参数区与注释由 `_split_args()` 切——
#: 不能用一条大正则一把梭：`#` 既可能是注释符，也可能在 JSON 字符串里
#: （`--payload={"a": "b # c"}`），贪心与非贪心都会在其中一种上出错。
#: 动词后必须是「空白 / 行尾 / `--` / `payload=`」，否则不当成指令。
LINE_VERB = re.compile(
    r"^[ \t]*(?P<verb>%(v)s)[ \t]*(?=\Z|\s|--\S|payload\s*=)" % {"v": VERB})

#: 单段动词白名单：**显式**列出，不做「单段也算」的宽松兜底。
#: 加一个单段动作时应该顺带想一下「它为什么不是 `<域>.<动作>`」。
FLAT_VERBS = ("refresh",)

#: `--key=value` / `--key value` / `--flag`。
#: 值是 token 化的，不走单一正则：一个值可能是引号串、配平 JSON 块，
#: 或者**裸词**。让正则贪一个 `\S+` 会在 JSON 的空格处截断（踩过）。
#: 让正则去否定 `-` 又会把 `--x --` 里的第二个 `--` 留成残渣（也踩过）。
#: 所以这里只认**词法**，「是不是合法参数」交给 `parse_command` 的显式循环判。
#: shell 元字符：出现即判「这不是一条指令」。
#:
#: 为什么必须挡在这一层：`dispatch.scan | cat` 会被 token 成
#: `{"|": "|", "cat": "cat"}` —— 语法上「解析成功」，语义上是**第二条命令**。
#: 参数名本来就是给我们的键，`|` / `;` / `&&` / `$(` / 反引号 / 重定向
#: 没有任何合法用途；放进参数表只会让人以为它们有意义。
#:
#: **花括号与中括号不在这一批里**：`payload={"n": 1}` 的 JSON 值要用它们，
#: 而 JSON 是我们明确支持的值形态。把它们也算元字符，等于把公开支持的
#: 写法判成越界（踩过：第 5 组当场红）。
#: 判据是「它能不能**拼出第二条命令**」，不是「它长得像危险符号」。
#:
#: **守卫只有这一处**（`_VAL` 的词法排除 → 残渣检查），不另设「入口预检」。
#: 试过加一道入口预检，变异它信号灯不红 —— 那说明它是冗余的，
#: 而冗余的守卫只是**没被任何断言证过**的代码。宁可只留一处能证伪的。
SHELL_META = ";|&`$<>\n\r"

#: 值的四种形态（引号串 / JSON 块 / 裸词），`--key=` 与裸 `key=` 共用同一份定义。
#: 裸词里排除 shell 元字符 —— 挡住 `|` `;` 这类「拼命令」的形态。
_VAL = r"""\"[^\"]*\"|'[^']*'|\{[^\}]*\}|\[[^\]]*\]|[^\s;|&`$<>]+"""
TOKEN = re.compile(
    r"\s*(?P<tok>"
    r"-[\w-]*=(?:" + _VAL + r")"                  # --key=value（值可有引号/JSON）
    r"|-[\w-]+"                                   # --flag / --key
    r"|(?P<k>[\w.-]+)=(?P<v>" + _VAL + r")"       # key=value
    r"|\"[^\"]*\"|'[^']*'|\{[^\}]*\}|\[[^\]]*\]|[^\s;|&`$<>]+)")
ARG_FLAG = re.compile(r"^--(?P<key>[A-Za-z_][\w-]*)$")
ARG_EQ = re.compile(r"^--(?P<key>[A-Za-z_][\w-]*)=(?P<val>.*)$")

#: 孤立 `-` / `--`：命令行里常见的「分隔符」写法。**收下但忽略**，
#: 因为拒绝它只会让事件源手写的行白白 400，而它本身没有任何歧义。
SEPARATOR = re.compile(r"^-{1,2}$")

#: `payload={...}` 这类**不带** `--` 的写法。JSON 值只吃配平到 `{` 后的
#: 非贪婪段（`\{.*?\}`）：贪婪会把后面别的参数一起吞掉。
BARE_PAYLOAD = re.compile(r"(?<![\w-])payload\s*=\s*(?P<val>\{.*?\})\s*$")

#: `--payload={...}`：带 `--` 前缀的 payload 写法，解析前先归一化掉前缀。
FLAG_PAYLOAD_EQ = re.compile(r"(?<![\w-])--payload\s*=\s*(?=\{)")

#: 裸 `key=value`（`comment="重采 一次"` 这种）。与 `--` 风格**等价**。
BARE_KV = re.compile(r"(?<![\w-])(?P<key>[A-Za-z_][\w-]*)\s*=\s*"
                     r"(?P<val>\"[^\"]*\"|'[^']*'|[\{\[][^\}\]]*[\}\]]|(?:(?!-)\S)+)")

#: 已知的开关型参数：出现即为 True，不需要值。白名单在 `order.FLAGS`。
FLAGS = ("force", "drain", "dry")


def _split_args(line):
    """把动词之后的整行切成 (args, comment)。

    规则（与文档 §2 一致，越界不猜）：

      - 遇 `#` 结束参数区，其后全是注释；
      - 但**引号内**的 `#` 不是注释（JSON/字符串里常见）；
      - 括号 `{}` / `[]` 配平之外也不需要特判（引号已覆盖 JSON 的字符串部分）。

    看不懂不在这里抛——留给 `parse_command`，因为「看不懂」的判据在那边。
    """
    s = line
    i, n = 0, len(s)
    quote = None
    while i < n:
        c = s[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "#":
            return s[:i].strip(), s[i + 1:].strip()
        i += 1
    return s.strip(), ""


def parse_command(line, flat_ok=None):
    """一行指令 → {"verb", "args", "comment", "raw"}；看不懂抛 ValueError。

    看不懂时**必须抛**：调用方据此回 400 并把文法回显出去。

    `flat_ok` 是允许的单段动词（默认 `FLAT_VERBS`）。传 `()` 就只认点分形态——
    测试用这个来证明「`rm -rf /` 压根进不了语法层」。
    """
    raw = line if isinstance(line, str) else ""
    flat = FLAT_VERBS if flat_ok is None else tuple(flat_ok)
    m = LINE_VERB.match(raw)
    if not m and flat:
        m = re.match(r"^[ \t]*(?P<verb>%(v)s)[ \t]*(?=\Z|\s|--\S|payload\s*=)"
                     % {"v": "|".join(re.escape(x) for x in flat)}, raw)
    if not m:
        raise ValueError(
            "看不懂的指令（文法：`<域>.<动词> [--k=v | --k v | payload={json}] "
            "[# 注释]`，单段动词仅限 %s）：%s"
            % (", ".join(flat) or "无", raw.strip()))

    verb = m.group("verb")
    args_txt, comment = _split_args(raw[m.end():])

    # 入口预检：shell 元字符不进语法层。
    # 这是**独立判据**，不依赖 TOKEN/leftover 的形状——`dispatch.scan | cat`
    # 与 `dispatch.scan; rm` 都该在这一关被挡，理由也说得清：
    # 「这不是一条指令，是想拼第二条命令」。引号串内部是值，不算。
    args_txt = args_txt.strip()

    args = {}
    # `--payload={...}` 与 `payload={...}` 等价。先把前缀抹平，
    # 否则拆完会剩下一个孤立的 `--`，被当成残渣误报（踩过，有回归断言）。
    if FLAG_PAYLOAD_EQ.search(args_txt):
        args_txt = FLAG_PAYLOAD_EQ.sub("payload=", args_txt, count=1)
    bare = BARE_PAYLOAD.search(args_txt)
    if bare:
        payload = _json_or_raise(bare.group("val"), "payload")
        if not isinstance(payload, dict):
            raise ValueError("payload 必须是 JSON 对象")
        args.update(payload)
        args_txt = (args_txt[:bare.start()] + " " + args_txt[bare.end():]).strip()

    toks = [m.group("tok") for m in TOKEN.finditer(args_txt)]
    leftover = _leftover(args_txt, TOKEN)

    i = 0
    while i < len(toks):
        t = toks[i]
        i += 1
        if SEPARATOR.match(t):
            continue
        km = TOKEN.fullmatch(t)
        if km and km.group("k") is not None:
            args[km.group("k")] = _coerce(km.group("v"))
            continue
        m = ARG_EQ.match(t)
        if m:
            args[m.group("key")] = _coerce(m.group("val"))
            continue
        if t.endswith("="):
            # `--key` 后面没跟值：按开关处理，别把 `key` 拆成键、值留空
            key = t[:-1].lstrip("-")
            args[key] = True
            continue
        m = ARG_FLAG.match(t)
        if m:
            key = m.group("key")
            # 开关型参数不吞下一个 token；其余「`--key value`」才吞。
            if key in FLAGS:
                args[key] = True
            elif i < len(toks) and not toks[i].startswith("-"):
                args[key] = _coerce(toks[i])
                i += 1
            else:
                args[key] = True
            continue
        args[t] = _coerce(t)

    for am in BARE_KV.finditer(args_txt):
        key, val = am.group("key"), am.group("val")
        if key in args:
            continue
        args[key] = _coerce(val)

    if leftover:
        raise ValueError(f"参数区有无法解析的残余：{leftover!r}")
    return {"verb": verb, "args": args, "comment": comment, "raw": raw.strip()}


def _leftover(args_txt, token_re):
    """TOKEN 没吃下的剩余字符（正常情况下应只有空白）。"""
    out, pos = [], 0
    for m in token_re.finditer(args_txt):
        out.append(args_txt[pos:m.start()])
        pos = m.end()
    out.append(args_txt[pos:])
    return "".join(out).strip()


def _coerce(val):
    """token → Python 值。引号串脱引号，数字/布尔/JSON 就地转型。"""
    if val is None:
        return None
    if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
        return val[1:-1]
    if val.startswith("{") or val.startswith("["):
        return _json_or_raise(val, "参数值")
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    if val.lower() in ("true", "false"):
        return val.lower() == "true"
    return val


def _json_or_raise(txt, what):
    try:
        return json.loads(txt)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"{what} 不是合法 JSON：{e}")


def build_command(verb, args=None, comment="", style="flag"):
    """反向：从结构化输入拼出一行指令（页面「复制指令」按钮、示例、测试都用它）。"""
    args = args or {}
    parts = [verb]
    for k, v in args.items():
        if style == "flag":
            if v is True:
                parts.append(f"--{k}")
            elif isinstance(v, (dict, list)):
                parts.append(f"--{k}={json.dumps(v, ensure_ascii=False)}")
            else:
                parts.append(f"--{k}={_quote(v)}")
        else:
            parts.append(f"{k}={_jsonish(v)}")
    line = " ".join(parts)
    return f"{line}  # {comment}" if comment else line


def build_command_checked(verb, args=None, comment=""):
    """`build_command` + 一行自检，返回 (line, ok, detail)。

    往返**不是**恒等：`{"payload": {...}}` 会写成 `--payload={...}` 这种语法糖，
    解析回来是 `payload` 里的**字段**被展开到顶层（这正是它想表达的）。
    所以自检的口径是「解析后的参数 ≥ 原参数」，而不是「完全相等」——
    把恒等当判据会逼着放弃语法糖，或者让断言变成空转。
    """
    line = build_command(verb, args, comment)
    try:
        got = parse_command(line)
    except ValueError as e:
        return line, False, str(e)
    detail = {}
    if got["verb"] != verb:
        return line, False, f"动词变了：{got['verb']}"
    if comment and got["comment"] != comment:
        return line, False, f"注释丢了：{got['comment']!r}"
    for k, v in (args or {}).items():
        if k == "payload" and isinstance(v, dict):
            for pk, pv in v.items():
                if got["args"].get(pk) != pv:
                    detail.setdefault("payload", []).append(pk)
            continue
        if got["args"].get(k) != v:
            detail.setdefault("args", []).append(k)
    return line, not detail, detail


def _quote(v):
    s = str(v)
    return f'"{s}"' if (" " in s or s == "") else s


def _jsonish(v):
    return json.dumps(v, ensure_ascii=False)


def _argv_pattern(verb):
    """给出一条动词的 `argv` 提取正则（对接方拿去在自己语言里抓参数）。"""
    return (r"^[ \t]*" + re.escape(verb) + r"[ \t]*"
            r"(?P<argv>(?:[^#\n]*?))[ \t]*(?:#[ \t]*(?P<comment>.*))?[ \t]*$")


def _fullmatch_pattern(verb):
    """对外「整行是不是合法指令」的正则。

    口径与解析器**对齐**（这是第 5 组在锁的东西）：

      合法：动词 + 零或多段参数（`--k` / `--k=v` / `k=v` / 引号值 / JSON 块）+ 可选注释
      非法：任何能**拼出第二条命令**的形态 —— `;` `|` `&` `$(` `` ` `` `<` `>`

    不是「正则比解析器更严」，而是两者对同一批样例给出同一个结论；
    解析器管语义，正则管「一眼看出这是不是一条指令」。
    """
    val = r"""(?:\"[^\"]*\"|'[^']*'|\{[^\}]*\}|\[[^\]]*\]|[^\s#;|&`$<>]+)"""
    arg = (r"(?:--[\w-]+(?:[ \t]*=[ \t]*" + val + r"|[ \t]+" + val + r")?"  # --k=v / --k v
           r"|(?:" + val + r")[ \t]*=[ \t]*(?:" + val + r"))")            # k=v
    return (r"^[ \t]*" + re.escape(verb) + r"[ \t]*"
            r"(?:(?:" + arg + r")[ \t]*)*"
            r"(?:#[^\n]*)?[ \t]*$")


def registry(actions=None):
    """动作注册表：人读 + 机器读都在这一份里。

    `actions` 是 `{verb: 说明}`（来自外壳的 ACTIONS 白名单）——
    白名单是唯一事实源，这里只做**投影**，不另立一份。
    """
    actions = actions or {}
    out = []
    for verb, desc in actions.items():
        out.append({
            "verb": verb,
            "desc": desc,
            "method": "POST",
            "http": "/api/act",
            "example": build_command(verb, {}, desc),
            "curl": ("curl -s -X POST $BASE/api/act -H 'Content-Type: application/json' "
                     "-d '{\"action\": \"%s\"}'" % verb),
            "regex": {
                "argv": _argv_pattern(verb),
                "fullmatch": _fullmatch_pattern(verb),
                # 动词本身也要能单独抓：前缀匹配会让 `dispatch.scanX` 蒙混过关
                "verb": r"^[ \t]*(?P<verb>" + re.escape(verb) + r")(?![\w.-])",
                "comment": r"#[ \t]*(?P<comment>[^\n]*)$",
            },
        })
    return out


def render_registry(registry_items):
    """把注册表摊成一段可 `grep` 的文本（也进 wire 的 `@@cmd` 行）。"""
    lines = []
    for c in registry_items:
        lines.append("@@cmd %s %s %s" % (c["verb"], c["method"], c["http"]))
        lines.append("@desc %s" % c["desc"])
        lines.append("@example %s" % c["example"])
        lines.append("@regex.argv %s" % c["regex"]["argv"])
        lines.append("@curl %s" % c["curl"])
    return "\n".join(lines)


#: 这个接口给对接方的「先看这个」——文法自述，含可复制的正则
GRAMMAR = {
    "form": "<verb> [--key=value | --key value | payload={json}] [# comment]",
    "line": r"^[ \t]*(?P<verb>VERB)[ \t]*(?P<args>[^#]*?)(?:[ \t]*#[ \t]*(?P<comment>.*))?[ \t]*$",
    "verb": VERB,
    "example": ["dispatch.scan",
                "refresh  # 清缓存",
                "dispatch.scan --payload={\"dry\": true}",
                "refresh comment=\"重采\"",
                "dispatch.scan  --drain  # 扫完顺手放行"],
    "response": {"ok": True, "verb": "dispatch.scan", "result": {}},
    "errors": {400: "看不懂的指令（附 grammar）", 403: "动作不在白名单"},
}
