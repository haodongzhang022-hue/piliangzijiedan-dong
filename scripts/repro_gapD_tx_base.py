# -*- coding: utf-8 -*-
"""事务底座 · db.transaction() 能否原子回滚 / 能否嵌套 / 与 db.execute 混用

用法：python3 scripts/repro_gapD_tx_base.py
修复后：回滚生效、嵌套不报错、tx_depth 归零（PASS）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("tx.db")
from data import admin, db, schema  # noqa: E402

admin.init()
check("建表完成（entities 存在）", "entities" in schema.list_tables())

# 实验1: 事务内抛错必须回滚（db.execute 不得提前 commit）
try:
    with db.transaction():
        db.execute("INSERT INTO entities (etype,namespace,entity_id,loc,payload,"
                   "created_at,updated_at) VALUES ('t','n','e1','loc://t.n/e1','{}','x','x')")
        db.execute("INSERT INTO entities (etype,namespace,entity_id,loc,payload,"
                   "created_at,updated_at) VALUES ('t','n','e2','loc://t.n/e2','{}','x','x')")
        raise RuntimeError("boom")
except RuntimeError:
    pass
rows = db.query("SELECT loc FROM entities WHERE etype='t'")
check("事务内抛错 → 整体回滚（0 行）", rows == [], str(rows))

# 实验2: 嵌套事务不得报错
nested_ok = True
try:
    with db.transaction():
        with db.transaction():
            pass
except Exception as e:
    nested_ok = False
    print("  嵌套 BEGIN 报错:", type(e).__name__, e)
check("嵌套事务不报错", nested_ok)

# 实验3: 非 with 用法收尾后 tx_depth 必须归零
tx = db.transaction(); tx.commit()
d1 = getattr(db._thread_local, "tx_depth", 0)
tx = db.transaction(); tx.rollback()
d2 = getattr(db._thread_local, "tx_depth", 0)
check("commit() 后 tx_depth 归零", d1 == 0, "tx_depth=%s" % d1)
check("rollback() 后 tx_depth 归零", d2 == 0, "tx_depth=%s" % d2)

report("事务底座 · 回滚/嵌套/收尾")
