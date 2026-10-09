# -*- coding: utf-8 -*-
"""差距 D · 40 线程并发压测

用法：python3 scripts/repro_gapD_stress.py
修复后：ok=1 conflict=39 err=0，主线 vno 恰好 [1]（PASS）
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("stress.db")
from data import admin          # noqa: E402
from collab import engine       # noqa: E402

admin.init()
engine.grant("agent_a", "agent", "loc://task.g1/*", "rw")
loc = engine.register_entity("task", "g1", "stress", {"v": 0}, owner="agent_a")

N = 40
barrier = threading.Barrier(N)
ok, conf, err = [], [], []


def w(i):
    try:
        barrier.wait()
        r = engine.update_entity_with_base(loc, {"v": i}, 0, principal="agent_a")
        (ok if r["status"] == "ok" else conf).append(r["vno"])
    except Exception as e:
        err.append("%s: %s" % (type(e).__name__, str(e)[:60]))


ts = [threading.Thread(target=w, args=(i,)) for i in range(N)]
[t.start() for t in ts]
[t.join() for t in ts]

vs = engine.store.versions_of(loc, limit=200)
main = [v["vno"] for v in vs if v["status"] != "conflict"]
print("N=%d ok=%d conflict=%d err=%d" % (N, len(ok), len(conf), len(err)))
print("main vnos:", sorted(main), "errors:", err[:3])

check("并发 0 异常", len(err) == 0, str(err[:3]))
check("恰好 1 个成功提交", len(ok) == 1, "ok=%d" % len(ok))
check("其余全部归为冲突", len(conf) == N - 1, "conflict=%d" % len(conf))
check("主线 vno 无重复且恰为 [1]", main == [1], "main=%s" % sorted(main))

report("差距 D · 40 线程压测")
