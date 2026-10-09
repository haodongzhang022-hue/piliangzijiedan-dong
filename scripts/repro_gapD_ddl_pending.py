# -*- coding: utf-8 -*-
"""新🔴 DDL 循环快路径 · 信号灯（新增 DDL 不得静默 / 健康库 DDL 循环不阻塞）

两个面：
  A. **新增 DDL 不得静默**：`SCHEMA_DDL` 追加一条（如 PR #161 加索引）后，
     `schema.ddl_pending()` 必须报出来——否则「11 处入口都升级既有库」的承诺
     在 DDL 这一半不成立。
  B. **健康库 DDL 循环走快路径**：DDL 已全部物化时，长写事务下 `init_schema()`
     不得被写锁阻塞（否则每加一条 `CREATE ... IF NOT EXISTS`，读热路径又回到
     🔴1 的老样子，而第 9 组信号灯仍绿 = 假绿）。

用法：python3 scripts/repro_gapD_ddl_pending.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("ddl.db")
from data import schema   # noqa: E402

try:
    schema.ddl_pending
except AttributeError:
    print("❌ 未修复基线：schema 无 ddl_pending()（DDL 循环无快路径、无探测）")
    print("❌ FAIL 新🔴 DDL 循环快路径")
    sys.exit(1)

HOLD = 2.0
THRESHOLD = 0.5

# ---- A. 新增 DDL 必须被探测到 ----
schema.init_schema()
check("健康库 ddl_pending() 为空", schema.ddl_pending() == [],
      "pending=%s" % schema.ddl_pending()[:5])
_orig = list(schema.SCHEMA_DDL)
schema.SCHEMA_DDL.append(
    "CREATE INDEX IF NOT EXISTS idx_versions_status ON versions(status)")
check("新增 DDL 被 ddl_pending() 探测到（不静默）",
      "idx_versions_status" in schema.ddl_pending(),
      "pending=%s" % schema.ddl_pending()[:5])

# ---- B. 健康库 + 已物化 DDL：长写事务下不阻塞 ----
def hold_write_lock(ev):
    import sqlite3
    c = sqlite3.connect(os.environ["DB_PATH"], timeout=30, isolation_level=None,
                        check_same_thread=False)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("BEGIN IMMEDIATE")
    c.execute("INSERT INTO agents (agent_id, role, status, spec, created_at, updated_at)"
              " VALUES ('lock_holder','x','active','{}','t','t')")
    ev.set()
    time.sleep(HOLD)
    c.execute("COMMIT")
    c.close()


# 先把新 DDL 物化（慢路径会等写锁，属正确行为），再验快路径
schema.init_schema()
check("新增 DDL 落地后 ddl_pending() 归零", schema.ddl_pending() == [],
      "pending=%s" % schema.ddl_pending()[:5])

ev = threading.Event()
t = threading.Thread(target=hold_write_lock, args=(ev,))
t.start()
assert ev.wait(5), "写锁持有者未就绪"
time.sleep(0.1)
err = None
t0 = time.time()
try:
    schema.init_schema()
except Exception as e:
    err = "%s: %s" % (type(e).__name__, e)
elapsed = time.time() - t0
t.join()

check("健康库 init_schema() 不抛错", err is None, err or "")
check("健康库 DDL 循环走快路径（%.3fs < %.1fs）" % (elapsed, THRESHOLD),
      elapsed < THRESHOLD,
      "实测 %.3fs；接近 %.1fs 说明 DDL 循环无快路径（每加一条 DDL 都抢写锁）"
      % (elapsed, HOLD))

schema.SCHEMA_DDL[:] = _orig
report("新🔴 DDL 循环快路径（新增 DDL 不静默 + 健康库不阻塞）")
