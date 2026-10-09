# -*- coding: utf-8 -*-
"""差距 D 复现脚本 · 公共前置（🐛🟡1/🟡3 收口）

用法（从本仓库根目录执行，无需 `cd local-agent`）：

    python3 scripts/repro_gapD_stress.py

前置：`local-agent/` 目录存在（本仓库不含它——它是上游 `dongjiagoushi` 的子树，
见 README-REPRO.md 的「前置条件」）。脚本自行把 `local-agent/` 加进 `sys.path`，
并把 `DB_PATH` 指到临时库，**只读复现、不碰运行时库、不改仓库**。

约定（🐛🟡1：脚本必须能当信号灯）：
  - 每个脚本末尾用 `report(...)` 判定通过/失败；
  - 失败 → 打印 `❌ FAIL` 并 `sys.exit(1)`；通过 → `✅ PASS` / `exit 0`。
"""
import os
import sys
import tempfile

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 上游 local-agent/ 子树位置：默认同级目录，可用 GAPD_LOCAL_AGENT 覆盖
LOCAL_AGENT = os.environ.get("GAPD_LOCAL_AGENT", os.path.join(REPO_ROOT, "local-agent"))


def bootstrap(db_name="repro.db", **env):
    """装配运行环境：sys.path + 临时 DB_PATH（+ 可选环境变量）。返回 DB 路径。"""
    if not os.path.isdir(LOCAL_AGENT):
        sys.stderr.write(
            "缺少 local-agent/ —— 复现脚本打的是上游仓库 dongjiagoushi 的子树。\n"
            "请按 README-REPRO.md 准备前置仓库后再跑。\n")
        sys.exit(2)
    sys.path.insert(0, LOCAL_AGENT)
    db_path = os.path.join(tempfile.mkdtemp(prefix="gapD-"), db_name)
    os.environ["DB_PATH"] = db_path
    os.environ.setdefault("DB_BACKEND", "sqlite")
    for k, v in env.items():
        os.environ[k] = v
    return db_path


_results = []


def check(label, ok, detail=""):
    """记一条断言（🐛🟡1：没有断言的脚本当不了信号灯）。"""
    _results.append((label, bool(ok), detail))
    print("  %s %s%s" % ("✅" if ok else "❌", label, (" — " + detail) if detail else ""))


def report(title):
    """汇总并决定退出码：全过 exit 0，有失败 exit 1。"""
    bad = [r for r in _results if not r[1]]
    print()
    if bad:
        print("❌ FAIL %s：%d/%d 项未通过" % (title, len(bad), len(_results)))
        sys.exit(1)
    print("✅ PASS %s：%d/%d 项通过" % (title, len(_results), len(_results)))
    sys.exit(0)
