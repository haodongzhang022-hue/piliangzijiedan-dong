# -*- coding: utf-8 -*-
"""发现 F · branch 维度不可用（旧约束 UNIQUE(entity_loc, vno) 不含 branch）

用法：python3 scripts/repro_gapD_branch.py
修复后：dev 分支正常写 v1（PASS）；未修复：IntegrityError（FAIL）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("branch.db")
from data import admin          # noqa: E402
from collab import engine       # noqa: E402

admin.init()
loc = engine.register_entity("task", "g1", "f1", {"v": 0}, owner="agent_a")
engine.grant("agent_a", "agent", "loc://task.g1/*", "rw")

r_main = engine.update_entity_with_base(loc, {"v": 1}, 0, principal="agent_a", branch="main")
check("main 分支写 v1 成功", r_main.get("status") == "ok", str(r_main))

try:
    r_dev = engine.update_entity_with_base(loc, {"v": 1}, 0, principal="agent_a", branch="dev")
    check("dev 分支写 v1 成功（branch 维度可用）", r_dev.get("status") == "ok", str(r_dev))
except Exception as e:
    check("dev 分支写 v1 成功（branch 维度可用）", False,
          "%s: %s" % (type(e).__name__, e))

report("发现 F · branch 维度")
