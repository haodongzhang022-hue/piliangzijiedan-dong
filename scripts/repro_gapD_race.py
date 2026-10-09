# -*- coding: utf-8 -*-
"""差距 D · 8 线程同基于 v0 提交的竞态

用法：python3 scripts/repro_gapD_race.py
修复后：0 异常，主线 vno 无重复，实体指针与版本表一致（PASS）
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("race.db")
from data import admin          # noqa: E402
from collab import engine       # noqa: E402

admin.init()
loc = engine.register_entity("task", "g1", "race", {"v": 0}, owner="agent_a")
engine.grant("agent_a", "agent", "loc://task.g1/*", "rw")

N = 8
barrier = threading.Barrier(N)
results, errors = [], []


def worker(i):
    try:
        barrier.wait()  # 所有人同时出发，最大化 TOCTOU 窗口
        r = engine.update_entity_with_base(loc, {"v": i}, 0, principal="agent_a")
        results.append((i, r["status"], r["vno"]))
    except Exception as e:
        errors.append((i, type(e).__name__, str(e)[:120]))


ts = [threading.Thread(target=worker, args=(i,)) for i in range(N)]
[t.start() for t in ts]
[t.join() for t in ts]

vs = engine.versions_of(loc)
main = [v["vno"] for v in vs if v["status"] != "conflict"]
ent = engine.store.get_entity(loc)
print("results:", sorted(results))
print("errors :", sorted(errors))
print("main vnos:", sorted(main), "entities.version =", ent["version"])

check("并发 0 异常", not errors, str(errors[:2]))
check("主线 vno 无重复", len(main) == len(set(main)), "main=%s" % sorted(main))
check("实体指针与主线一致", ent["version"] == (max(main) if main else 0),
      "entities.version=%s main=%s" % (ent["version"], sorted(main)))
check("成功数 + 冲突数 = 线程数",
      len([r for r in results if r[1] == "ok"]) + len([r for r in results if r[1] == "conflict"]) == N,
      "results=%d" % len(results))

report("差距 D · 8 线程竞态")
