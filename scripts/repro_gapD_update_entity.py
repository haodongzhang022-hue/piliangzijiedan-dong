# -*- coding: utf-8 -*-
"""update_entity（无 base 版）并发竞态 + 串行链路回归

用法：python3 scripts/repro_gapD_update_entity.py
修复后：串行链路 ok/1 → ok/2，并发 0 异常、vno 无重复（PASS）
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("update.db")
from data import admin          # noqa: E402
from collab import engine       # noqa: E402

admin.init()
engine.grant("agent_a", "agent", "loc://task.g1/*", "rw")

# 1) 串行链路（checkout -> update_with_base）
loc = engine.register_entity("task", "g1", "seq", {"v": 0}, owner="agent_a")
ck = engine.checkout(loc, principal="agent_a")
r1 = engine.update_entity_with_base(loc, {"v": 1}, ck["baseline"], principal="agent_a")
ck2 = engine.checkout(loc, principal="agent_a")
r2 = engine.update_entity_with_base(loc, {"v": 2}, ck2["baseline"], principal="agent_a")
check("串行 A→B 均 ok（v1 → v2）",
      r1["status"] == "ok" and r1["vno"] == 1 and r2["status"] == "ok" and r2["vno"] == 2,
      "%s/%s" % (r1, r2))

# 2) update_entity（无 base）并发
loc2 = engine.register_entity("task", "g1", "nobase", {"v": 0}, owner="agent_a")
N = 6
b = threading.Barrier(N)
errs = []


def w(i):
    try:
        b.wait()
        engine.update_entity(loc2, {"v": i}, principal="agent_a")
    except Exception as e:
        errs.append(type(e).__name__)


ts = [threading.Thread(target=w, args=(i,)) for i in range(N)]
[t.start() for t in ts]
[t.join() for t in ts]
vnos = sorted(v["vno"] for v in engine.versions_of(loc2))
print("update_entity 并发 errors:", errs, "versions:", vnos)
check("update_entity 并发 0 异常", not errs, str(errs))
check("主线 vno 无重复", len(vnos) == len(set(vnos)), "vnos=%s" % vnos)

# 3) conflicts() 仍可列出
cf = engine.conflicts()
check("conflicts() 可正常返回", isinstance(cf["version_conflicts"], list))

report("update_entity · 串行/并发")
