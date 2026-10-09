# -*- coding: utf-8 -*-
"""发现 E · conflict 版本污染主线（latest_version 不区分 status）

用法：python3 scripts/repro_gapD_conflict_pollution.py
修复后：C 基于真实主线 v1 提交成功（PASS）；未修复：被判 conflict（FAIL）
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("pollution.db")
from data import admin          # noqa: E402
from collab import engine       # noqa: E402

admin.init()
loc = engine.register_entity("task", "g1", "e1", {"v": 0}, owner="agent_a")
engine.grant("agent_a", "agent", "loc://task.g1/*", "rw")

r_a = engine.update_entity_with_base(loc, {"v": 1}, 0, principal="agent_a")
check("A 基于 v0 写 → ok v1", r_a.get("status") == "ok", str(r_a))

r_b = engine.update_entity_with_base(loc, {"v": 9}, 0, principal="agent_a")
check("B 基于 v0 写 → conflict", r_b.get("status") == "conflict", str(r_b))

latest = engine.store.latest_version(loc)
check("latest_version 仍为真实主线 v1（冲突不推进主线）", latest == 1, "latest=%s" % latest)

r_c = engine.update_entity_with_base(loc, {"v": 2}, 1, principal="agent_a")
check("C 基于真实主线 v1 写 → ok（一次冲突不卡死实体）",
      r_c.get("status") == "ok", str(r_c))

report("发现 E · 冲突污染主线")
