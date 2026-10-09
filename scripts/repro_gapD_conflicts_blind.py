# -*- coding: utf-8 -*-
"""发现 G · conflicts() 在负数编号后静默丢冲突（走 vno DESC LIMIT 50 窗口）

用法：python3 scripts/repro_gapD_conflicts_blind.py
修复后：主线 60 版 + 3 冲突 → conflicts() 恒为 3（PASS）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("blind.db")
from data import admin, db      # noqa: E402
from collab import engine, store  # noqa: E402

admin.init()
loc = engine.register_entity("task", "g1", "g1", {"v": 0}, owner="agent_a")
engine.grant("agent_a", "agent", "loc://task.g1/*", "rw")

for i in range(1, 61):                       # 主线推到 60 版
    store.add_version(loc, i, {"v": i}, author="agent_a", parent_vno=i - 1, status="open")
store.update_entity_payload(loc, {"v": 60}, 60)

for i in range(3):                           # 3 个冲突提案（落负数编号）
    r = engine.update_entity_with_base(loc, {"c": i}, 0, principal="agent_a")
    assert r["status"] == "conflict", r

db_rows = db.query_one(
    "SELECT COUNT(*) AS c FROM versions WHERE entity_loc=? AND status='conflict'",
    (loc,))["c"]
visible = len(engine.conflicts()["version_conflicts"])
window = store.versions_of(loc)

check("DB 内实际冲突行 = 3", db_rows == 3, "db_rows=%s" % db_rows)
check("versions_of 窗口（limit=50）看不到全部冲突",
      len([v for v in window if v["status"] == "conflict"]) < 3,
      "窗口内可见 %s" % len([v for v in window if v["status"] == "conflict"]))
check("conflicts() 直查恒取 3 条（不受窗口截断）", visible == 3,
      "conflicts()=%s（期望 3）" % visible)

report("发现 G · conflicts() 窗口截断")
