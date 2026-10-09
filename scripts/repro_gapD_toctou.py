# -*- coding: utf-8 -*-
"""差距 D · TOCTOU 窗口（两段式：窗口段只证窗口存在，真实路径段才是修复凭据）

用法：python3 scripts/repro_gapD_toctou.py

⚠️ 窗口段**手工拆开**「读 latest → 写新版本」两步（不走 update_entity_with_base），
   所以修与不修都会撞唯一键——它只证「窗口存在」，**不能**判修复成败。
   修复凭据在真实路径段（走 update_entity_with_base）。
"""
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

bootstrap("toctou.db")
from data import admin, db      # noqa: E402
from collab import store, engine  # noqa: E402

admin.init()

# ---------- 第 1 段：手工两步（仅证明窗口存在） ----------
loc = engine.register_entity("task", "g1", "toctou", {"v": 0}, owner="agent_a")
read_done = threading.Barrier(2)
base = {}


def writer(tag):
    latest = store.latest_version(loc, "main")   # 两步之一：读
    base[tag] = latest
    read_done.wait()                             # ← 窗口就在这里
    store.add_version(loc, latest + 1, {"by": tag}, author=tag,
                      branch="main", parent_vno=latest, status="open")


errs = []


def run(tag):
    try:
        writer(tag)
    except Exception as e:
        errs.append("%s: %s: %s" % (tag, type(e).__name__, str(e)[:70]))
        try:
            db.connect().rollback()   # 收尾遗留的隐式事务，别把后续写全堵成 locked
        except Exception:
            pass


ts = [threading.Thread(target=run, args=(t,)) for t in ("A", "B")]
[t.start() for t in ts]
[t.join() for t in ts]

window_proven = len(base) == 2 and base.get("A") == base.get("B")
print("[窗口段] 两个写者各自读到的 base:", base)
print("[窗口段] 手工两步写入异常:", errs or "无")
check("窗口存在（两写者读到同一 base）", window_proven, "base=%s" % base)

# ---------- 第 2 段：真实路径（走 update_entity_with_base，验证修复） ----------
loc2 = engine.register_entity("task", "g1", "toctou_real", {"v": 0}, owner="agent_a")
N = 8
bar = threading.Barrier(N)
ok = conflict = other = 0
real_errs = []
lock = threading.Lock()


def real_writer(tag):
    global ok, conflict, other
    bar.wait()
    try:
        r = engine.update_entity_with_base(loc2, {"by": tag}, 0, principal="agent_a")
        with lock:
            if r["status"] == "ok":
                ok += 1
            elif r["status"] == "conflict":
                conflict += 1
            else:
                other += 1
    except Exception as e:
        with lock:
            real_errs.append("%s: %s: %s" % (tag, type(e).__name__, str(e)[:60]))


ts = [threading.Thread(target=real_writer, args=(t,)) for t in range(N)]
[t.start() for t in ts]
[t.join() for t in ts]

print("[真实路径段] %d 线程同基于 v0 提交 → ok=%d conflict=%d other=%d err=%d"
      % (N, ok, conflict, other, len(real_errs)))
if real_errs:
    print("[真实路径段] 异常:", real_errs[:3])
mainline = [v["vno"] for v in store.versions_of(loc2) if v["status"] != "conflict"]
print("[真实路径段] 主线 vno:", sorted(mainline))

check("真实路径 0 异常", not real_errs, str(real_errs[:3]))
check("真实路径恰好 1 个成功提交", ok == 1, "ok=%d" % ok)
check("真实路径其余归为冲突", conflict == N - 1, "conflict=%d" % conflict)
check("真实路径主线 vno 无重复且恰为 [1]", mainline == [1], "mainline=%s" % sorted(mainline))

report("差距 D · TOCTOU 窗口 + 真实路径")
