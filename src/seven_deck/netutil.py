"""网络边界的小工具：公网 Host、TLS 判定、客户端 IP、同源判定。

这些判断以前散在 `main.py` 里；P0 安全整改（decisions/0085）后 CSRF 中间件、
ABS 代理 WebSocket 与登录限流都要用同一套口径，集中在这里避免三份实现漂移。
"""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

from .core.config import origin_of, settings

#: deck 自己的凭据 Cookie。转发给 reader / Calibre-Web / 其他内部服务前一律剥离：
#: host-only 只是浏览器的边界，服务端把整串 Cookie 原样转发等于把边界送给别人。
DECK_COOKIE_NAMES = frozenset(
    {"deck_session", "deck_sso", "deck_saved", "deck_logged_out"}
)

#: 内网/本机常见后缀。只用于「这次登录是不是 deck 自己的运维入口」，
#: 不放宽任何公网域名。
_LAN_SUFFIXES = (".local", ".lan", ".internal", ".home", ".localdomain", ".localhost")

#: 数字/十六进制数字标签组成的 host（`127.1`、`0177.0.0.1`、`0x7f.1`、
#: `2130706433`）。浏览器会把它们按 inet_aton 的 legacy IPv4 解释，判定时
#: 必须与 Chromium 同口径，不能只看 `[0-9.]`。
_NUMERIC_HOST_RE = re.compile(
    r"^(?:0[xX][0-9a-fA-F]+|[0-9]+)(?:\.(?:0[xX][0-9a-fA-F]+|[0-9]+))*$"
)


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
    """Host 头 / URL 主机部分 → 小写主机名（去端口、IPv6 去方括号、FQDN 去末尾点）。"""
    host = (value or "").strip().lower()
    if not host:
        return ""
    if host.startswith("["):
        end = host.find("]")
        return host[1:end] if end > 0 else host
    # 裸 IPv6（没有方括号）里冒号属于地址本身，不能当端口切掉。
    if host.count(":") > 1:
        return host.rstrip(".")
    return host.split(":", 1)[0].rstrip(".")


def is_lan_host(host: str) -> bool:
    """LAN / localhost / 私网 / 保留地址 / 单标签主机名（如 `testserver`、容器名）。

    公网域名与公网 IP 一律返回 False；`_is_deck_host()` 靠这个把「未知公网
    host」挡在外面。判定顺序（design v2 §4.3）：

    1. `localhost` 与 `.local`/`.lan`/`.internal`/`.home`/`.localdomain` 后缀；
    2. 先按 IP 解析：`not ip.is_global` 覆盖 RFC1918、回环、链路本地、保留段、
       组播、未指定与 100.64/10 CGNAT；公网 IPv4/IPv6 返回 False；
    3. 数字/十六进制标签组成的 legacy IPv4（`127.1`、`0177.0.0.1`、`0x7f.1`、
       `2130706433`）用 `socket.inet_aton()` 解析后再按 IP 判定；解析失败一律
       按内网（fail-closed），不把畸形数字 host 当公网；
    4. 没有点的单标签主机名按内网（Docker 服务名）。
    """
    host = host_only(host)
    if not host:
        return False
    if host == "localhost" or host.endswith(_LAN_SUFFIXES):
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        addr = None
    if addr is not None:
        return not addr.is_global
    if _NUMERIC_HOST_RE.fullmatch(host):
        try:
            legacy = socket.inet_ntoa(socket.inet_aton(host))
        except OSError:
            # 数字形状但不是合法 legacy IPv4（如 999.999.999.999）：按内网处理，
            # 不把一个浏览器也解析不了的 host 当成公网下发。
            return True
        try:
            return not ipaddress.ip_address(legacy).is_global
        except ValueError:
            return True
    return "." not in host


def public_hosts() -> set[str]:
    """配置里**显式写明**的公网域名（小写、去端口）。每次现算，测试会改 settings。

    只收 `*_PUBLIC_URL` raw 值：派生属性（例如 `calibre_public`）会回退内网
    `*_URL`，不能拿来判断“这次请求是不是公网 TLS”。`effective_book_public_raw`
    让 book 域（reader/Krea/Calibre-Web 同域）与账号中心/handoff 同一口径。
    """
    urls = (
        settings.deck_public,
        settings.emby_public_raw,
        settings.abs_public_raw,
        settings.mp_public_raw,
        settings.qb_public_raw,
        settings.effective_book_public_raw,
    )
    hosts: set[str] = set()
    for raw in urls:
        origin = origin_of(raw)
        if not origin.startswith("https://"):
            continue
        parsed = urlsplit(origin)
        if parsed.hostname:
            hosts.add(parsed.hostname.lower())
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
