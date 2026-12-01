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
import urllib.error
import urllib.parse
import urllib.request

from fastapi import Request
from fastapi.responses import JSONResponse, Response

from . import users, vault

CW_BASE = "http://192.168.31.231:8083"
TIMEOUT = 8


def _cw_session_of(cookie_header: str) -> str:
    """从 Cookie 头里取 session= 的值。"""
    m = re.search(r"(?:^|;\s*)session=([^;]+)", cookie_header or "")
    return m.group(1) if m else ""


def _who_is(cookie_header: str) -> str:
    """拿浏览器那条 session 去问 CW「你是谁」。返回用户名，失败返回空串。"""
    if not cookie_header:
        return ""
    try:
        rq = urllib.request.Request(CW_BASE + "/", headers={"Cookie": cookie_header, "User-Agent": "deck-verify"})
        with urllib.request.urlopen(rq, timeout=TIMEOUT) as r:
            html = r.read().decode("utf-8", "replace")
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
    Python 默认 CookieJar 会因「域 ≠ IP」丢掉它 → CSRF 校验失败 → POST 恒 400。
    解法：自定义宽松 CookiePolicy + body 带 submit="" + next=""。
    """
    import http.cookiejar as _cj
    import ssl as _ssl

    class _AnyPolicy(_cj.DefaultCookiePolicy):
        def set_ok(self, c, r): return True
        def return_ok(self, c, r): return True
        def domain_return_ok(self, d, r): return True
        def return_ok_domain(self, c, r): return True
        def set_ok_domain(self, c, r): return True

    jar = _cj.CookieJar()
    jar.set_policy(_AnyPolicy())
    ctx = _ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = _ssl.CERT_NONE
    op = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ctx),
        urllib.request.HTTPCookieProcessor(jar),
    )
    ua = {"User-Agent": "seven-deck/1.0"}
    try:
        page = op.open(urllib.request.Request(CW_BASE + "/login", headers=ua),
                       timeout=TIMEOUT).read().decode("utf-8", "replace")
        m = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page)
        if not m:
            return ""
        body = urllib.parse.urlencode({
            "username": username, "password": password,
            "csrf_token": m.group(1), "submit": "", "next": "",
        }).encode()
        home = op.open(urllib.request.Request(
            CW_BASE + "/login", data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded", **ua}),
            timeout=TIMEOUT).read().decode("utf-8", "replace")
        if 'name="password"' in home:
            return ""                      # 还停在登录页 → 密码不对
        for c in jar:
            if c.name == "session":
                return c.value
    except urllib.error.HTTPError as e:
        for sc in (e.headers.get_all("Set-Cookie") or []):
            mm = re.search(r"session=([^;]+)", sc)
            if mm:
                return mm.group(1)
        return ""
    except Exception:  # noqa: BLE001
        return ""
    return ""
