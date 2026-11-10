# -*- coding: utf-8 -*-
"""Agent 网关 · 存储层。

自持一个 sqlite 库，**不依赖上游 dongjiagoushi** 的任何表/模块——
这正是「解耦」的物理形态：网关的注册表是自己的，不是上游的一部分。

五张表：

    agents        注册表：一个 agent 一行，含状态、准入批次、能力声明
    subscriptions 触发订阅：agent × 事件类型 × 匹配条件
    messages      消息队列：网关投给 agent 的消息 + 投递/确认状态
    audit         审计流水：append-only，改不动、删不掉（对齐本仓 M5 纪律）
    meta          网关自身配置（目前只放 operator 令牌的哈希与轮换时间）

设计口径：
  - 状态机收敛在 `AGENT_STATES`，非法跃迁硬拒（不静默改状态）；
  - 审计 append-only：只 INSERT，没有 UPDATE/DELETE 入口；
  - 「注册表是数据不是代码」——500 个 agent 靠 rules 批量写进来，不靠改源码；
  - **凭据只存哈希**（`auth.hash_secret`），明文只在签发时回一次；
    轮换写新哈希、吊销写空串——「空」表示不可认证，不等于「密钥是空串」。
"""
import hashlib
import hmac
import json
import os
import re
import sqlite3
import threading
import time
import uuid

from . import auth as _auth

# 生命周期：注册 → 待验 → 激活 → （暂停 ⇄ 激活）→ 退役
# 说明：pending 需要规则层「放行」或人工激活才到 active；retired 是终态。
AGENT_STATES = ("pending", "active", "suspended", "retired")

# 合法跃迁表。任何不在表里的跃迁都被 `transition()` 硬拒。
# 这是刻意的：状态机错了比状态机松了更难查。
_TRANSITIONS = {
    "pending":   {"active", "retired"},
    "active":    {"suspended", "retired"},
    "suspended": {"active", "retired"},
    "retired":   set(),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    agent_id     TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    project      TEXT NOT NULL,          -- 来源项目（不限于 dongjiagoushi）
    endpoint     TEXT NOT NULL,          -- 回调地址（网关往这里投消息）
    caps         TEXT NOT NULL DEFAULT '[]',  -- 能力声明 JSON 数组
    tenant       TEXT NOT NULL DEFAULT 'default',
    state        TEXT NOT NULL DEFAULT 'pending',
    batch        TEXT NOT NULL DEFAULT '',    -- 准入批次（批量注册的分组）
    secret       TEXT NOT NULL,               -- 凭据**哈希**（auth.hash_secret），不是明文
    secret_fp    TEXT NOT NULL DEFAULT '',    -- 明文前 8 位指纹（对账用，不能认证）
    signing_key  TEXT NOT NULL DEFAULT '',    -- **另一把**密钥的哈希：签名用（与 `ak_` 分开，一把泄漏不等于全线失守）
    rotated_at   REAL NOT NULL DEFAULT 0,     -- 上次轮换时间
    meta         TEXT NOT NULL DEFAULT '{}',
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agents_state  ON agents(state);
CREATE INDEX IF NOT EXISTS idx_agents_tenant ON agents(tenant);
CREATE INDEX IF NOT EXISTS idx_agents_batch  ON agents(batch);

CREATE TABLE IF NOT EXISTS subscriptions (
    sub_id       TEXT PRIMARY KEY,
    agent_id     TEXT NOT NULL,
    event_type   TEXT NOT NULL,          -- 事件类型；'*' 表示全部
    match        TEXT NOT NULL DEFAULT '{}',  -- 匹配条件（字段子集）
    created_at   REAL NOT NULL,
    UNIQUE(agent_id, event_type)
);
CREATE INDEX IF NOT EXISTS idx_subs_agent  ON subscriptions(agent_id);
CREATE INDEX IF NOT EXISTS idx_subs_event  ON subscriptions(event_type);

CREATE TABLE IF NOT EXISTS messages (
    msg_id       TEXT PRIMARY KEY,
    event_type   TEXT NOT NULL,
    agent_id     TEXT NOT NULL,
    payload      TEXT NOT NULL DEFAULT '{}',
    status       TEXT NOT NULL DEFAULT 'queued',  -- queued|delivered|acked|failed
    attempt      INTEGER NOT NULL DEFAULT 0,
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_agent  ON messages(agent_id);
CREATE INDEX IF NOT EXISTS idx_msg_status ON messages(status);

CREATE TABLE IF NOT EXISTS audit (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    at           REAL NOT NULL,
    actor        TEXT NOT NULL,
    action       TEXT NOT NULL,
    subject      TEXT NOT NULL DEFAULT '',
    detail       TEXT NOT NULL DEFAULT '{}',
    -- append-only 的**可验证**形态：本行哈希 = H(上一行哈希 | 本行规范化内容)。
    -- 光有「只 INSERT」的约定不算 append-only —— 拿到库文件的人一样能改。
    prev_hash    TEXT NOT NULL DEFAULT '',
    hash         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit(action);

-- 旧签名密钥的摘要：轮换时把上一条挪进来，让「正在用旧 gk_ 的客户端」不掉线。
-- 只留摘要（本来也只有摘要），且**有界**（每个 agent 最多留 2 条）。
CREATE TABLE IF NOT EXISTS agent_signing_history (
    agent_id     TEXT NOT NULL,
    signing_key  TEXT NOT NULL,          -- 旧摘要（salt$sha256）
    retired_at   REAL NOT NULL,
    PRIMARY KEY (agent_id, signing_key)
);

CREATE TABLE IF NOT EXISTS used_nonces (
    key_id       TEXT NOT NULL,          -- 签名密钥标识（agent_id 或 operator）
    nonce        TEXT NOT NULL,          -- 用过一次就废
    used_at      REAL NOT NULL,
    PRIMARY KEY (key_id, nonce)
);
CREATE INDEX IF NOT EXISTS idx_nonce_at ON used_nonces(used_at);

CREATE TABLE IF NOT EXISTS meta (
    k            TEXT PRIMARY KEY,      -- 配置键
    v            TEXT NOT NULL,         -- 配置值
    updated_at   REAL NOT NULL
);

-- ---------------------------------------------------------------------------
-- 工单池（Issue #45）：外部调度方（游戏 / 本地中控 / NPC）按同一套协议领活。
--
-- 「接单」的难点从来不是「谁能领」，而是**两个人同时领到同一张单**。
-- 所以这里把不可能重复这件事落在**一条 SQL** 上（`claim_work()` 的
-- `UPDATE ... WHERE state='queued'`），而不是落在「先查再写」的两条语句上
-- —— 后者在并发下必然重复（TOCTOU），补多少把锁都只是把窗口压窄。
CREATE TABLE IF NOT EXISTS work_items (
    work_id      TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    payload      TEXT NOT NULL DEFAULT '{}',   -- 任务内容（谁领谁自己解释）
    priority     INTEGER NOT NULL DEFAULT 50,  -- 越大越先（降序调度）
    state        TEXT NOT NULL DEFAULT 'queued',
                 -- queued → claimed → done / failed；queued → cancelled
    project      TEXT NOT NULL DEFAULT '',
    tags         TEXT NOT NULL DEFAULT '[]',
    claimed_by   TEXT NOT NULL DEFAULT '',     -- agent_id（谁手上）
    lease_until  REAL NOT NULL DEFAULT 0,      -- 租约到期：到期即回收（防占坑不干活）
    attempts     INTEGER NOT NULL DEFAULT 0,   -- 被领过几次（含回收）
    handoff      INTEGER NOT NULL DEFAULT 0,   -- 1 = 显式托管给 AI（默认不碰人的单）
    config       TEXT NOT NULL DEFAULT '{}',   -- 这张单自己的节拍/租约（建单时定，领单时沿用）
    result       TEXT NOT NULL DEFAULT '',     -- 回传摘要（不存大块产物）
    fail_reason  TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL,
    finished_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_work_state    ON work_items(state);
CREATE INDEX IF NOT EXISTS idx_work_priority ON work_items(state, priority DESC, created_at);
CREATE INDEX IF NOT EXISTS idx_work_holder   ON work_items(claimed_by);
"""


#: 审计链的**部署方密钥**。没设时用一把公开常量 —— 那是「能看出无意改动」的
#: 级别，不是「防住拿到库文件的人」。两者的差别必须自己招认：`audit_verify()`
#: 的 `keyed` 字段如实报，缺 table（SECURITY.md §6）里也写清。
AUDIT_KEY_ENV = "GATEWAY_AUDIT_KEY"
_AUDIT_KEY_UNSET = "piliang-gateway-audit-chain/unkeyed-v1"


def audit_key():
    """返回 `(key_bytes, keyed)`。`keyed=False` 表示用的是公开常量。"""
    v = os.environ.get(AUDIT_KEY_ENV, "")
    if v:
        return hashlib.sha256(v.encode("utf-8")).digest(), True
    return hashlib.sha256(_AUDIT_KEY_UNSET.encode("utf-8")).digest(), False


def _audit_hash(prev, actor, action, subject, payload, key=None):
    """审计链单行哈希 = HMAC(key, prev_hash | actor | action | subject | detail)。

    为什么带密钥：`prev_hash` 就存在**同一张表**里。不带密钥的话，拿到 sqlite
    文件的人改完一行、把后面每行的 hash 重算一遍填回去，`audit_verify()`
    照样 `ok=True` —— 那它挡的只是「不会重算的改动」。

    为什么用 HMAC 而不是 `sha256(prev | …)`：后者等价于
    「允许任意长度扩展的 MAC」，拿到中间状态就能续算出后继行。
    用 `\x00` 分隔，避免「字段内容里带分隔符」造成同串不同义。
    """
    k = key if key is not None else audit_key()[0]
    m = hmac.new(k, digestmod=hashlib.sha256)
    for part in (prev, actor, action, subject, payload):
        m.update(b"\x00")
        m.update(str(part if part is not None else "").encode("utf-8"))
    return m.hexdigest()


def _detail_json(raw, anchor):
    """把库里那行 detail 还原成「算哈希时用的串」。

    链首那一行的 detail 里带着我们后来补进去的 `chain_anchor` —— 校验时必须
    按同样的形态补回去，否则升级库上会出现「谁都没动却 hash_mismatch」的假红。
    """
    if anchor is None:
        return raw
    try:
        d = json.loads(raw or "{}")
    except Exception:
        return raw
    if not isinstance(d, dict) or "chain_anchor" in d:
        return raw
    d["chain_anchor"] = anchor
    return json.dumps(d, ensure_ascii=False, default=str, sort_keys=True)


def _anchor_of(row):
    try:
        return int(json.loads(row["detail"] or "{}").get("chain_anchor") or 0)
    except Exception:
        return 0


def _row_exists(rows, seq):
    return any(int(r["seq"]) == seq for r in rows)


def now():
    return time.time()


def new_id(prefix):
    """`<前缀>_<32 位 hex>`（整颗 uuid4，不截断）。

    原来是 `uuid4().hex[:16]` —— 只有 64 bit，而且**取的是 uuid4 的前 16 位**。
    RFC 4122 把 version/variant 那几个比特放在第 13 / 17 位，前 16 位里
    `hex[12]` 恒为 `4`、`hex[16]` 恒为 8/9/a/b —— 也就是说它比「64 bit 随机」
    还要再少几个比特。

    对 `msg_id` 这没什么（不该撞），但 `work_id` 是**领取方的幂等键**：
    同一张单被判成两张，代价是同一批料扣两次。所以这里一次改齐，
    不留「这个 id 短点没关系」的分支。
    """
    return f"{prefix}_{uuid.uuid4().hex}"


class Store:
    """网关自持存储。线程安全（RLock），单进程多线程够用。"""

    def __init__(self, path=None):
        # 默认落在本仓 .gateway/ 下；:memory: 给测试用。
        if path is None:
            base = os.environ.get("GATEWAY_DB")
            if base:
                path = base
            else:
                root = os.path.dirname(os.path.dirname(os.path.dirname(
                    os.path.abspath(__file__))))
                d = os.path.join(root, ".gateway")
                os.makedirs(d, exist_ok=True)
                path = os.path.join(d, "gateway.sqlite3")
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self):
        """老库补列（幂等）。

        加列不是加表，`CREATE TABLE IF NOT EXISTS` 补不上——所以显式探测。
        这一步的存在本身就是断言 1.x 在验的东西：**升级路径要能跑**，
        不能让「新装的库好好的、老的库一开就炸」。
        """
        # 列名是**代码里的常量**，不是外部输入 —— 仍显式过一道白名单：
        # 将来有人把 ddl 从别处拼进来（比如按配置加列），这行能挡住注入。
        cols = {r["name"] for r in
                self._conn.execute("PRAGMA table_info(agents)").fetchall()}
        for name, ddl in (("secret_fp", "TEXT NOT NULL DEFAULT ''"),
                          ("signing_key", "TEXT NOT NULL DEFAULT ''"),
                          ("rotated_at", "REAL NOT NULL DEFAULT 0")):
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
                raise ValueError(f"非法列名：{name}")
            if repr(ddl)[1:4] not in ("TEX", "REA", "INT"):
                raise ValueError(f"不认识的列类型：{ddl}")
            if name not in cols:
                self._conn.execute(f"ALTER TABLE agents ADD COLUMN {name} {ddl}")
        # 审计链的两列（老库补列）。补完的行 hash 为空 —— 历史流水**没有被链住**，
        # 所以 `audit_verify()` 会从「第一条空 hash」处把 verified 标成 False，
        # 而不是假装全链完好（那才是假绿）。
        acols = {r["name"] for r in
                 self._conn.execute("PRAGMA table_info(audit)").fetchall()}
        for name in ("prev_hash", "hash"):
            if not re.fullmatch(r"[a-z_][a-z0-9_]*", name):
                raise ValueError(f"非法列名：{name}")
            if name not in acols:
                self._conn.execute(
                    f"ALTER TABLE audit ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")

    def close(self):
        with self._lock:
            self._conn.close()

    # ---- 底层 ----
    def _q(self, sql, args=()):
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def _x(self, sql, args=()):
        with self._lock:
            cur = self._conn.execute(sql, args)
            self._conn.commit()
            return cur

    def audit(self, actor, action, subject="", detail=None):
        """审计流水：只追加。没有 update/delete 入口——这是刻意的。

        每一行都带 `prev_hash` / `hash`，构成一条哈希链：本行哈希 =
        `HMAC(部署方密钥, 上一行哈希 | 本行规范化内容)`。这样「改一行」会让它自己与
        它之后每一行都对不上，`audit_verify()` 能指到**断在第几行**。

        **链首带起点**：`prev` 为空时（链首，或链断在老库未链上的历史行之后），
        本行 detail 里记 `chain_anchor = 最后一个没链上的历史行的 seq`（没有则 0）。
        这样断点**前面**那一行也被锁住 —— 否则升级上来的库上，改老历史行永远
        只报 `unchained`，指不到真正被动过的那一行。

        链只防「改内容」，不防「整段截尾」——把最后 N 行删掉，链依然自洽。
        截尾要靠外部锚点（定期把最新 `head` 抄到别处）。这条写进 SECURITY.md §6，
        不当成已经解决。
        """
        detail = dict(detail or {})
        payload = json.dumps(detail, ensure_ascii=False, default=str,
                             sort_keys=True)
        with self._lock:
            # 上一行：优先取**链上的**最后一行；链上一行都没有（新库 / 刚补列的
            # 老库）则退到表里最后一行。后者只为拿「起点」—— 见下。
            row = self._conn.execute(
                "SELECT seq, hash FROM audit WHERE hash<>'' ORDER BY seq DESC"
                " LIMIT 1").fetchone()
            head = self._conn.execute(
                "SELECT seq FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            prev = (row["hash"] if row else "")
            if not prev:
                # 链首 / 断在老库历史行之后：把**起点**记进本行 detail。
                # 起点 = 表里最后一行（还没链上）的 seq，没有行则 0 ——
                # 这样那一行也被锁住：改它，则下一条链上的行 detail 对不上；
                # 删它，则起点悬空。两种都能被指出来。
                # 为什么不塞进 prev_hash：那一列要留空，否则 `unchained` 会变成
                # `prev_mismatch`（升级上来的库，第一句话该是「历史段没链住」）。
                detail = dict(detail or {})
                detail["chain_anchor"] = int(head["seq"]) if head else 0
                payload = json.dumps(detail, ensure_ascii=False, default=str,
                                     sort_keys=True)
            h = _audit_hash(prev, actor, action, subject, payload)
            self._conn.execute(
                "INSERT INTO audit(at,actor,action,subject,detail,prev_hash,hash)"
                " VALUES(?,?,?,?,?,?,?)",
                (now(), actor, action, subject, payload, prev, h))
            self._conn.commit()

    def audit_verify(self, limit=100000):
        """校验审计链。返回 `{ok, checked, broken_at, reason, head, keyed, unchained}`。

        `ok=False` 有三种，都是**不静默放过**：

          `hash_mismatch` 内容被改（该行对不上自己的哈希）
          `prev_mismatch` 行没接上（被删 / 被换位 / 链首的起点被改）
          `unchained`     老库补列后的历史行，从没被链过

        换了 `GATEWAY_AUDIT_KEY` 也会表现为 `hash_mismatch`（第一行就对不上），
        这是刻意不区分：区分它等于给「伪造者」一个提示。

        **`unchained` 不挡后面**：老库那段历史没链上，但之后的新行照样被链住、
        照样验过（`checked` 只算真验过的行，不拿「扫了多少」冒充「验了多少」）。
        断言 13.5/13.6 锁的就是这件：升级库上新写的行被改，必须被指出来。

        `keyed=False` 必须自己招认：没设 `GATEWAY_AUDIT_KEY` 时链用公开常量算，
        能挡住「无意/不会重算」的改动，挡不住「拿到库文件且愿意重算」的人。
        """
        key, keyed = audit_key()
        rows = self._q("SELECT * FROM audit ORDER BY seq LIMIT ?", (limit,))
        prev = ""
        unchained = []
        last = 0
        for idx, r in enumerate(rows):
            h = r["hash"] or ""
            if not h:
                unchained.append(idx)
                # 不断链：`prev` 保持不变（不跳进语义，只如实记「这几行没链上」），
                # 下一行链上的行会自己带 `chain_anchor` 起点。
                continue
            got_prev = str(r["prev_hash"] or "")
            if got_prev != prev:
                return {"ok": False, "checked": last + 1, "broken_at": r["seq"],
                        "reason": "prev_mismatch",
                        "unchained": unchained, "keyed": keyed,
                        "detail": f"期望 prev={prev or '（链首）'}…，"
                                  f"库中 {got_prev or '（空）'}…"}
            want = _audit_hash(prev, r["actor"], r["action"], r["subject"],
                               _detail_json(r["detail"] or "{}",
                                            _anchor_of(r) if not prev else None),
                               key=key)
            if not hmac.compare_digest(h, want):
                return {"ok": False, "checked": last + 1, "broken_at": r["seq"],
                        "reason": "hash_mismatch", "unchained": unchained,
                        "keyed": keyed,
                        "detail": "内容与哈希不符（该行被改过，或密钥被换过）"}
            if not prev:
                # 链首会自报起点：「我从第几行之后才开始链」。起点那一行必须还在，
                # 否则就是被人删了 —— 删历史行不如「链首悬空」好抓，所以单列一条。
                anchor = _anchor_of(r)
                if anchor and not _row_exists(rows, anchor):
                    return {"ok": False, "checked": last + 1,
                            "broken_at": r["seq"],
                            "reason": "prev_mismatch", "unchained": unchained,
                            "keyed": keyed,
                            "detail": f"链在 seq={anchor} 处接上，但该行不存在"
                                      "（历史行被删）"}
            prev = h
            last = idx
        if unchained:
            # 历史段没链上 ≠ 新行没被链。`checked` 只算**真验过**的行：
            # 把没链上的历史行也算进去，就是在拿「扫了多少行」冒充「验了多少行」。
            # `unchained` 报最早与最晚的行号（老库那一段可能很长，全列没意义）。
            return {"ok": False, "checked": last - len(unchained) + 1,
                    "broken_at": rows[unchained[0]]["seq"],
                    "reason": "unchained",
                    "unchained": [int(rows[unchained[0]]["seq"]),
                                  int(rows[unchained[-1]]["seq"])],
                    "unchained_count": len(unchained), "keyed": keyed,
                    "detail": (f"{len(unchained)} 行历史流水没有链哈希（老库补列），"
                               "从该行起不可验证；此后的新行已链上、且验过")}
        return {"ok": True, "checked": len(rows), "broken_at": None, "reason": "",
                "unchained": [], "keyed": keyed, "head": prev}

    def audit_tail(self, limit=50, action=None):
        if action:
            rows = self._q("SELECT * FROM audit WHERE action=? ORDER BY seq DESC LIMIT ?",
                           (action, limit))
        else:
            rows = self._q("SELECT * FROM audit ORDER BY seq DESC LIMIT ?", (limit,))
        return [self._audit_row(r) for r in rows]

    @staticmethod
    def _audit_row(r):
        d = dict(r)
        try:
            d["detail"] = json.loads(d["detail"] or "{}")
        except Exception:
            pass
        return d

    # ---- agents ----
    @staticmethod
    def _agent_row(r):
        if r is None:
            return None
        d = dict(r)
        for k in ("caps", "meta"):
            try:
                d[k] = json.loads(d[k] or ("[]" if k == "caps" else "{}"))
            except Exception:
                pass
        # 「这把钥匙还在不在」只在这**一处**答：
        #   - 列里是哈希才算有：`revoke_secret()` 把两列置成空串，空串也是「非 False」，
        #     只判 `bool()` 会把「已吊销」报成「还在」；
        #   - **读出来就摘掉**：这一行会被 `get_agent` / `list_agents` / 幂等注册
        #     重复使用，逐条路径各摘一次迟早漏一条（幂等分支就漏过）。
        for _k, _has in (("secret", "has_secret"), ("signing_key", "has_signing_key")):
            d[_has] = bool(d.get(_k)) and _auth.is_hashed(d[_k])
            d.pop(_k, None)
        return d

    def get_agent(self, agent_id):
        """单个 agent。**永远不带两把哈希** —— 摘列收在 `_agent_row()` 里，
        这里不再留 `with_secret` 那种「开关」：一个能关掉脱敏的参数，
        迟早有人为了图方便打开它。"""
        rows = self._q("SELECT * FROM agents WHERE agent_id=?", (agent_id,))
        if not rows:
            return None
        return self._agent_row(rows[0])

    def find_agent_by_name(self, name, project=None):
        """按名查。给了 project 就精确匹配——但幂等判定的**默认**是不给，
        因为「同一个名字 = 同一个身份」是更强的约束（见 handlers.register）。"""
        if project is None:
            rows = self._q("SELECT * FROM agents WHERE name=? ORDER BY created_at",
                           (name,))
        else:
            rows = self._q("SELECT * FROM agents WHERE name=? AND project=?",
                           (name, project))
        return [self._agent_row(r) for r in rows]

    def add_agent(self, *, name, project, endpoint, caps=None, tenant="default",
                  state="pending", batch="", secret=None, signing_key=None,
                  meta=None):
        """落库一个 agent。**明文 secret 只在这里出现一次，进库前就变成哈希。**

        返回里带 `secret`（明文）+ `secret_fp`（指纹）——这是调用方唯一一次
        能看到明文的机会，注册响应必须把它交付给对接方。
        """
        aid = new_id("agt")
        plain = secret or _auth.new_secret()
        # 签名密钥与 agent 凭据**分开两把**：终端只拿签名密钥就能验/签，
        # 但拿不到能调治理面的那把；一把泄漏撤一把，不用换全线。
        from . import signing as _signing
        sign_plain = signing_key or _signing.new_signing_key()
        t = now()
        self._x(
            "INSERT INTO agents(agent_id,name,project,endpoint,caps,tenant,state,"
            "batch,secret,secret_fp,signing_key,rotated_at,meta,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (aid, name, project, endpoint, json.dumps(caps or [], ensure_ascii=False),
             tenant, state, batch, _auth.hash_secret(plain), _auth.fingerprint(plain),
             _auth.hash_secret(sign_plain),
             t, json.dumps(meta or {}, ensure_ascii=False), t, t))
        a = self.get_agent(aid) or {}
        # 盐要**先**从库里那行取（`salt$sha256` 的 `$` 之前），再覆盖成明文 ——
        # 顺序反了就取到明文，`key_id` 里带出去的会是 `gk_` 本身（实跑踩过）。
        # 注意：`get_agent()` 给的是**脱敏投影**（`_agent_row()` 已经把哈希摘掉了），
        # 所以盐不能从 `a["signing_key"]` 拿，得按 id 取库里那一列。
        a["_signing_key_salt"] = str(self.get_signing_hash(aid) or "").split("$", 1)[0]
        a["secret"] = plain            # 只在这一条返回路径上带明文
        a["signing_key"] = sign_plain  # 同上：签名密钥也只此一次
        return a

    def list_agents(self, state=None, tenant=None, batch=None, project=None, limit=1000):
        sql, args = "SELECT * FROM agents WHERE 1=1", []
        if state:
            sql += " AND state=?"; args.append(state)
        if tenant:
            sql += " AND tenant=?"; args.append(tenant)
        if batch:
            sql += " AND batch=?"; args.append(batch)
        if project:
            sql += " AND project=?"; args.append(project)
        sql += " ORDER BY created_at DESC LIMIT ?"; args.append(limit)
        return [self._agent_row(r) for r in self._q(sql, args)]

    def count_agents(self, **kw):
        rows = self.list_agents(limit=100000, **kw)
        return len(rows)

    def transition(self, agent_id, to_state, actor="system", reason=""):
        """状态跃迁。非法跃迁返回 error，不改库（不静默）。"""
        a = self.get_agent(agent_id)
        if not a:
            return None, f"agent 不存在：{agent_id}"
        if to_state not in AGENT_STATES:
            return None, f"未知状态：{to_state}"
        frm = a["state"]
        if to_state == frm:
            return a, None
        if to_state not in _TRANSITIONS.get(frm, set()):
            return None, f"非法跃迁：{frm} → {to_state}"
        self._x("UPDATE agents SET state=?,updated_at=? WHERE agent_id=?",
                (to_state, now(), agent_id))
        self.audit(actor, "agent.transition", agent_id,
                   {"from": frm, "to": to_state, "reason": reason})
        return self.get_agent(agent_id), None

    def get_secret_hash(self, agent_id):
        """取凭据哈希（认证用）。**不返回明文**——库里本来也没有明文。"""
        rows = self._q("SELECT secret FROM agents WHERE agent_id=?", (agent_id,))
        return rows[0]["secret"] if rows else None

    def set_secret(self, agent_id, secret=None):
        """轮换：写新哈希 + 新指纹。返回明文给调用方交付（只此一次）。

        **两把一起换**（凭据 + 签名密钥）。只换一把的话，「轮换」就变成
        「旧的那把还能继续签/继续调」，失窃场景下等于没轮换。
        """
        from . import signing as _signing
        plain = secret or _auth.new_secret()
        sign_plain = _signing.new_signing_key()
        # 轮换前把旧摘要挪进历史表：客户端拿到新 `gk_` 之前，旧的那把
        # 还应该能验通（否则「按一下 rotate」= 全网 401）。
        # 旧摘要按 id 取库里那一列：`get_agent()` 是脱敏投影，里面已经没有
        # `signing_key` 了 —— 从那里取会让历史表一直空着，轮换即旧端全掉线。
        old_hash = self.get_signing_hash(agent_id) or ""
        if old_hash:
            self._x("INSERT OR REPLACE INTO agent_signing_history"
                    "(agent_id,signing_key,retired_at) VALUES(?,?,?)",
                    (agent_id, old_hash, now()))
            # 只留最近 2 条：历史是为了过渡，不是为了攒。
            self._x("DELETE FROM agent_signing_history WHERE agent_id=? AND "
                    "signing_key NOT IN (SELECT signing_key FROM "
                    "agent_signing_history WHERE agent_id=? ORDER BY retired_at "
                    "DESC LIMIT 2)", (agent_id, agent_id))
        new_hash = _auth.hash_secret(sign_plain)
        self._x("UPDATE agents SET secret=?,secret_fp=?,signing_key=?,"
                "rotated_at=?,updated_at=? WHERE agent_id=?",
                (_auth.hash_secret(plain), _auth.fingerprint(plain),
                 new_hash, now(), now(), agent_id))
        # `key_id` 一并回：轮换后客户端要换的是**整串**（密钥 + 盐），
        # 只换密钥不换盐，下一跳照样 bad_sig。
        salt = new_hash.split("$", 1)[0] if "$" in new_hash else ""
        return {"secret": plain, "signing_key": sign_plain,
                "key_id": f"agent:{agent_id}@{salt}" if salt else f"agent:{agent_id}"}

    def previous_signing_keys(self, agent_id):
        """校验用的**历史摘要**（轮换前的旧 `gk_`）。取不到就是空列表。"""
        try:
            return [r["signing_key"] for r in
                    self._q("SELECT signing_key FROM agent_signing_history"
                            " WHERE agent_id=? ORDER BY retired_at DESC",
                            (agent_id,)) if r["signing_key"]]
        except Exception:      # 老库没这张表：当作没有历史，不阻塞验签
            return []

    def get_signing_hash(self, agent_id):
        """取签名密钥哈希（验签用）。**不返回明文**——库里本来也没有明文。"""
        rows = self._q("SELECT signing_key FROM agents WHERE agent_id=?", (agent_id,))
        return rows[0]["signing_key"] if rows else None

    def set_signing_key(self, agent_id, key=None, plain=True):
        """写签名密钥。`plain=True` 时入参是明文（内部哈希），
        否则入参已是 `salt$sha256`（从别的存储迁移过来）。"""
        from . import signing as _signing
        if key is None:
            key = _signing.new_signing_key()
        stored = _auth.hash_secret(key) if plain else key
        self._x("UPDATE agents SET signing_key=?,updated_at=? WHERE agent_id=?",
                (stored, now(), agent_id))
        return key if plain else ""

    def revoke_secret(self, agent_id):
        """吊销：把两把哈希都清空。之后签名与凭据认证都失败
        （`verify_secret` 对空返回 False；`verify` 拿不到密钥也算失败）。"""
        self._x("UPDATE agents SET secret='',signing_key='',rotated_at=?,"
                "updated_at=? WHERE agent_id=?", (now(), now(), agent_id))

    def set_batch(self, agent_id, batch):
        self._x("UPDATE agents SET batch=?,updated_at=? WHERE agent_id=?",
                (batch, now(), agent_id))

    # ---- subscriptions ----
    def add_subscription(self, agent_id, event_type, match=None):
        # 幂等：同一 agent × event_type 只一条，重复注册是覆盖而非重复
        rows = self._q("SELECT * FROM subscriptions WHERE agent_id=? AND event_type=?",
                       (agent_id, event_type))
        if rows:
            self._x("UPDATE subscriptions SET match=? WHERE sub_id=?",
                    (json.dumps(match or {}, ensure_ascii=False), rows[0]["sub_id"]))
            return self._sub_row(self._q("SELECT * FROM subscriptions WHERE sub_id=?",
                                         (rows[0]["sub_id"],))[0])
        sid = new_id("sub")
        self._x("INSERT INTO subscriptions(sub_id,agent_id,event_type,match,created_at)"
                " VALUES(?,?,?,?,?)",
                (sid, agent_id, event_type,
                 json.dumps(match or {}, ensure_ascii=False), now()))
        return self._sub_row(self._q("SELECT * FROM subscriptions WHERE sub_id=?",
                                     (sid,))[0])

    @staticmethod
    def _sub_row(r):
        d = dict(r)
        try:
            d["match"] = json.loads(d["match"] or "{}")
        except Exception:
            pass
        return d

    def list_subscriptions(self, agent_id=None):
        if agent_id:
            rows = self._q("SELECT * FROM subscriptions WHERE agent_id=? ORDER BY created_at",
                           (agent_id,))
        else:
            rows = self._q("SELECT * FROM subscriptions ORDER BY created_at")
        return [self._sub_row(r) for r in rows]

    def remove_subscription(self, agent_id, event_type=None):
        if event_type:
            cur = self._x("DELETE FROM subscriptions WHERE agent_id=? AND event_type=?",
                          (agent_id, event_type))
        else:
            cur = self._x("DELETE FROM subscriptions WHERE agent_id=?", (agent_id,))
        return cur.rowcount

    # ---- messages ----
    def enqueue(self, agent_id, event_type, payload=None):
        mid = new_id("msg")
        t = now()
        self._x("INSERT INTO messages(msg_id,event_type,agent_id,payload,status,"
                "attempt,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (mid, event_type, agent_id,
                 json.dumps(payload or {}, ensure_ascii=False, default=str),
                 "queued", 0, t, t))
        return self.get_message(mid)

    @staticmethod
    def _msg_row(r):
        if r is None:
            return None
        d = dict(r)
        try:
            d["payload"] = json.loads(d["payload"] or "{}")
        except Exception:
            pass
        return d

    def get_message(self, msg_id):
        rows = self._q("SELECT * FROM messages WHERE msg_id=?", (msg_id,))
        return self._msg_row(rows[0]) if rows else None

    def list_messages(self, agent_id=None, status=None, limit=200):
        sql, args = "SELECT * FROM messages WHERE 1=1", []
        if agent_id:
            sql += " AND agent_id=?"; args.append(agent_id)
        if status:
            sql += " AND status=?"; args.append(status)
        # 队列语义是**先入先出**：先触发的事先处理。
        # 早先是 `DESC`（最新优先），等于「订单越早越靠后」——排障时极难看出来，
        # 因为每条消息本身都对，只是顺序错了。`msg_id` 作二级键：
        # 同一次扇出的消息 `created_at` 可能完全相同，没有二级键顺序就是随机的。
        sql += " ORDER BY created_at ASC, msg_id ASC LIMIT ?"; args.append(limit)
        return [self._msg_row(r) for r in self._q(sql, args)]

    def set_message_status(self, msg_id, status, bump_attempt=False):
        if bump_attempt:
            self._x("UPDATE messages SET status=?,attempt=attempt+1,updated_at=?"
                    " WHERE msg_id=?", (status, now(), msg_id))
        else:
            self._x("UPDATE messages SET status=?,updated_at=? WHERE msg_id=?",
                    (status, now(), msg_id))
        return self.get_message(msg_id)

    # ------------------------------------------------------------------
    # 工单池（Issue #45）
    # ------------------------------------------------------------------
    #: 工单状态机。与 agent 那张表同一个口径：**不在表里的跃迁硬拒**，
    #: 因为「状态悄悄变了」比「状态变错了」更难查。
    #:
    #:     queued ──claim──▶ claimed ──done──▶ done
    #:        ▲                 └──failed──▶ failed（可回 queued 重派）
    #:        └──────────────lease 到期回收───────────┘
    #:     queued ──cancel──▶ cancelled（终态）
    WORK_STATES = ("queued", "claimed", "done", "failed", "cancelled")

    def create_work(self, *, title, payload=None, priority=50, project="",
                    tags=None, handoff=False, lease_sec=None, max_attempts=None,
                    config=None):
        """建一张单。`handoff=True` 才是「显式托管给 AI」——
        默认 `False`，因为**人的单不该被自动领走**（Issue #45 的双主防护之一）。

        `lease_sec` / `max_attempts` 是**这张单自己的**节拍与重试上限，
        写入 `config` 列。原来这两个参数在 `claim_work()` / `reclaim_expired()`
        的签名里躺着，但领取和回收时各自都写死了常量 —— 于是
        「一张要干两小时的单」只能被反复回收，第 3 次就被判 failed。
        现在：**建单的人定这张单要多久、能重几次**；没给就按全局默认。
        """
        wid = new_id("wrk")
        t = now()
        pr = int(priority)
        cfg = dict(config or {})
        if lease_sec is not None:
            cfg["lease_sec"] = int(lease_sec)
        if max_attempts is not None:
            cfg["max_attempts"] = int(max_attempts)
        self._x("INSERT INTO work_items(work_id,title,payload,priority,state,"
                "project,tags,claimed_by,lease_until,attempts,handoff,config,"
                "result,fail_reason,created_at,updated_at,finished_at)"
                " VALUES(?,?,?,?,?,?,?,'',0,0,?,?,?,?,?,?,0)",
                (wid, str(title or ""), json.dumps(payload or {}, ensure_ascii=False,
                                                   default=str),
                 pr, "queued", str(project or ""),
                 json.dumps(list(tags or []), ensure_ascii=False),
                 1 if handoff else 0, json.dumps(cfg, ensure_ascii=False),
                 "", "", t, t))
        return self.get_work(wid)

    @staticmethod
    def _work_row(r):
        if r is None:
            return None
        d = dict(r)
        for k, empty in (("payload", "{}"), ("tags", "[]"), ("config", "{}")):
            try:
                d[k] = json.loads(d.get(k) or empty)
            except Exception:  # noqa: BLE001
                pass
        d["handoff"] = bool(d.get("handoff"))
        return d

    #: 工单的**对外投影白名单**。`payload` 不在里面 ——
    #: 它是任务内容（谁的料、什么参数），只该给「能干活的人」看，
    #: 不能顺手塞进「池子里有什么」的目录。两条读法因此分开：
    #:   `get_work()`        内部用（含 payload），给领取/结单/审计
    #:   `get_work_scoped()` 对外用（按 allow 决定有没有 payload）
    WORK_PUBLIC = ("work_id", "title", "priority", "state", "project", "tags",
                   "handoff", "claimed_by", "lease_until", "attempts", "config",
                   "created_at", "updated_at", "finished_at", "fail_reason")

    def get_work_scoped(self, work_id, allow=()):
        """对外读一张单。`allow` 里写 `payload` / `result` 才给。

        默认不给：`GET /work/{id}` 是 operator 能读的，而 payload 是
        「这活具体要干什么」——和 §6「读别人的消息体=治理面」同一个判据，
        只不过这里连治理面也默认不给，要看得显式要。
        唯一的例外是**持有人自己**（他正在干这件事，payload 本来就在他手上）。
        """
        item = self.get_work(work_id)
        if item is None:
            return None
        return self._project_work(item, allow)

    @classmethod
    def _project_work(cls, item, allow=()):
        keep = set(cls.WORK_PUBLIC) | (set(allow) & {"payload", "result"})
        out = {k: v for k, v in item.items() if k in keep}
        return out

    def get_work(self, work_id):
        rows = self._q("SELECT * FROM work_items WHERE work_id=?", (work_id,))
        return self._work_row(rows[0]) if rows else None

    def list_work(self, state=None, project=None, holder=None, handoff=None,
                  limit=200):
        sql, args = "SELECT * FROM work_items WHERE 1=1", []
        if state:
            sql += " AND state=?"; args.append(state)
        if project:
            sql += " AND project=?"; args.append(project)
        if holder:
            sql += " AND claimed_by=?"; args.append(holder)
        if handoff is not None:
            sql += " AND handoff=?"; args.append(1 if handoff else 0)
        # 队列语义：**优先级降序、同优先级按创建序**。
        # 这不是「看着整齐」——它是「玩家给的优先级真的决定 NPC 先干哪张单」。
        sql += " ORDER BY priority DESC, created_at ASC, work_id ASC LIMIT ?"
        args.append(limit)
        return [self._work_row(r) for r in self._q(sql, args)]

    @staticmethod
    def _work_lease(item, lease_sec=None):
        """这张单该给多长租约：**单上写的优先**，其次调用方/默认。

        为什么单上的优先：一张「挖矿」（几秒）和一张「修城墙」（两小时）
        用同一个租约，前者白占、后者反复被回收。租约是**这张单**的属性，
        不是池子的属性。
        """
        cfg = (item or {}).get("config") or {}
        raw = cfg.get("lease_sec")
        if raw is None:
            raw = lease_sec
        try:
            return max(30, min(int(raw or 300), 86400))
        except (TypeError, ValueError):
            return 300

    @staticmethod
    def _work_max_attempts(item, default=3):
        cfg = (item or {}).get("config") or {}
        try:
            return max(1, int(cfg.get("max_attempts") or default))
        except (TypeError, ValueError):
            return default

    def _work_tx(self, fn, retries=8):
        """在一个 `BEGIN IMMEDIATE` 写事务里跑 `fn(conn)`，失败就重来。

        **为什么读也在事务里**：`renew_work` / `finish_work` 原来的写法是
        「先 `get_work()` 判状态和持有人 → 再 UPDATE」。两步之间有窗口，
        而跨 HTTP 的窗口是**能被踩到的**：A 的租约刚好过期、回收方把单转给 B、
        这时 A 的 renew 读到的是「claimed 且持有人是 A」——它读的时候确实是。
        于是 A 把自己续活了，而单在 B 手上：一张单两个持有人，两边都在付钱。

        这和 `claim_work` 里防的是同一个 bug 的同一种形状，只是它在别的三个方法里。
        修法也一样：**判据和写入必须在同一条语句/同一个事务里**。
        """
        import sqlite3 as _sq
        with self._lock:
            for _ in range(retries):
                conn = self._conn
                try:
                    if conn.in_transaction:
                        conn.commit()
                    conn.execute("BEGIN IMMEDIATE")
                except _sq.OperationalError:
                    continue          # 别的写事务正拿着锁：让一轮，不排队等死
                try:
                    out = fn(conn)
                    conn.commit()
                    return out
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                    raise
        return None

    def claim_work(self, agent_id, *, lease_sec=300, project=None,
                   only_handoff=True, priority_min=None, reclaim=True):
        """**原子领取**：一张单只可能被一个人拿到。

        为什么不是「先 SELECT 再 UPDATE」：那是 TOCTOU —— 两个调用方同时读到
        同一张 queued 的单，然后各写一次自己的名字，后写的覆盖先写的，
        两个人都以为自己领到了，于是同一批料被扣两次。锁只能把窗口压窄，
        压不到零。

        这里用的是 SQLite 的**写事务**（`BEGIN IMMEDIATE`）+ **带状态守卫的
        UPDATE**（`WHERE work_id=? AND state='queued'`）双保险：
        前者让并发写者在事务边界排队，后者让「万一还是撞上」时 `rowcount=0`，
        于是重试下一张，而不是抢同一张。判据是 `rowcount`，不是「我以为」。

        返回 `{"ok": True, "item": {...}}`；抢不到返回 `item: None`（队列空），
        这跟「被拒」是两件事 —— 调用方要能分清「没活」和「不给你活」。
        """
        if reclaim:
            self.reclaim_expired()
        # 让轮次数与「撞了换下一张」分开计数：原来两个原因共用 8 次预算，
        # 于是「别的写事务正持锁」这种**必然发生**的情况也会把预算吃光，
        # 最后返回 `contended` —— 而真实原因是「池子里还有活，只是这次没拿到锁」。
        # 并发信号灯就是这么红的：12 线程抢 28 张，2 张被让轮吃掉。
        lock_misses = 0
        with self._lock:
            for _ in range(8):        # 撞了（rowcount=0）就换下一张，最多换 8 次
                sql = ("SELECT * FROM work_items WHERE state='queued'")
                args = []
                if project:
                    sql += " AND project=?"; args.append(project)
                if only_handoff:
                    sql += " AND handoff=1"
                if priority_min is not None:
                    sql += " AND priority>=?"; args.append(int(priority_min))
                sql += (" ORDER BY priority DESC, created_at ASC, work_id ASC"
                        " LIMIT 1")
                conn = self._conn
                try:
                    if conn.in_transaction:   # 上一次没走干净的写事务，先落掉
                        conn.commit()
                    conn.execute("BEGIN IMMEDIATE")

                except sqlite3.OperationalError:
                    # 别的写事务正拿着锁：让一轮，不排队等死。
                    # 但要让**看得见**的次数，且不占「撞了换下一张」的预算 ——
                    # 否则「池子里有活」会被报成「争抢没抢到」。
                    lock_misses += 1
                    if lock_misses > 64:
                        return {"ok": True, "item": None, "reason": "busy",
                                "note": "写锁一直被占着（不是没活，也不是被抢输）"}
                    time.sleep(0.001 * min(lock_misses, 20))
                    continue
                try:
                    row = conn.execute(sql, args).fetchone()
                    if row is None:
                        conn.commit()
                        return {"ok": True, "item": None, "reason": "empty"}
                    wid = row["work_id"]
                    item = self._work_row(row)
                    # 租约按**这张单**的节拍算（单上没写才用调用方给的/默认）
                    lease = self._work_lease(item, lease_sec)
                    t = now()
                    cur = conn.execute(
                        "UPDATE work_items SET state='claimed',claimed_by=?,"
                        "lease_until=?,attempts=attempts+1,updated_at=?"
                        " WHERE work_id=? AND state='queued'",
                        (agent_id, t + lease, t, wid))
                    if cur.rowcount != 1:
                        # 就在这一瞬被别人拿走了：**不覆盖**，回滚这张，换下一张。
                        conn.rollback()
                        continue
                    conn.commit()
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                    raise
                item = self.get_work(wid)
                self.audit(f"agent:{agent_id}", "work.claim", wid,
                           {"priority": item["priority"], "lease_sec": lease,
                            "attempts": item["attempts"],
                            "handoff": item["handoff"]})
                return {"ok": True, "item": item}
            return {"ok": True, "item": None, "reason": "contended"}

    def renew_work(self, work_id, *, scope_agent=None, lease_sec=300,
                   force=False, auditor=None, agent_id=None):
        """续租（心跳）。**手上活干得比租约长时必须续** —— 否则你还在做，
        单子已经被回收给别人了，于是两个人都在干同一件事（真正的双重开销）。

        续租只延 **claimed** 的单：已结的单不能被「续活」，
        那等于给账本上的完成状态开后门。

        **判据和写入在同一个事务里**（见 `_work_tx`）：先读到「持有人是我」、
        再写「租约延长」，两步之间的窗口足够让回收方把单转给别人 ——
        那时我还以为自己续上了。现在守卫写在 UPDATE 的 WHERE 里，
        `rowcount` 说了算。

        守卫有**两段**，缺一不可：
            AND state='claimed'      —— 挡「已经结单 / 已取消」
            AND claimed_by=?         —— 挡「状态还是 claimed，但持有人换了」
        只写第一段的话，回收后被别人领走的那张单**状态依然是 claimed**，
        我的写会照样 `rowcount=1`，把别人的租约改掉。
        """
        scope_agent = scope_agent or agent_id     # 兼容旧调用方（CLI/测试）
        state = {}

        def op(conn):
            row = conn.execute("SELECT * FROM work_items WHERE work_id=?",
                               (work_id,)).fetchone()
            if row is None:
                state["err"] = "工单不存在"
                return None
            item = self._work_row(row)
            if item["state"] != "claimed":
                state["err"] = (f"工单当前状态 {item['state']}，不能续租"
                                "（只有 claimed 能续）")
                return None
            if scope_agent and item["claimed_by"] != scope_agent and not force:
                state["err"] = f"这张单在 {item['claimed_by']} 手上，你不是持有人"
                return None
            lz = self._work_lease(item, lease_sec)
            t = now()
            cur = conn.execute(
                "UPDATE work_items SET lease_until=?,updated_at=?"
                " WHERE work_id=? AND state='claimed'"
                + ("" if (force or not scope_agent) else " AND claimed_by=?"),
                (t + lz, t, work_id) if (force or not scope_agent)
                else (t + lz, t, work_id, scope_agent))
            if cur.rowcount != 1:
                state["err"] = ("续租落空：这一瞬单子的持有人变了"
                                "（租约刚过期被回收给别人了）")
                return None
            state["lease"] = lz
            return True

        if self._work_tx(op) is None:
            return None, state.get("err") or "续租失败（写事务没拿到锁，稍后重试）"
        self.audit(auditor or (f"agent:{scope_agent}" if scope_agent else "system"),
                   "work.renew", work_id,
                   {"lease_sec": state.get("lease"), "force": bool(force)})
        return self.get_work(work_id), None

    def finish_work(self, work_id, *, ok=True, result="", fail_reason="",
                    scope_agent=None, force=False, auditor=None, agent_id=None):
        """回传结果。**只有持有人 / 治理面（force）能结单** ——
        「别人替你把活结了」在账上要看得出来。

        与 `renew_work` 同样的理由走写事务：判「持有人是我」和写「done」
        不能是两条语句，否则「我刚被回收、但我结单成功」会让账本上出现
        一张被 A 结单、同时又被 B 干着的单。守卫同样两段
        （`state='claimed'` + `claimed_by=?`）—— 只判状态挡不住「换人」。
        """
        scope_agent = scope_agent or agent_id     # 兼容旧调用方（CLI/测试）
        st = "done" if ok else "failed"
        out = {}

        def op(conn):
            row = conn.execute("SELECT * FROM work_items WHERE work_id=?",
                               (work_id,)).fetchone()
            if row is None:
                out["err"] = "工单不存在"
                return None
            item = self._work_row(row)
            if item["state"] != "claimed":
                out["err"] = (f"工单当前状态 {item['state']}，不能结单"
                              "（只有 claimed 能结）")
                return None
            if scope_agent and item["claimed_by"] != scope_agent and not force:
                out["err"] = f"这张单在 {item['claimed_by']} 手上，你不是持有人"
                return None
            t = now()
            cur = conn.execute(
                "UPDATE work_items SET state=?,result=?,fail_reason=?,"
                "finished_at=?,updated_at=?,lease_until=0"
                " WHERE work_id=? AND state='claimed'"
                + ("" if (force or not scope_agent) else " AND claimed_by=?"),
                (st, str(result or "")[:2000], str(fail_reason or "")[:500], t, t,
                 work_id) if (force or not scope_agent)
                else (st, str(result or "")[:2000], str(fail_reason or "")[:500],
                      t, t, work_id, scope_agent))
            if cur.rowcount != 1:
                out["err"] = ("结单落空：这一瞬单子的持有人变了"
                              "（租约刚过期被回收给别人了）")
                return None
            return True

        if self._work_tx(op) is None:
            return None, out.get("err") or "结单失败（写事务没拿到锁，稍后重试）"
        self.audit(auditor or (f"agent:{scope_agent}" if scope_agent else "system"),
                   "work.finish", work_id,
                   {"state": st, "result": str(result or "")[:200],
                    "force": bool(force)})
        return self.get_work(work_id), None

    def set_handoff(self, work_id, on=True, actor="operator"):
        """托管开关：**只有显式托管过的单，AI 才会去领**（默认不抢人的单）。

        同样走写事务：判「不是终态」和写 `handoff` 之间如果被 cancel 插进来，
        就会出现「已取消的单被重新托管」——账上看着像还能干，实际没了。
        """
        err = {}

        def op(conn):
            row = conn.execute("SELECT * FROM work_items WHERE work_id=?",
                               (work_id,)).fetchone()
            if row is None:
                err["m"] = "工单不存在"
                return None
            item = self._work_row(row)
            if item["state"] in ("done", "cancelled"):
                err["m"] = f"终态（{item['state']}）不能再改托管"
                return None
            conn.execute("UPDATE work_items SET handoff=?,updated_at=?"
                         " WHERE work_id=? AND state NOT IN ('done','cancelled')",
                         (1 if on else 0, now(), work_id))
            return True

        if self._work_tx(op) is None:
            return None, err.get("m") or "改托管失败（写事务没拿到锁，稍后重试）"
        self.audit(actor, "work.handoff", work_id, {"on": bool(on)})
        return self.get_work(work_id), None

    def cancel_work(self, work_id, reason="", actor="operator"):
        """取消 = 终态。**手上的单也能取消** —— 但取消一个 claimed 的单，
        等于把「正在干活的人」的活抽走，所以审计里记下它原来在谁手上。"""
        err, src = {}, {}

        def op(conn):
            row = conn.execute("SELECT * FROM work_items WHERE work_id=?",
                               (work_id,)).fetchone()
            if row is None:
                err["m"] = "工单不存在"
                return None
            item = self._work_row(row)
            if item["state"] in ("done", "cancelled"):
                err["m"] = f"终态（{item['state']}）不能取消"
                return None
            src["state"], src["holder"] = item["state"], item["claimed_by"]
            t = now()
            conn.execute("UPDATE work_items SET state='cancelled',fail_reason=?,"
                         "finished_at=?,updated_at=?,lease_until=0"
                         " WHERE work_id=? AND state NOT IN ('done','cancelled')",
                         (str(reason or "")[:500], t, t, work_id))
            return True

        if self._work_tx(op) is None:
            return None, err.get("m") or "取消失败（写事务没拿到锁，稍后重试）"
        self.audit(actor, "work.cancel", work_id,
                   {"reason": reason, "from": src.get("state"),
                    "holder": src.get("holder")})
        return self.get_work(work_id), None

    def reclaim_expired(self, now_ts=None, max_attempts=3):
        """租约到期回收：**占着不干活**的单要能自动回到池子里。

        为什么必须有这条：领单是「我先拿着」，而拿着的人可能崩了 / 断线 / 被
        限流卡住。没有回收，一张单会被一个已经不存在的人永久锁死，
        池子看起来有活、实际谁都不干 —— 那是最难查的一类「停摆」。

        回收不是无限重试：`attempts` 到**这张单自己的**阈值
        （建单时 `max_attempts`，没写才用 `max_attempts` 参数兜底 3）就判 `failed`，
        否则一张永远做不完的单会在池子里转到天荒地老，把「有问题」伪装成「在排队」。

        每条 UPDATE 都带 `state='claimed' AND lease_until=?`（原始到期时间）作守卫：
        回收和「持有人刚好续租」是两条并发路，守卫保证**只有真的那条过期记录**
        被回收 —— 否则会出现「刚续上又被回收」。
        """
        t = now_ts if now_ts is not None else now()
        rows = self._q("SELECT * FROM work_items WHERE state='claimed'"
                       " AND lease_until>0 AND lease_until<?", (t,))

        out = []
        for r in rows:
            item = self._work_row(r)
            if item["attempts"] >= self._work_max_attempts(item):
                cur = self._x(
                    "UPDATE work_items SET state='failed',fail_reason=?,"
                    "finished_at=?,updated_at=?,lease_until=0"
                    " WHERE work_id=? AND state='claimed' AND lease_until=?",
                    (f"租约到期 {item['attempts']} 次，判定放弃（持有人 "
                     f"{item['claimed_by']}）", t, t, item["work_id"],
                     item["lease_until"]))
                st = "failed"
            else:
                cur = self._x(
                    "UPDATE work_items SET state='queued',claimed_by='',"
                    "lease_until=0,updated_at=?"
                    " WHERE work_id=? AND state='claimed' AND lease_until=?",
                    (t, item["work_id"], item["lease_until"]))
                st = "queued"
            if cur.rowcount != 1:
                continue      # 这一瞬被续租 / 被结单了：不是该回收的单，不碰
            self.audit("system", "work.reclaim", item["work_id"],
                       {"holder": item["claimed_by"], "to": st,
                        "attempts": item["attempts"]})
            out.append({"work_id": item["work_id"], "to": st,
                        "holder": item["claimed_by"]})
        return out

    def work_stats(self):
        """接单池概况（看板与契约用）。**分状态计数，不合并** ——
        「积压」与「在做」与「做完了」三者的处置完全不同。"""
        rows = self._q("SELECT state, COUNT(*) AS n FROM work_items GROUP BY state")
        by_state = {r["state"]: r["n"] for r in rows}
        holders = self._q(
            "SELECT claimed_by, COUNT(*) AS n FROM work_items"
            " WHERE state='claimed' GROUP BY claimed_by")
        t = now()
        oldest = self._q("SELECT MIN(created_at) AS at FROM work_items"
                         " WHERE state='queued'")
        at = oldest[0]["at"] if oldest else None
        exp = self._q("SELECT MIN(lease_until) AS at FROM work_items"
                      " WHERE state='claimed' AND lease_until>0")
        next_expiry = (round(exp[0]["at"] - t, 1) if exp and exp[0]["at"] else None)
        handoff_q = self._q("SELECT COUNT(*) AS n FROM work_items"
                            " WHERE state='queued' AND handoff=1")
        human_q = self._q("SELECT COUNT(*) AS n FROM work_items"
                          " WHERE state='queued' AND handoff=0")
        return {
            "total": sum(by_state.values()),
            "by_state": by_state,
            "claimed_by": {r["claimed_by"] or "(空)": r["n"] for r in holders},
            "queued_handoff": handoff_q[0]["n"] if handoff_q else 0,
            "queued_human": human_q[0]["n"] if human_q else 0,
            "oldest_queued_age": (round(t - at, 1) if at else None),
            # 租约剩最少的那张 —— 判断「有没有人马上要被回收」只看这个，
            # 不看平均（平均会把「一张快到期」和「十张都还早」抹成同一个数）
            "next_lease_expiry": next_expiry,
        }

    # ---- nonce（防重放） ----
    def remember_nonce(self, key_id, nonce, used_at=None):
        self._x("INSERT OR REPLACE INTO used_nonces(key_id,nonce,used_at)"
                " VALUES(?,?,?)", (key_id, nonce, used_at or now()))

    def used_nonces(self, since=0):
        return self._q("SELECT key_id,nonce,used_at FROM used_nonces"
                       " WHERE used_at>=? ORDER BY used_at", (since,))

    def prune_nonces(self, older_than=0):
        """定期清理过窗口的 nonce。返回删掉的行数（可断言）。"""
        cur = self._x("DELETE FROM used_nonces WHERE used_at<?", (older_than,))
        return cur if isinstance(cur, int) else 0

    # ---- meta（网关自身配置） ----
    def meta_get(self, k, default=None):
        rows = self._q("SELECT v FROM meta WHERE k=?", (k,))
        return rows[0]["v"] if rows else default

    def meta_set(self, k, v):
        self._x("INSERT INTO meta(k,v,updated_at) VALUES(?,?,?)"
                " ON CONFLICT(k) DO UPDATE SET v=excluded.v,updated_at=excluded.updated_at",
                (k, str(v), now()))

    # ---- 俯瞰 ----
    def credential_form(self):
        """凭据在库里的**真实**形态：`hashed` / `mixed` / `plaintext` / `none`。

        `security_posture()["credential"]` 是部署方判断「要不要现在轮换」的依据。
        老库可能留着明文行（早期版本直接存明文），而升级代码不会自动改写历史行 ——
        这时若照样报 `hashed`，就是本仓最不该出的一类假绿：看着绿、其实没加固。

        判据只看库里那一列的形状（`auth.is_hashed()`），不猜、不推断：
        一把都没哈希 = `plaintext`，混着 = `mixed`，全都哈希了才算 `hashed`。
        """
        # 一条 SQL 数完，不逐行 `get_secret_hash()`：那是 N+1（500 个 agent 就 501 次
        # 语句），而这个函数挂在 `/security` 上，会被看板反复调。
        # 判据仍然是 `auth.is_hashed()`（不在 SQL 里重写一遍「什么是哈希」）——
        # 两处各写一遍形状判断，迟早一边认、一边不认。
        hashed = plain = 0
        for r in self._q("SELECT secret FROM agents"):
            v = r["secret"]
            if not v:
                continue
            if _auth.is_hashed(v):
                hashed += 1
            else:
                plain += 1
        if not hashed and not plain:
            return "none"
        if plain and hashed:
            return "mixed"
        return "plaintext" if plain else "hashed"

    def overview(self):
        agents = self.list_agents(limit=100000)
        by_state = {}
        for a in agents:
            by_state[a["state"]] = by_state.get(a["state"], 0) + 1
        subs = self.list_subscriptions()
        msgs = self.list_messages(limit=100000)
        by_msg = {}
        for m in msgs:
            by_msg[m["status"]] = by_msg.get(m["status"], 0) + 1
        batches = {}
        for a in agents:
            if a["batch"]:
                batches[a["batch"]] = batches.get(a["batch"], 0) + 1
        with_hash = 0
        for a in agents:
            if a.get("secret_fp") or a.get("secret"):
                with_hash += 1 if self.get_secret_hash(a["agent_id"]) else 0
        return {
            "agents": {"total": len(agents), "by_state": by_state,
                       "by_batch": batches, "with_credential": with_hash,
                       "tenants": sorted({a["tenant"] for a in agents})},
            "subscriptions": len(subs),
            "messages": {"total": len(msgs), "by_status": by_msg},
            "db": self.path,
        }
