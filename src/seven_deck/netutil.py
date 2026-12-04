"""网络边界的小工具：公网 Host、TLS 判定、客户端 IP、同源判定。

这些判断以前散在 `main.py` 里；P0 安全整改（decisions/0084）后 CSRF 中间件、
ABS 代理 WebSocket 与登录限流都要用同一套口径，集中在这里避免三份实现漂移。
"""

from __future__ import annotations

import ipaddress

from .config import settings

#: deck 自己的凭据 Cookie。转发给 reader / Calibre-Web / 其他内部服务前一律剥离：
#: host-only 只是浏览器的边界，服务端把整串 Cookie 原样转发等于把边界送给别人。
DECK_COOKIE_NAMES = frozenset(
    {"deck_session", "deck_sso", "deck_saved", "deck_logged_out"}
)

#: 内网/本机常见后缀。只用于「这次登录是不是 deck 自己的运维入口」，
#: 不放宽任何公网域名。
_LAN_SUFFIXES = (".local", ".lan", ".internal", ".home", ".localdomain", ".localhost")


def strip_deck_cookies(cookie_header: str) -> str:
    """从 Cookie 头删掉 `deck_*`，其余（目标应用自己的）原样保留。"""
    kept: list[str] = []
    for raw in (cookie_header or "").split(";"):
        item = raw.strip()
        if not item:
            continue
        name = item.split("=", 1)[0].strip()
        if name in DECK_COOKIE_NAMES:
            continue
        kept.append(item)
    return "; ".join(kept)


def host_only(value: str) -> str:
    """Host 头 / URL 主机部分 → 小写主机名（去端口，IPv6 去方括号）。"""
    host = (value or "").strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else host
    return host.split(":", 1)[0]


def is_lan_host(host: str) -> bool:
    """LAN / localhost / 私网 IP / 单标签主机名（如 `testserver`、容器名）。

    公网域名一律返回 False；`_is_deck_host()` 靠这个把「未知公网 host」挡在外面。
    """
    host = host_only(host)
    if not host:
        return False
    if host == "localhost" or host.endswith(_LAN_SUFFIXES):
        return True
    if "." not in host:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(addr.is_private or addr.is_loopback or addr.is_link_local)


def public_hosts() -> set[str]:
    """配置里写明的公网域名（小写、去端口）。每次现算，测试会改 settings。"""
    urls = (
        settings.deck_public,
        settings.emby_public,
        settings.abs_public,
        settings.mp_public,
        settings.calibre_public,
    )
    hosts: set[str] = set()
    for url in urls:
        if not url.startswith("https://"):
            continue
        hosts.add(url[len("https://"):].split("/")[0].split(":")[0].lower())
    return hosts


def host_of(scope: dict) -> str:
    """Host 头原样（含端口），用于同源比较。"""
    for key, value in scope.get("headers") or []:
        if key == b"host":
            return value.decode("latin-1").strip()
    return ""


def is_https(scope: dict) -> bool:
    """这次请求走没走 TLS（与 decisions/0056 的口径一致）。

    判错的代价不对称：LAN 上还有 `http://<nas-ip>:9100` 的用法，给明文请求发
    `secure` cookie 等于当场把人登不出去，所以宁可漏判成明文。
    """
    if scope.get("scheme") in ("https", "wss"):
        return True
    host = ""
    forwarded = ""
    for key, value in scope.get("headers") or []:
        if key == b"host" and not host:
            host = value.decode("latin-1").strip().lower().split(":")[0]
        elif key == b"x-forwarded-proto" and not forwarded:
            forwarded = value.decode("latin-1").split(",")[0].strip().lower()
    if host and host in public_hosts():
        return True
    return forwarded == "https"


def expected_origin(scope: dict) -> str:
    """从请求自身推出期望源：真实 scheme + Host（含端口）。"""
    scheme = "https" if is_https(scope) else "http"
    return f"{scheme}://{host_of(scope)}"


def _norm_origin(value: str) -> str:
    return (value or "").strip().rstrip("/").lower()


def origin_ok(scope: dict) -> bool:
    """同源判定（fail-closed）。

    浏览器强制信号优先 `Origin`；没有时退到 `Sec-Fetch-Site`。
    两个都没有 → False（调用方按 403/1008 处理）。
    """
    origin = ""
    site = ""
    for key, value in scope.get("headers") or []:
        if key == b"origin" and not origin:
            origin = value.decode("latin-1").strip()
        elif key == b"sec-fetch-site" and not site:
            site = value.decode("latin-1").strip().lower()
    if origin:
        if origin.lower() == "null":
            return False
        return _norm_origin(origin) == _norm_origin(expected_origin(scope))
    if site:
        return site == "same-origin"
    return False


def _is_trusted_proxy(host: str) -> bool:
    """对端是 loopback / 私网才信任它转发的 X-Real-IP / X-Forwarded-For。

    公网客户端自带这些头不能信，否则换头即可绕过登录限流。
    """
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(addr.is_loopback or addr.is_private or addr.is_link_local)


def _header(scope: dict, name: bytes) -> str:
    for key, value in scope.get("headers") or []:
        if key == name:
            return value.decode("latin-1").strip()
    return ""


def client_ip(scope: dict) -> str:
    """登录限流用的客户端 IP。

    默认用 TCP 对端；只有对端是 loopback/私网（Lucky/nginx 在本机或内网）时，
    才采信它覆盖的 `X-Real-IP`，没有再看 `X-Forwarded-For` 第一跳。
    """
    peer = ""
    client = scope.get("client")
    if client:
        peer = str(client[0] or "")
    if peer and _is_trusted_proxy(peer):
        real = _header(scope, b"x-real-ip")
        if real:
            return real
        forwarded = _header(scope, b"x-forwarded-for")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return peer or "unknown"
