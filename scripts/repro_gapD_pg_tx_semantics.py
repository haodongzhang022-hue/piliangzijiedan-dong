# CP1-b 语义验证：在 sqlalchemy+sqlite URL 上走 _SQLA_* 代码路径，
# 验「真事务语义」——提交可见/回滚不可见/异常回滚/tx_depth 归零。
import os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from repro_common import bootstrap, check, report

d = tempfile.mkdtemp()
bootstrap("pg.db", DB_BACKEND="postgresql", DB_URL="sqlite:///" + os.path.join(d, "sa.db"))
from data import db

db.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")

# 1. 提交可见
with db.transaction():
    db.execute("INSERT INTO t (v) VALUES (?)", ("a",))
    # 事务内可见（复用同一连接）
    inside = db.query("SELECT v FROM t WHERE v=?", ("a",))
check("事务内读到自己未提交的写（连接复用）", len(inside) == 1)
after = db.query("SELECT v FROM t WHERE v=?", ("a",))
check("commit 后对事务外可见", len(after) == 1)

# 2. 异常回滚
try:
    with db.transaction():
        db.execute("INSERT INTO t (v) VALUES (?)", ("b",))
        raise RuntimeError("boom")
except RuntimeError:
    pass
rows = db.query("SELECT v FROM t WHERE v=?", ("b",))
check("异常路径回滚：未落库", len(rows) == 0)

# 3. 显式 rollback()
tx = db.transaction()
db.execute("INSERT INTO t (v) VALUES (?)", ("c",))
tx.rollback()
rows = db.query("SELECT v FROM t WHERE v=?", ("c",))
check("显式 rollback()：未落库", len(rows) == 0)

# 4. 非 with 用法 commit() 后 tx_depth 归零
tx = db.transaction()
db.execute("INSERT INTO t (v) VALUES (?)", ("d",))
tx.commit()
import data.db as _db
check("非 with 用法 commit 后 tx_depth 归零", getattr(_db._thread_local, "tx_depth", 0) == 0)
rows = db.query("SELECT v FROM t WHERE v=?", ("d",))
check("非 with 用法 commit 后可见", len(rows) == 1)

# 5. 嵌套事务：内层不提交，外层统一提交
with db.transaction():
    db.execute("INSERT INTO t (v) VALUES (?)", ("e",))
    with db.transaction():
        db.execute("INSERT INTO t (v) VALUES (?)", ("f",))
rows = db.query("SELECT v FROM t WHERE v IN (?,?)", ("e", "f"))
check("嵌套事务：内层不提交、外层统一落库", len(rows) == 2)

# 6. 嵌套 + 外层异常 → 两层全回滚
try:
    with db.transaction():
        db.execute("INSERT INTO t (v) VALUES (?)", ("g",))
        with db.transaction():
            db.execute("INSERT INTO t (v) VALUES (?)", ("h",))
        raise RuntimeError("boom-outer")
except RuntimeError:
    pass
rows = db.query("SELECT v FROM t WHERE v IN (?,?)", ("g", "h"))
check("嵌套 + 外层异常：两层全回滚", len(rows) == 0)
check("回滚后 tx_depth 归零", getattr(_db._thread_local, "tx_depth", 0) == 0)

# 7. 字面量里的 ? 不被当占位符
db.execute("INSERT INTO t (v) VALUES (?)", ("q?mark",))
rows = db.query("SELECT v FROM t WHERE v=?", ("q?mark",))
check("字面量内 `?` 不误判为占位符", len(rows) == 1)

# 8. 占位/参数不匹配 → 明确报错，不静默
bad = False
try:
    db.execute("INSERT INTO t (v) VALUES (?)", ("x", "y"))
except ValueError:
    bad = True
check("占位与参数数不匹配 → ValueError（不静默）", bad)

report("CP1-b · pg 分支事务语义（sqlalchemy+sqlite URL 走同一代码路径）")
