"""deck 侧的「书库会话保证」端点（2026-11-05）

正解：不再在 nginx 剥 session，改由 deck 保证「浏览器里那条 CW 会话属于当前用户」。
流程：
  1) 读浏览器的 session（nginx 用 auth_request 把原始 Cookie 传进来）
  2) 问 CW 这条会话是谁（/opds 会带 basic auth，改用 / 解析用户名不可靠 → 用 /user/info? 不存在；
     CW 有 /opds 需要 basic；最可靠是 GET / 看页面里的用户名）
  3) 一致 → 什么都不做（返回 204）
     不一致/没有 → 用 vault 里本人的账号密码登录 CW，拿新 session，
     通过 Set-Cookie 覆盖父域那条（deck 与 book 同属 .tinyseven.cc，可以覆盖）
  4) 本人没绑 calibre → 返回 403 + 明确文案
"""
import re
import urllib.parse

import httpx

from . import netutil
from .config import settings

#: 兼容旧测试/部署的显式覆盖；生产为空时走 Settings（不再写死内网 IP）。
CW_BASE = ""


def cw_base() -> str:
    """CW 取数地址：显式覆盖优先，否则 Settings 的 CW_URL → CALIBRE_URL。"""
    return (CW_BASE or settings.effective_calibre_url or "").rstrip("/")
TIMEOUT = 8


def _http_client() -> httpx.Client:
    """CW 客户端统一走 `settings.verify_tls`（评审 M-1）。

    以前这里硬编码关闭证书校验；现在是否放宽只由 `DECK_INSECURE` 决定，
    默认校验证书，自签场景显式开启。
    """
    return httpx.Client(
        verify=settings.verify_tls,
        timeout=TIMEOUT,
        follow_redirects=False,
        trust_env=False,
    )


def _cw_session_of(cookie_header: str) -> str:
    """从 Cookie 头里取 session= 的值。"""
    m = re.search(r"(?:^|;\s*)session=([^;]+)", cookie_header or "")
    return m.group(1) if m else ""


def _who_is(cookie_header: str) -> str:
    """拿浏览器那条 session 去问 CW「你是谁」。返回用户名，失败返回空串。"""
    # 评审 H-3：CW 只该看到它自己的会话，deck_* 不能跟着转发。
    cookie_header = netutil.strip_deck_cookies(cookie_header)
    if not cookie_header:
        return ""
    try:
        with _http_client() as client:
            r = client.get(
                cw_base() + "/",
                headers={"Cookie": cookie_header, "User-Agent": "deck-verify"},
            )
            html = r.text
    except Exception:  # noqa: BLE001
        return ""
    # CW 的用户区一般是 <a ... id="navbar-user">用户名</a> 或 <span>用户名</span>
    for pat in (
        r'<a[^>]*href="[^"]*logout[^"]*"[^>]*>([^<]{1,40})</a>',
        r'id="navbar-user"[^>]*>([^<]{1,40})<',
        r'<span[^>]*class="[^"]*user[^"]*"[^>]*>([^<]{1,40})</span>',
    ):
        m = re.search(pat, html, re.I)
        if m:
            return m.group(1).strip()
    return ""


# 2026-11-05：CW 的 SESSION_COOKIE_DOMAIN=.tinyseven.cc，
# 用 IP 直连时它种的 cookie 会被丢弃 → CSRF 的 session 没了 → POST /login 恒 400。
# 必须带 Host 头伪装成域名，登录才通（实测 302）。这里复用同一个 Cookie 头。
CW_HOST = "book.tinyseven.cc"


def _cw_login(username: str, password: str) -> str:
    """服务端登录 CW，拿到新 session 值。

    2026-11-05：照抄 reader（seven-reader/app/server.py:cw_auth）验证过的做法——
    CW 的会话 cookie 带 Domain=tinyseven.cc，而服务端拿内网 IP 访问，
    直接复用浏览器 CookieJar 会因「域 ≠ IP」丢掉它 → CSRF 校验失败 → POST 恒 400。
    解法：手动把登录页的 Set-Cookie 带回 POST，body 带 submit="" + next=""。

    评审 M-1：TLS 校验统一由 `settings.verify_tls` 决定，不再硬编码关闭。
    """
    ua = {"User-Agent": "seven-deck/1.0"}
    try:
        with _http_client() as client:
            page_resp = client.get(cw_base() + "/login", headers=ua)
            page = page_resp.text
            m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page)
            if not m:
                return ""
            cookies = "; ".join(
                c.split(";", 1)[0]
                for c in (page_resp.headers.get_list("set-cookie") or [])
                if c.split(";", 1)[0].strip()
            )
            body = urllib.parse.urlencode({
                "username": username, "password": password,
                "csrf_token": m.group(1), "submit": "", "next": "",
            })
            headers = {"Content-Type": "application/x-www-form-urlencoded", **ua}
            if cookies:
                headers["Cookie"] = cookies
            home = client.post(cw_base() + "/login", content=body.encode(), headers=headers)
            if 'name="password"' in home.text:
                return ""                      # 还停在登录页 → 密码不对
            for raw in home.headers.get_list("set-cookie") or []:
                name, _, rest = raw.partition("=")
                if name.strip() == "session":
                    return rest.split(";", 1)[0]
            return ""
    except Exception:  # noqa: BLE001 - 连不上 / 证书不过都当失败
        return ""
