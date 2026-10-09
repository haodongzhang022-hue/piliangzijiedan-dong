# -*- coding: utf-8 -*-
"""发现 H · 旧库「约束 + 数据」双不兼容 → 只重建约束不够

用法：python3 scripts/repro_gapD_legacy_conflict.py
修复后：迁移后主线可写、旧冲突仍在队列、幂等重放（PASS）
"""
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

db_path = bootstrap("legacy.db")
from data import admin  # noqa: E402
from collab import engine, store  # noqa: E402

try:
    from data import migrate
except ImportError:
    print("❌ 未修复基线：没有 data/migrate.py（旧库无法自动迁移）")
    print("❌ FAIL 发现 H · 旧库约束+数据双迁：迁移模块缺失")
    sys.exit(1)

admin.init()
loc = engine.register_entity("task", "h1", "h1", {"v": 0}, owner="agent_a")
engine.grant("agent_a", "agent", "loc://task.h1/*", "rw")

# 还原「旧代码产出的旧库」：旧约束 (entity_loc, vno) + 冲突行占正数 vno
c = sqlite3.connect(db_path)
c.executescript("""
DROP TABLE IF EXISTS schema_migrations;
DROP TABLE versions;
CREATE TABLE versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_loc TEXT NOT NULL, vno INTEGER NOT NULL, payload TEXT DEFAULT '{}',
    author TEXT DEFAULT '', branch TEXT DEFAULT 'main', parent_vno INTEGER DEFAULT 0,
    status TEXT DEFAULT 'open', created_at TEXT,
    UNIQUE(entity_loc, vno)
);
INSERT INTO versions (entity_loc, vno, payload, status) VALUES
 ('loc://task.h1/h1', 1, '{"v":1}', 'open'),
 ('loc://task.h1/h1', 2, '{"c":1}', 'conflict');
""")
c.commit()
c.close()
print("旧库:", [(v["vno"], v["status"]) for v in store.versions_of(loc)])

# -- 迁移后 --
res = migrate.migrate()["results"]
print("migrate #1:", res)
r = engine.update_entity_with_base(loc, {"v": 2}, 1, principal="agent_a")
print("主线写 →", r)
print("conflicts() =", len(engine.conflicts()["version_conflicts"]), "条")

check("迁移后唯一键含 branch", ("entity_loc", "branch", "vno") in migrate._unique_cols("versions"),
      str(migrate._unique_cols("versions")))
check("旧冲突已搬入负数编号",
      any(v["vno"] < 0 and v["status"] == "conflict" for v in store.versions_of(loc)),
      str([(v["vno"], v["status"]) for v in store.versions_of(loc)]))
check("迁移后主线可写（不再撞旧 conflict 占位）", r.get("status") == "ok", str(r))
check("旧冲突仍在受理队列", len(engine.conflicts()["version_conflicts"]) == 1)

second = migrate.migrate()["results"]
print("migrate #2（幂等重放）:", second)
check("幂等重放无副作用", all(x["status"] in ("already", "skip") for x in second), str(second))

report("发现 H · 旧库约束+数据双迁")
