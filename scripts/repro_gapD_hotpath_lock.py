# -*- coding: utf-8 -*-
"""🔴1 读热路径写锁回归 · 信号灯（健康库快路径）

`init_schema()` 是 gid / sentinel / dispatcher×5 / webui×2 / dev_team 的必经点。
迁移下沉后若在**健康库**上仍无条件跑 DDL + 开 `BEGIN IMMEDIATE`，一次纯读也会
抢写锁 → 被并发写事务阻塞到 busy_timeout，读路径被写锁串行化甚至 `database is locked`。

判据：另一连接持写锁 HOLD 秒，期间健康库 `init_schema()` 必须近 0 耗时。
  快路径在 → ✅ PASS（耗时 < 阈值）
  快路径没了（迁移无条件跑）→ ❌ FAIL，exit 1

用法：python3 scripts/repro_gapD_hotpath_lock.py
"""
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("hotpath.db")
from data import schema   # noqa: E402

try:
    from data import migrate
except ImportError:
    print("该基线没有 data/migrate.py（迁移未下沉），不存在本回归。")
    print("✅ N/A 健康库快路径：迁移未接入，读热路径无写锁风险")
    sys.exit(0)

HOLD = 2.0       # 写锁持有秒数（< busy_timeout=5000ms，避免与「超时」混淆）
THRESHOLD = 0.5  # 健康库 init_schema() 耗时上限

# 健康库：建表 + 迁移完成（标记已落 = 快路径的判据成立）
schema.init_schema()
from data import db   # noqa: E402
marks = {r["version"] for r in db.query("SELECT version FROM schema_migrations")}
check("库已进入健康态（M1/M2 标记已落）",
      {migrate.M1, migrate.M2} <= marks, "marks=%s" % sorted(marks))

started = threading.Event()


def hold_write_lock():
    import sqlite3
    c = sqlite3.connect(os.environ["DB_PATH"], timeout=30, isolation_level=None,
                        check_same_thread=False)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("BEGIN IMMEDIATE")
    c.execute("INSERT INTO agents (agent_id, role, status, spec, created_at, updated_at)"
              " VALUES ('lock_holder','x','active','{}','t','t')")
    started.set()
    time.sleep(HOLD)
    c.execute("COMMIT")
    c.close()


t = threading.Thread(target=hold_write_lock)
t.start()
assert started.wait(5), "写锁持有者未就绪"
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
check("健康库 init_schema() 不被写锁阻塞（%.3fs < %.1fs）" % (elapsed, THRESHOLD),
      elapsed < THRESHOLD,
      "实测 %.3fs；若接近 %.1fs 说明快路径缺失（读路径在抢写锁）" % (elapsed, HOLD))

report("🔴1 健康库快路径（长写事务下 init_schema 不阻塞）")
