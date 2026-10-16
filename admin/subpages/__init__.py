# -*- coding: utf-8 -*-
"""管理台子页面注册表。

一个子页面 = 一份声明：

    SubPage(key, title, module, builder, order=100, desc="",
            needs=(), source="")

  - key      唯一标识，出现在 URL `/#/<key>`；
  - title    导航与页头显示名；
  - module   数据来源模块的「相对路径」，用于运行时探测可否 import；
  - builder  `fn(ctx) -> Block[]`，把运行态快照渲染成结构化区块；
  - needs    该页依赖的运行态能力（`ctx` 上的键），缺了就在页面上写清楚，
             不假装有数据（本仓的规矩：不许假绿）。
"""
import importlib
import os

_HERE = os.path.dirname(os.path.abspath(__file__))


class SubPage:
    def __init__(self, key, title, module, builder, order=100, desc="",
                 needs=(), source=""):
        self.key = key
        self.title = title
        self.module = module
        self.builder = builder
        self.order = order
        self.desc = desc
        self.needs = tuple(needs)
        self.source = source

    def available(self, local_agent_dir=None):
        """数据来源模块此刻是否可 import。

        本仓（piliang）只放交付物，不放 local-agent 子树；子页面能否出数，
        取决于上游 dongjiagoushi 的 local-agent 是否在 sys.path /
        GAPD_LOCAL_AGENT 指向它。探测失败不是异常，是「本页当前无源」。
        """
        root = local_agent_dir or os.environ.get("GAPD_LOCAL_AGENT", "")
        if root and os.path.isdir(root):
            mod_dir = os.path.join(root, self.module.replace(".", os.sep))
            if not (os.path.isdir(mod_dir) or os.path.isfile(mod_dir + ".py")):
                return False
        try:
            if root and root not in os.sys.path:
                os.sys.path.insert(0, root)
            importlib.import_module(self.module)
            return True
        except Exception:
            return False

    def describe(self, local_agent_dir=None):
        return {
            "key": self.key,
            "title": self.title,
            "module": self.module,
            "order": self.order,
            "desc": self.desc,
            "needs": list(self.needs),
            "source": self.source,
            "available": self.available(local_agent_dir),
        }


def _load_all():
    """收集全部子页面（本包下除 __init__ 外的每个模块导出一个 `PAGE`）。"""
    pages = []
    for fn in sorted(os.listdir(_HERE)):
        if not fn.endswith(".py") or fn == "__init__.py":
            continue
        mod = importlib.import_module(f"{__name__}.{fn[:-3]}")
        page = getattr(mod, "PAGE", None)
        if isinstance(page, SubPage):
            pages.append(page)
    return pages


def registry(local_agent_dir=None):
    """返回全部子页面描述（按 order 排，导航顺序即此）。"""
    pages = sorted(_load_all(), key=lambda p: (p.order, p.key))
    return [p.describe(local_agent_dir) for p in pages]


def get(key, local_agent_dir=None):
    for p in _load_all():
        if p.key == key:
            return p
    return None


def nav_items(local_agent_dir=None):
    """导航项（子页面列表），供管理台外壳渲染侧边栏。"""
    return [
        {"key": d["key"], "title": d["title"], "desc": d["desc"],
         "available": d["available"]}
        for d in registry(local_agent_dir)
    ]
