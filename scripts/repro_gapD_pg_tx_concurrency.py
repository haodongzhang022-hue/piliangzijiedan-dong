# CP1-b 端到端并发：pg 代码路径 vs sqlite 分支，两条都该 ok=1/conflict=39/err=0/main=[1]
import os, sys, tempfile, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

MODE = sys.argv[1] if len(sys.argv) > 1 else "pg"
d = tempfile.mkdtemp()
if MODE == "pg":
    bootstrap("pg.db", DB_BACKEND="postgresql",
              DB_URL="sqlite:///" + os.path.join(d, "sa.db"))
else:
    bootstrap("sq.db", DB_BACKEND="sqlite", DB_PATH=os.path.join(d, "sq.db"))
from data import admin, db
from collab import engine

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
[t.start() for t in ts]; [t.join() for t in ts]
main = [v["vno"] for v in engine.store.versions_of(loc, limit=200) if v["status"] != "conflict"]
print("[%s] N=%d ok=%d conflict=%d err=%d main=%s" % (MODE, N, len(ok), len(conf), len(err), sorted(main)))
check("[%s] 0 异常" % MODE, len(err) == 0, str(err[:2]))
check("[%s] 恰好 1 个成功提交" % MODE, len(ok) == 1, "ok=%d" % len(ok))
check("[%s] 其余全部 conflict" % MODE, len(conf) == N - 1, "conflict=%d" % len(conf))
check("[%s] 主线 vno 恰为 [1]" % MODE, sorted(main) == [1], "main=%s" % sorted(main))
report("CP1-b 端到端并发 · %s" % MODE)
