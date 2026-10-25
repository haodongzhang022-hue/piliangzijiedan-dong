# -*- coding: utf-8 -*-
"""Agent 网关 · 回调地址校验（SSRF 前置闸门）。

`endpoint` 是**唯一**由外部决定、将来会被网关主动连接的东西。现在网关只登记、
不拨号，所以它不是当下的漏洞；但只要哪天加上投递 worker，一个指向
`http://169.254.169.254/` 或 `http://10.0.0.5:6379/` 的 endpoint
就是「把服务端当跳板」。这类洞的门槛不是「能不能连」，而是「登记的时候有没有拦」。

**登记时拒，比拨号时拒更好**：登记是低频的（注册一次），登记拦不住就要在
每次投递上重复判，且错误信息只能出现在别人的日志里。

口径（与 SECURITY.md §6 那条「SSRF 防护」对齐）：

- 协议只允许 `http` / `https`（`file://gopher://` 之流直接拒）；
- 必须带主机名，端口必须在 1..65535；
- 主机名不得指向**内网/保留地址**：回环、私有段、链路本地、组播、保留段、
  IPv6 的 `::1` / `fc00::/7` / `fe80::/10`；
- `localhost` 及其子域、云元数据常用名（`metadata` 等）显式拒；
- `allow_private=True` 时（本机/内网调试）放行内网，但**协议与形态仍然校验**
  —— 开关只放松「地址范围」这一条，不是「什么都放」。

为什么不用 `socket.getaddrinfo` 做 DNS 解析：解析结果在登记与投递之间会变
（DNS rebinding），拿解析结果当登记期结论是**假的保证**。真正拨号时必须**再查一次**。
这里的判据是**字面量**级的，能拦住抄来的地址，拦不住精心构造的域名——
所以缺口里写明「投递 worker 必须自己在连接时复验」。
"""
import ipaddress
import os
import re
import socket
import urllib.parse

#: 允许的协议。白名单，不是黑名单 —— 黑名单永远差一个。
ALLOWED_SCHEMES = ("http", "https")

#: 云元数据服务的常用主机名，一眼就知道不该被登记。
#:
#: 名单要**全**才叫墙：字面量判据下，漏一个别名就等于放行一个别名 ——
#: GCP 那台 `169.254.169.254` 至少有 `metadata` / `metadata.google.internal` /
#: `metadata.goog` / `www.metadata` / `documentation` / `documentation.help` 几个
#: 能解析到它的名字（`documentation(.help)` 是最不像元数据的一个，所以最容易漏）。
_METADATA_HOSTS = frozenset({
    "metadata", "metadata.google.internal", "metadata.goog", "www.metadata",
    "documentation", "documentation.help",
    "instance-data", "instance-data.ec2.internal",
})

#: 显式拒的主机名（含子域）
_DENY_HOST_SUFFIXES = ("localhost",)


class EndpointError(ValueError):
    """回调地址不合规。`reason` 是**可正则匹配**的分类码，不是散文。"""

    def __init__(self, reason, detail=""):
        self.reason = reason
        self.detail = detail
        super().__init__(f"{reason}: {detail}" if detail else reason)


#: 字面量里「看着不像 IP、连接器却当 IP」的写法。
#:
#: `getaddrinfo("2130706433")` / `("0x7f000001")` / `("127.1")` / `("0177.0.0.1")`
#: 都会被解析成 `127.0.0.1`，而 `ipaddress.ip_address()` 四个全拒 —— 于是闸门把它们
#: 当成「域名」放过去了。**闸门自己的解析口径必须和 socket 一致**，否则墙就在旁边。
_IP_LIKE = re.compile(r"^(?:0[xX][0-9a-fA-F]+|[0-9.]+)$")

#: CGNAT（`100.64.0.0/10`）。`ipaddress.is_private` 对它是 False，
#: 但那段一样是运营商内网 —— 从服务端发起连接就是在打别人的内网。
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _ip_is_private(ip):
    """IP 是否属于「不该由服务端主动访问」的范围。"""
    return (ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified
            or ip in _CGNAT)


def _literal_ip(host):
    """把主机名当 IP 字面量解析，返回 `ipaddress` 对象或 `None`。

    顺序刻意：先让 `ipaddress` 认（认得最准），认不出再按 `inet_aton` 认
    （Unix 的 inet_aton 认 `127.1` / `0x7f000001` / `2130706433` 这类简写，
    而这正是 `getaddrinfo` 用的解析）。两条都不认才是真域名。
    """
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    if not _IP_LIKE.match(host):
        return None
    try:
        packed = socket.inet_aton(host)   # 4 字节，与 connect() 看到的一致
    except OSError:
        return None
    return ipaddress.ip_address(packed)


def check_endpoint(endpoint, allow_private=False):
    """校验一个回调地址。合规返回规范化后的 URL 串，不合规抛 `EndpointError`。

    `reason` 取值（对接方据此改配置，不用猜）：
      `scheme` / `no_host` / `bad_port` / `metadata_host` /
      `loopback_host` / `private_ip` / `bad_url`
    """
    raw = (endpoint or "").strip()
    if not raw:
        raise EndpointError("no_host", "endpoint 为空")
    try:
        p = urllib.parse.urlsplit(raw)
    except ValueError as e:
        raise EndpointError("bad_url", str(e))
    scheme = (p.scheme or "").lower()
    # 只用一个判断点：写成 `not in (ALLOWED_SCHEMES)` 的变体会让「改白名单」
    # 这一发变异不转红（踩过：15.2 拆了白名单照样全绿，因为判断还硬编码着）。
    if scheme not in ALLOWED_SCHEMES:
        raise EndpointError("scheme", f"只允许 http/https，拿到 {scheme or '空'}")
    host = (p.hostname or "").strip().lower()
    # 去尾点：`http://metadata./` 与 `http://metadata/` 是同一台主机，
    # 但字面量比对会漏掉前者（FQDN 的根点写法）。
    host = host.rstrip(".")
    if not host:
        raise EndpointError("no_host", f"没解析出主机名：{raw}")
    try:
        port = p.port
    except ValueError as e:  # 端口非数字
        raise EndpointError("bad_port", str(e))
    if port is not None and not (0 < port < 65536):
        raise EndpointError("bad_port", f"端口越界：{port}")

    if host in _METADATA_HOSTS:
        raise EndpointError("metadata_host", f"云元数据地址不可登记：{host}")
    # 子域也拒：`metadata.google.internal` 已在名单里，但 `x.metadata.goog`
    # 这类没列进去的还多的是 —— 名单是墙，后缀是墙外面的沟。
    for meta in _METADATA_HOSTS:
        if host.endswith("." + meta):
            raise EndpointError("metadata_host", f"云元数据地址不可登记：{host}")
    for suf in _DENY_HOST_SUFFIXES:
        if host == suf or host.endswith("." + suf):
            raise EndpointError("loopback_host", f"本机地址不可登记：{host}")

    # 字面量 IP 才判范围（域名不解析：见模块 docstring 的 DNS rebinding 说明）。
    # 「字面量」按 socket 的口径算，不是按 `ipaddress` 的口径算 —— 简写/八进制/整数
    # 形式的回环地址在两边的判断不一样，差一点就是一条绕过。
    ip = _literal_ip(host)
    if ip is not None and not allow_private and _ip_is_private(ip):
        raise EndpointError("private_ip", f"内网/保留地址不可登记：{host}")

    return raw


def allow_private():
    """内网地址是否放行（`GATEWAY_ALLOW_PRIVATE_ENDPOINT=1`）。

    默认**不开**：默认放行等于默认没有这道闸门。本机/内网调试时显式打开，
    且开关状态在 `/api/v1/security` 里自报（`ssrf.allow_private`）——
    「开了闸门」和「没装闸门」不能长得一样。
    """
    return os.environ.get("GATEWAY_ALLOW_PRIVATE_ENDPOINT", "") == "1"


def reason_of(exc):
    """把异常归一到 `reason` 码（`EndpointError` 之外的一律 `bad_url`）。"""
    return getattr(exc, "reason", "bad_url")
