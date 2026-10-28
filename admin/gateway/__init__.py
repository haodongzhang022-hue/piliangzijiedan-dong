# -*- coding: utf-8 -*-
"""Agent 网关（agent gateway）—— 本仓自治的「接入 + 触发 + 消息」控制面。

## 为什么有这一层

管理台（`admin/console.py`）是**观测面**：它只探测、转述上游 `dongjiagoushi`，
不产生任何状态。但 Issue #32 要的是另一件事：

> 「本项目就有管理页面，然后可以被一套规则批量允许其他 agent 注册进来，
>   并形成触发机制、消息机制等全生命周期……相当于 fastapi 的一套接口对其他
>   agent 的项目提供出去……不耦合 dongjiagoushi，而是可以更多 agent 快速接入。」

也就是：**本仓要当一个「接入网关」**，任何 agent 项目（不限于 dongjiagoushi 系）
都能按一份规则注册进来，注册后拿到触发订阅与消息投递能力。

## 分层（单向依赖，不循环）

    gateway/store.py     注册表 / 订阅 / 消息 / 审计流水（sqlite，自持）
    gateway/rules.py     准入规则：声明式策略，批量放行（500 个 agent 靠这层）
    gateway/handlers.py  业务处理：注册、激活、触发、投递、生命周期
    gateway/router.py    FastAPI 风格的路由表 + 中间件链（纯标准库）
    gateway/http.py      stdlib http.server 适配（把 router 挂上端口）

## 与上游的关系（这是硬边界）

网关**不 import 上游任何模块**，也不要求上游改造。
上游 agent 只是「通过 HTTP/JSON 调用网关的客户端」——
它把 `dongjiagoushi` 的耦合，降级成一份**协议**。
所以本层可以直接 `cp -r admin/gateway/ anywhere` 独立部署。

## 快速开始

    python3 -m admin.gateway --serve --port 8091        # 起网关
    python3 -m admin.gateway --rule-templates           # 看内置准入规则
    python3 -m admin.gateway --agents                   # 看已注册 agent

对接手册：`docs/AGENT-ONBOARDING.md`
"""
from . import store, rules, handlers, router, mode, notify  # noqa: F401

__version__ = "0.1.0"
