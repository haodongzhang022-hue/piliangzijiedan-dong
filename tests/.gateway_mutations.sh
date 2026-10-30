#!/usr/bin/env bash
# 组 15：变异验证 —— 组 12/13/14 的断言**有鉴别力吗**。
#
# 做法：把断言驱动脚本（tests/.gateway_asserts.py）抽出来，在**变异过的副本**
# 上单独跑它。不在上面那套信号灯里直接做，是因为「变异 → 跑整套 → 整套里再变异」
# 会指数级放大（踩过：第一版这么写，10 分钟没跑完）。
set -u
cd "$(dirname "$0")/.."
ROOT="$PWD"
PY="${PY:-python3}"
DRIVER="$ROOT/tests/.gateway_asserts.py"
MUT="$(mktemp -d /tmp/gw_mut.XXXXXX)"
trap 'rm -rf "$MUT" "$DRIVER"' EXIT

# 从 test_agent_gateway.sh 里把驱动脚本原样抽出来（口径唯一源，不另存一份）。
# **每一份副本都要重新抽**：脚本里 `sys.path.insert(0, os.getcwd())`，
# 从 $ROOT 的副本里抽出来的那份 import 的是**原仓库**代码 ——
# 变异就变在空气里（踩过：5 发变异里 4 发假绿，全是这个原因）。
extract_driver() {  # extract_driver <目录>
  awk '/^"\$PY" - > "\$OUT" 2>&1 <<.PY.$/{f=1;next} /^PY$/{f=0} f' \
    "$1/tests/test_agent_gateway.sh" > "$DRIVER"
}
extract_driver "$ROOT"
[ -s "$DRIVER" ] || { echo "  ❌ 15.0 抽不出断言驱动脚本"; exit 1; }
echo "  ✅ 15.0 驱动脚本已抽出（$(wc -l < "$DRIVER") 行）"

run_in() {  # run_in <目录> <标签> → 驱动脚本输出（driver 从该目录重新抽）
  # 库**必须每次跑一份**：共用一个库的话，变异份会跟基线份（或上一发变异）
  # 看到同一批行（`self-a` 已注册 → 幂等返回 pending、坏地址那条被前面的注册吃掉），
  # **两发变异当场假绿**（踩过：15.2 报「转红」其实是上一发留下的库把断言搞崩了）。
  # 文件名也别叫 mut.sqlite3：驱动脚本会按 `$GATEWAY_DB + ".rules.json"` 写规则文件。
  local db; db="$MUT/runs/$2.sqlite3"; mkdir -p "$MUT/runs"
  extract_driver "$1"
  ( cd "$1" && GATEWAY_DB="$db" timeout 300 "$PY" "$DRIVER" 2>&1 )
}

if run_in "$ROOT" baseline | grep -q '^FAIL'; then
  echo "  ❌ 15.0b 基线就有 FAIL，下面的变异结论不可信"
  exit 1
fi
echo "  ✅ 15.0b 基线全 PASS（变异有对照）"

mutate() {  # mutate <tag> <说明> <替换脚本文件内容通过 stdin 传入>
  local tag="$1"
  local w="$MUT/w"
  rm -rf "$w"; cp -r "$ROOT" "$w" >/dev/null 2>&1
  rm -rf "$w/.git" "$w"/mut.sqlite3* "$w/.gateway"
  # 代码走**文件系统**（cwd=变异副本），库走**绝对路径**（每个副本一份）。
  # 想合一库就会互相污染：第一版这么干，5 发变异全部假绿（见 SECURITY.md §7.3）。
  # `env -u GATEWAY_RULES`：本机如果导出了规则文件（调试时常这么干），
  # 变异的「协议白名单」那条会被一条自定义 deny 规则提前挡住 → 变异假绿。
  # 变异跑的是**内置默认配置**，外部 env 一律清掉。
  # `env -u` 写在子 shell 里：`if ! ( ... )` 取反的是整个子 shell 的状态，
  # 不看 `env` 自己退没退成功。第一版把 `-u` 折到下一行还写成了独立命令，
  # 结果 `env` 只吃了第一个 `-u`、把第二个 `-u` 当命令执行 → 变异全没生效，
  # 而报告上「转红」的都是别的原因（踩过）。
  if ! ( cd "$w" && env -u GATEWAY_RULES -u GATEWAY_ALLOW_PRIVATE_ENDPOINT -u GATEWAY_REQUIRE_SIGNING "$PY" - ) ; then
    echo "  ❌ 15.$tag 变异点没找到（变异脚本失败）"; return
  fi
  local out; out="$(run_in "$w" "mut-$RANDOM")"
  # 只在调试时看完整输出：`GW_MUT_DEBUG=1 bash tests/.gateway_mutations.sh`
  if [ "${GW_MUT_DEBUG:-}" = "1" ]; then
    echo "--- 变异 $tag 的输出（尾部 20 行）---"
    echo "$out" | tail -20
    echo "---"
  fi
  # **崩溃也是红**：拆实现拆到断言脚本自己抛异常（比如注册 500 后下标取空），
  # 说明这条闸门确实被碰响了 —— 只是响的方式不好看。
  # 判据必须是「有没有 FAIL **或** 有没有崩」，只判 `^FAIL` 会把崩溃算成绿
  # （踩过两次：15.2–15.5 全是崩溃，却全报「仍全 PASS」）。
  # 判据顺序很重要：**崩溃排在「全 PASS」之前**。
  # 拆实现常常让断言脚本在中途抛异常（注册 500 → 下标取空），
  # 此时输出里有 PASS 也有 Traceback —— 先判 PASS 就会把它读成「仍全绿」。
  if echo "$out" | grep -qE 'Traceback'; then
    echo "  ✅ 15.$tag 拆掉即转红（断言脚本崩在这里：$(echo "$out" | grep -E '^[A-Za-z]*(Error|Exception)' | tail -1)）"
  elif echo "$out" | grep -q '^FAIL'; then
    echo "  ✅ 15.$tag 拆掉即转红（$(echo "$out" | grep -c '^FAIL') 条断言）"
  elif echo "$out" | grep -q '^PASS'; then
    echo "  ❌ 15.$tag 拆掉后仍全 PASS —— 这条闸门没有鉴别力"
  else
    # 既没 FAIL 也没 PASS，也不是 python 崩溃 —— 这次变异**没跑成**。
    # 当成「红」是自欺：那不是断言抓住了变异，是环境坏了。
    echo "  ❌ 15.$tag 没跑成（没输出断言结果，先查环境）"
  fi
}

# 15.1 地址闸门整个拆掉（注册路径 + 批量路径两处调用都去掉）
mutate "1 地址闸门整个拆掉" <<'PYM'
p = "admin/gateway/handlers.py"
s = open(p, encoding="utf-8").read()
before = s
s = s.replace('req["endpoint"] = self._check_endpoint(req["endpoint"])', 'pass')
s = s.replace('''req["endpoint"] = self._check_endpoint(req.get("endpoint"),
                                                       actor=actor)''', 'pass')
if s == before:
    raise SystemExit("注册路径的两处闸门调用没找到")
open(p, "w", encoding="utf-8").write(s)
PYM

# 15.2 只放松协议白名单（file:// 也能登记）。
# 用正则定位而不是整行字符串：这一行带注释/换行方式一变，字符串匹配就会
# 「变异点没找到」，而那时报告看起来像环境坏了（踩过）。
mutate "2 放开 file:// 协议" <<'PYM'
import re
p = "admin/gateway/safety.py"
s = open(p, encoding="utf-8").read()
s2, n = re.subn(r"ALLOWED_SCHEMES\s*=\s*\([^)]*\)",
                'ALLOWED_SCHEMES = ("http", "https", "file")', s, count=1)
if not n:
    raise SystemExit("白名单没找到")
open(p, "w", encoding="utf-8").write(s2)
PYM

# 15.3 预演不过地址闸门（预演说 allow、真写被拒）
mutate "3 预演不过闸门" <<'PYM'
p = "admin/gateway/handlers.py"
s = open(p, encoding="utf-8").read()
old = '            if err:'
if old not in s:
    raise SystemExit("预演标注点没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, '            if False:', 1))
PYM

# 15.4 审计链不串 prev_hash（每行都当链首）
# 定位用正则而不是整行字符串：`audit()` 里取上一行 hash 的那句一被重排，
# 字符串匹配就会「变异点没找到」，而报告看起来像环境坏了（G2 同一个坑）。
mutate "4 审计链不串 prev" <<'PYM'
import re
p = "admin/gateway/store.py"
s = open(p, encoding="utf-8").read()
s2, n = re.subn(r'prev = \(row\["hash"\][^\n]*\)', 'prev = ""', s, count=1)
if not n:
    raise SystemExit("prev 取值没找到")
open(p, "w", encoding="utf-8").write(s2)
PYM

# 15.6 链首不记起点（升级库上历史段整个脱锁）
mutate "6 链首不记起点" <<'PYM'
import re
p = "admin/gateway/store.py"
s = open(p, encoding="utf-8").read()
s2, n = re.subn(r'detail\["chain_anchor"\] = [^\n]*\n', 'pass\n', s, count=1)
if not n:
    raise SystemExit("chain_anchor 没找到")
open(p, "w", encoding="utf-8").write(s2)
PYM

# 15.7 预演不带规则清单（说「会怎样」不说「按哪几条算」）
mutate "7 预演不带规则清单" <<'PYM'
p = "admin/gateway/api.py"
s = open(p, encoding="utf-8").read()
old = '"rules": plan["plan"].get("rules") or []}'
if old not in s:
    raise SystemExit("预演 rules 没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, '"rules": []}', 1))
PYM

# 15.8 地址闸门按「ipaddress 口径」认 IP（简写回环地址就被放过去了）。
# 只把「字面量解析」退回 `ipaddress` 单一口径，白名单/元数据名单一律不动 ——
# 简写回环地址（`127.1` / `0x7f000001` / `2130706433`）就靠这一个函数区分，
# 所以这发变异就是 12.13 的鉴别力证明。
mutate "8 闸门按 ipaddress 口径认 IP" <<'PYM'
p = "admin/gateway/safety.py"
s = open(p, encoding="utf-8").read()
old = "    ip = _literal_ip(host)"
new = ("    try:\n"
       "        ip = ipaddress.ip_address(host)\n"
       "    except ValueError:\n"
       "        ip = None")
if old not in s:
    raise SystemExit("_literal_ip 调用点没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# 15.9 幂等命中被塞回 created（`created: 1` 无处对账）
mutate "9 幂等命中算成新建" <<'PYM'
# 把幂等分支整个关掉，让它掉回「追加进 created」——12.15/12.15b 就该转红。
p = "admin/gateway/handlers.py"
s = open(p, encoding="utf-8").read()
old = '            if out.get("idempotent"):'
new = '            if False:'
if old not in s:
    raise SystemExit("幂等分支没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# 15.5 审计自检恒绿（最像加固的假加固）
mutate "5 审计自检恒绿" <<'PYM'
p = "admin/gateway/store.py"
s = open(p, encoding="utf-8").read()
old = '        rows = self._q("SELECT * FROM audit ORDER BY seq LIMIT ?", (limit,))'
if old not in s:
    raise SystemExit("audit_verify 查询没找到")
new = ('        return {"ok": True, "checked": 0, "broken_at": None,'
       ' "reason": "", "head": ""}\n') + old
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# ---------------------------------------------------------------------------
# 组 16 的变异：密钥分级与出口脱敏。
# 这一组的断言全是「某条返回路径**没有**带明文」——而「没带」是最好造假的形状：
# 一个把输出抹空的实现也能全绿。所以下面每一发都配了反向约束
# （交付不能丢、人话不能抹），单拆某一侧必须转红。
# ---------------------------------------------------------------------------

# 16.11 出口脱敏整个不生效（`scrub()` 原样返回）
mutate "16.11 出口脱敏整个不生效" <<'PYM'
p = "admin/gateway/redact.py"
s = open(p, encoding="utf-8").read()
old = '''    top = max((TIERS.get(a, 0) for a in allow), default=0)
    if isinstance(obj, dict):'''
new = '''    return obj
    top = max((TIERS.get(a, 0) for a in allow), default=0)
    if isinstance(obj, dict):'''
if old not in s:
    raise SystemExit("scrub 入口没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# 16.12 注册响应不再把 `agent` 栏过一遍脱敏（回到「报告 = 一把钥匙」）
mutate "16.12 注册结果栏回到原样" <<'PYM'
p = "admin/gateway/handlers.py"
s = open(p, encoding="utf-8").read()
old = '        return {"ok": True, "agent": _redact_agent(agent), "verdict": verdict,'
new = '        return {"ok": True, "agent": agent, "verdict": verdict,'
if old not in s:
    raise SystemExit("注册返回没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# 16.13 盐出接口（`_redact_agent` 不再摘 `_signing_key_salt`）
mutate "16.13 盐出接口" <<'PYM'
p = "admin/gateway/handlers.py"
s = open(p, encoding="utf-8").read()
old = '    a.pop("_signing_key_salt", None)  # 盐：能拿去复算 HMAC，等于半个密钥\n'
if old not in s:
    raise SystemExit("摘盐那一行没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, "", 1))
PYM

# 16.13b 500 回显异常原文（回到 `f"{type(e).__name__}: {e}"`）
mutate "16.13b 500 回显异常原文" <<'PYM'
p = "admin/gateway/router.py"
s = open(p, encoding="utf-8").read()
old = '''    return Response(500, {
        "ok": False,
        "error": "网关内部错误（详情已记入审计，凭据 error_id 查）",'''
old2 = '''    return Response(500, {
        "ok": False,
        "error": "网关内部错误（详情已记入审计，凭 error_id 查）",'''
use = old if old in s else old2
new = '''    return Response(500, {
        "ok": False,
        "error": detail,'''
if use not in s:
    raise SystemExit("500 响应形状没找到")
open(p, "w", encoding="utf-8").write(s.replace(use, new, 1))
PYM

# 16.14 分级只看名字、不看值（于是任何未登记字段都按「人话」放行）
mutate "16.14 分级不看值" <<'PYM'
p = "admin/gateway/redact.py"
s = open(p, encoding="utf-8").read()
old = '''    if isinstance(value, str):
        if PLAIN_SECRET_RE.search(value):
            return "secret"'''
new = '''    if False:
        if PLAIN_SECRET_RE.search(value):
            return "secret"'''
if old not in s:
    raise SystemExit("按值判那段没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# 16.15 业务层自限拆掉（路由层挡住的那一问，这里必须自己站住）
mutate "16.15 业务层自限拆掉" <<'PYM'
p = "admin/gateway/handlers.py"
s = open(p, encoding="utf-8").read()
old = '''        if principal is None:
            return
        aid = getattr(principal, "agent_id", None)'''
new = '''        if principal is not None:
            return
        aid = getattr(principal, "agent_id", None)'''
if old not in s:
    raise SystemExit("_assert_message_owner 入口没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# 16.16 CLI 回到「默认打印明文」（`_out()` 不再脱敏）——13c.1/13c.3/13c.6 该转红
mutate "16.16 CLI 默认打印明文" <<'PYM'
p = "admin/gateway/__main__.py"
s = open(p, encoding="utf-8").read()
old = '''    reveal = _reveal() if allow_secret is None else bool(allow_secret)'''
new = '''    reveal = True'''
if old not in s:
    raise SystemExit("_out 里的 reveal 判据没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# 16.17 明文打印不留痕（`cli.secret.reveal` 不落审计）——13c.5 该转红
mutate "16.17 明文打印不留痕" <<'PYM'
p = "admin/gateway/__main__.py"
s = open(p, encoding="utf-8").read()
old = '''    try:
        gw.store.audit("cli", "cli.secret.reveal", str(subject),'''
new = '''    try:
        return
        gw.store.audit("cli", "cli.secret.reveal", str(subject),'''
if old not in s:
    raise SystemExit("_audit_reveal 的方法体没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM

# 16.18 出口中间件没挂上（`scrub_egress` 不注册）——16.17a 该转红
mutate "16.18 出口扫描没接上" <<'PYM'
p = "admin/gateway/api.py"
s = open(p, encoding="utf-8").read()
old = '''    @r.middleware
    def scrub_egress(req, nxt):'''
new = '''    def scrub_egress(req, nxt):'''
if old not in s:
    raise SystemExit("scrub_egress 注册点没找到")
open(p, "w", encoding="utf-8").write(s.replace(old, new, 1))
PYM
