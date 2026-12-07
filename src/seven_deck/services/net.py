"""网络边界判定（decisions/0055/0085/0087）。

core/security.py 只保留纯协议中间件；依赖 settings / Host / 公网清单的判定
放在这里，由 main 装配时注入。这样 core 不再 import 上层 users/netutil。
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

from fastapi import Request

from .. import netutil
from ..core.config import settings

DECK_COOKIE_NAMES = netutil.DECK_COOKIE_NAMES


def host_only(value: str) -> str:
    return netutil.host_only(value)


def public_hosts() -> set[str]:
    return netutil.public_hosts()


def is_https(scope) -> bool:
    return netutil.is_https(scope)


def origin_ok(scope) -> bool:
    return netutil.origin_ok(scope)


def client_ip(scope) -> str:
    return netutil.client_ip(scope)


def strip_deck_cookies(cookie_header: str) -> str:
    return netutil.strip_deck_cookies(cookie_header)


def is_public_request(request: Request) -> bool:
    host = request.headers.get("host", "").split(":")[0].strip().lower()
    return bool(host) and host in public_hosts()


def sso_cookie_domain(request: Request) -> str | None:
    host = host_only(request.headers.get("host", ""))
    if host.endswith(".tinyseven.cc"):
        return "tinyseven.cc"
    return None


def is_deck_host(request: Request) -> bool:
    host = host_only(request.headers.get("host", ""))
    if not host:
        return True
    public = (settings.deck_public or "").strip()
    deck_host = ""
    if public:
        deck_host = host_only(public.split("://", 1)[-1].split("/", 1)[0])
    if deck_host and host == deck_host:
        return True
    if host in public_hosts():
        return False
    if not deck_host and host == "deck.tinyseven.cc":
        return True
    if host.endswith(".tinyseven.cc"):
        return False
    return netutil.is_lan_host(host)


#: 100.64/10 是 Tailscale/CGNAT 共享地址，不是全局可路由公网地址。
_INTERNAL_NETWORKS = (ipaddress.ip_network("100.64.0.0/10"),)


def looks_internal(origin: str) -> bool:
    """地址是否只对内网可达（账号中心、handoff 与书架链接共用，评审 P2-1）。

    主机名口径复用 `netutil.is_lan_host()`：`localhost`、`.local`/`.lan`/
    `.internal`/`.home`/`.localdomain` 后缀与单标签主机名（Docker 服务名等）
    都算内网，不能当成公网 origin 下发给浏览器。公网域名（如
    `book.tinyseven.cc`）仍返回 False。

    IP 口径在 `netutil` 的私网/回环/链路本地之外，再拒绝 100.64/10 CGNAT、
    保留段与组播；没有 host 的裸路径一律按不可公网访问处理。
    """
    host = (urlparse(origin).hostname or "").lower()
    if not host:
        return True
    if netutil.is_lan_host(host):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if any(ip.version == net.version and ip in net for net in _INTERNAL_NETWORKS):
        return True
    return bool(
        ip.is_private or ip.is_loopback or ip.is_link_local
        or ip.is_unspecified or ip.is_reserved or ip.is_multicast
    )
