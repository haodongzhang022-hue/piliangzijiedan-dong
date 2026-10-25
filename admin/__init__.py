# -*- coding: utf-8 -*-
"""管理台（admin console）。

= 「一个管理页面，下面挂若干子页面」的壳 + 子页面注册表。

分层（单向依赖，不循环）：

    __init__  →  subpages/*  →  source（探测上游运行态）
              →  console（HTML 外壳 + 各页面 render）

运行：

    python3 admin/__init__.py --serve --port 8090      # 起管理台
    python3 admin/__init__.py --render --out admin.html # 渲染静态单文件
    python3 admin/__init__.py --registry                # 列出子页面

上游 local-agent 不在本仓；`GAPD_LOCAL_AGENT=/path/to/dongjiagoushi/local-agent`
指过去，能连上的子页面出真数据，连不上的页面上写明缺少什么。
"""
from . import console, source, subpages  # noqa: F401

__version__ = "0.1.0"
