# -*- coding: utf-8 -*-
"""管理台 · 运行态数据源。

设计口径（本仓的规矩，不越线）：

  1. 管理台**不重新实现**上游 `dongjiagoushi/local-agent` 的任何能力。
     它只做两件事：**探测**（那些模块在不在、能不能 import）、**转述**
     （把探测到的模块自报的状态拼成页面）。
  2. 探不到就如实说「无源」，页面显示缺口，**不编数据、不假绿**。
  3. 上游模块的查询接口是**能力名**，本模块按名去取；取不到就不是缺陷，
     是「对端版本尚未提供」。契约见 docs/ADMIN-CONSOLE.md 第 3 节。
"""
import importlib
import os
import sys, json, glob, hmac, hashlib, threading, http.client

DEFAULT_LOCAL_AGENT = os.environ.get("GAPD_LOCAL_AGENT", "")


def local_agent_dir():
    """定位上游 local-agent 子树（piliang 本仓不含它）。

    显式设了 `GAPD_LOCAL_AGENT` 就**以它为准**，不再兜底猜：
    否则「指向空目录」会被自动发现悄悄救回来，无源路径永远测不到，
    「无源时如何降级」就成了没人验证过的分支。
    """
    env = os.environ.get("GAPD_LOCAL_AGENT")
    if env is not None:
        # 显式指定：存在且像 local-agent 才认，否则就是无源（不猜）
        if os.path.isdir(env) and os.path.isfile(os.path.join(env, "run.py")):
            return env
        return None
    for cand in (
        os.path.join(os.getcwd(), "local-agent"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "local-agent"),
    ):
        if os.path.isdir(cand) and os.path.isfile(os.path.join(cand, "run.py")):
            return cand
    return None


class Source:
    """上游运行态数据源（只读探测 + 按能力名取值）。"""

    # 每个模块的「签名函数」：模块能 import 且带着这个函数，才算真可连。
    # 有签名函数做冒烟，能力矩阵才不会被「空壳模块」骗成绿灯。
    PROBES = {
        "dispatcher.engine": "Dispatcher",
        "dispatcher.queue": "overview",
        "dispatcher.reject": "overview",
        "dispatcher.router": "dispatch",
        "collab.engine": "list_entities",
        "collab.store": "get_entity",
        "data.admin": "record_event",
        "entries.adapter": "get_adapter",
        "entries.dashboard": "snapshot",
        "entries.bridge": "list_handles",
    }

    def __init__(self, root=None):
        if root is None:
            self.root = local_agent_dir()
        elif os.path.isdir(root) and os.path.isfile(os.path.join(root, "run.py")):
            self.root = root
        else:
            self.root = None   # 显式给了但不像 local-agent → 无源，不回退猜
        self._imported = {}
        if self.root and self.root not in sys.path:
            sys.path.insert(0, self.root)

    # ---- 基础探测 ----
    @property
    def present(self):
        return bool(self.root)

    def has(self, *relpaths):
        if not self.root:
            return False
        return all(os.path.exists(os.path.join(self.root, p)) for p in relpaths)

    def module(self, name):
        """按名 import 上游模块，失败返回 None（不抛，不影响整页渲染）。"""
        if not self.root:
            return None
        if name in self._imported:
            return self._imported[name]
        try:
            mod = importlib.import_module(name)
        except Exception:
            mod = None
        self._imported[name] = mod
        return mod

    def call(self, module, func, *a, **kw):
        """安全调用：模块/函数不存在或抛错 → 返回 (None, 原因)。"""
        mod = self.module(module)
        if mod is None:
            return None, f"模块 {module} 不可用"
        fn = getattr(mod, func, None)
        if not callable(fn):
            return None, f"{module}.{func} 未提供"
        try:
            return fn(*a, **kw), None
        except Exception as e:  # noqa: BLE001
            return None, f"{module}.{func} 调用失败：{type(e).__name__}: {e}"


# ---------------------------------------------------------------------------
# 运行态能力（管理台用到的全部上游接口，一处集中、可单测）
# ---------------------------------------------------------------------------
def dispatcher_overview(src):
    """调度中枢：队列 / 驳回 / 待办（dispatcher.queue + dispatcher.reject）。

    注意区分两种「空」：
      - 模块取不到        → 无源（改去上游接线）；
      - 模块取到了但报错  → 多半是库里还没建表（先跑一次 schema.init_schema）。
    混为一谈会把「没初始化」误报成「没这个能力」。
    """
    out = {"ok": False, "queue": None, "rejections": None, "pending": None,
           "notes": [], "db_uninit": False}

    def _take(module, func, key):
        val, err = src.call(module, func)
        if err:
            if "no such table" in err or "does not exist" in err:
                out["db_uninit"] = True
            out["notes"].append(err)
        else:
            out[key] = val
        return val

    _take("dispatcher.queue", "overview", "queue")
    _take("dispatcher.reject", "overview", "rejections")
    _take("dispatcher.reject", "pending", "pending")
    # 模块本体能不能 import，决定这是「无源」还是「有源但库未初始化」
    out["module_ok"] = src.module("dispatcher.queue") is not None
    out["ok"] = out["module_ok"]
    return out


def entries_overview(src):
    """三端聚合控制台快照（entries.dashboard.snapshot）。"""
    snap, err = src.call("entries.dashboard", "snapshot")
    if err:
        return {"ok": False, "note": err}
    return {"ok": True, "snapshot": snap}


def collab_overview(src):
    """协作引擎：实体 / 空间 / 版本（collab.engine）。"""
    out = {"ok": False, "entities": None, "spaces": None, "notes": [],
           "db_uninit": False}

    def _take(func, key):
        val, err = src.call("collab.engine", func)
        if err:
            if "no such table" in err or "does not exist" in err:
                out["db_uninit"] = True
            out["notes"].append(err)
        else:
            out[key] = val

    _take("list_entities", "entities")
    _take("space_tree", "spaces")
    out["ok"] = src.module("collab.engine") is not None
    return out


def team_roles(src):
    """团队角色清单：**优先读 team.yaml**（无依赖），roles 模块仅作回退。"""
    import yaml  # 上游 requirements 已含
    if src.root:
        path = os.path.join(src.root, "team.yaml")
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = yaml.safe_load(f) or {}
                roles = data.get("roles") or []
                if roles:
                    return {"ok": True, "roles": roles, "from": "team.yaml"}
            except Exception as e:  # noqa: BLE001
                note = f"team.yaml 解析失败：{e}"
        else:
            note = "team.yaml 不存在"
    else:
        note = "无 local-agent 源"
    reg, err = src.call("roles", "list_roles")
    if err:
        return {"ok": False, "note": (locals().get("note") or err)}
    return {"ok": True, "roles": reg, "from": "roles.REGISTRY"}


def capability_index(src):
    """能力索引：上游 docs/CAPABILITY_INDEX.md 的表格（模块 → 载体文件）。"""
    if not src.root:
        return {"ok": False, "note": "无 local-agent 源"}
    repo = os.path.dirname(src.root)
    path = os.path.join(repo, "docs", "CAPABILITY_INDEX.md")
    if not os.path.isfile(path):
        return {"ok": False, "note": f"{path} 不存在"}
    rows = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if not line.startswith("|") or line.startswith("|---") or "能力" in line:
                continue
            cols = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cols) >= 5:
                rows.append({"capability": cols[1], "keywords": cols[2],
                             "carrier": cols[3].strip("`"), "issue": cols[5] if len(cols) > 5 else ""})
    return {"ok": bool(rows), "rows": rows, "path": path}


def pipelines(src):
    """上游流水线（.cnb.yml）里定义的具名 job / anchor，供「流水线」子页俯瞰。"""
    if not src.root:
        return {"ok": False, "note": "无 local-agent 源"}
    repo = os.path.dirname(src.root)
    path = os.path.join(repo, ".cnb.yml")
    if not os.path.isfile(path):
        return {"ok": False, "note": f"{path} 不存在"}
    anchors, jobs = [], []
    with open(path, "r", encoding="utf-8") as f:
        for i, line in enumerate(f, 1):
            s = line.rstrip("\n")
            if s.lstrip().startswith(".") and "&" in s and ":" in s:
                anchors.append({"line": i, "def": s.strip()})
            m = s.strip()
            if m.startswith("- name:") or m.startswith("name:"):
                jobs.append({"line": i, "name": m.split(":", 1)[1].strip()})
    return {"ok": True, "anchors": anchors, "jobs": jobs, "path": path}


def upstream_repo(src):
    """定位上游仓库根（有 local-agent 才算），用于页面标注「源在哪」。"""
    if not src.root:
        return None
    return os.path.dirname(src.root)
