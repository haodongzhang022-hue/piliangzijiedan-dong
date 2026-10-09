# -*- coding: utf-8 -*-
"""发现 I · pg/sqlalchemy 分支 db.transaction() 自身不成立（_SQLA_Tx 持错对象）

用法：python3 scripts/repro_gapD_pg_tx_path.py
本机无 pg 服务：用 DB_BACKEND=postgresql + sqlite URL 走同一段 _SQLA_* 代码路径，
只验「代码路径语义」，不替代真 pg 验收（属 M1 验收项）。

⚠️ 该项**已知未修**（归 M1 / ADR-0013 跟踪项），脚本预期 FAIL（exit 1）：
   它存在的意义是 fail-loud —— 不让「pg 可用」的假象静默通过。
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

try:
    import sqlalchemy
except ImportError:
    print("缺少 sqlalchemy —— 本项走 pg/sqlalchemy 代码路径，需先 `pip install sqlalchemy`。")
    print("（环境未就绪，不计通过/失败）")
    sys.exit(2)
print("sqlalchemy %s 就绪，走 _SQLA_* 代码路径" % sqlalchemy.__version__)

bootstrap("pg.db", DB_BACKEND="postgresql",
          DB_URL="sqlite:///" + os.path.join(tempfile.mkdtemp(), "sa.db"))
from data import db             # noqa: E402

db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")

commit_ok = rollback_ok = positional_ok = True
try:
    with db.transaction():
        db.execute("INSERT INTO t (v) VALUES ('a')")
except Exception as e:
    commit_ok = False
    print("A. 提交路径 →", type(e).__name__, str(e)[:80])

try:
    with db.transaction():
        db.execute("INSERT INTO t (v) VALUES ('b')")
        raise RuntimeError("boom")
except RuntimeError:
    pass
except Exception as e:
    rollback_ok = False
    print("B. 回滚路径 →", type(e).__name__, str(e)[:80])

try:
    db.execute("INSERT INTO t (v) VALUES (?)", ("x",))
except Exception as e:
    positional_ok = False
    print("C. 位置参数写 →", type(e).__name__, str(e)[:80])

check("pg 分支 transaction() 提交路径可用", commit_ok)
check("pg 分支 transaction() 回滚路径可用", rollback_ok)
check("pg 分支位置参数写可用", positional_ok)

report("发现 I · pg 分支事务底座（已知未修 · fail-loud）")
