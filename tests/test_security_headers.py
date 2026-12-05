# -*- coding: utf-8 -*-
"""全站安全头与 cookie 的 secure（decisions/0055）。

deck 是直接暴露在公网上的（`https://deck.tinyseven.cc:7777`，Lucky 终结 TLS），
但此前**一个安全头都不发**：没有 CSP、没有 X-Content-Type-Options、
没有 X-Frame-Options，会话 cookie 也没有 `Secure`。唯一发过头的两个地方是
`/pub/<slug>`（0048 的 sandbox CSP）和 `/deck-go`（0012 的 no-referrer）。

这里钉住四件事：

1. deck 自己的页面与接口都戴上头；
2. **不覆盖**路由自己设过的头（0048 / 0012 的决定不能被中间件改掉）；
3. **不给反代出去的第三方应用戴**（`/audiobookshelf/...` 是 ABS 自己的页面）；
4. `Secure` 跟着协议走——写死 True 会把 LAN 上 `http://<nas-ip>:9100` 的
   用法当场登不出去，这是本条最容易踩的坑。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import pages, users
from seven_deck.main import _CSP, _CSP_INDEX, _HSTS, create_app


@pytest.fixture()
def client():
    return TestClient(create_app())


def _login(c: TestClient, name="seven"):
    if not users.list_users():
        users.add_user(name, "x" * 12, role="admin")
    u = users.list_users()[0]
    r = c.post("/api/login", json={"name": u["name"], "password": "x" * 12})
    assert r.status_code == 200, r.text
    return u


# ── 1. 该戴的都戴上 ────────────────────────────────────────────────────

def test_index_gets_security_headers(client):
    h = client.get("/").headers
    assert h["content-security-policy"] == _CSP_INDEX
    assert h["x-content-type-options"] == "nosniff"
    assert h["x-frame-options"] == "DENY"
    assert h["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "geolocation=()" in h["permissions-policy"]


def test_api_and_go_page_get_headers_too(client):
    """不只是首页：JSON 接口与 /go 启动页同样要戴。"""
    for path in ("/api/health", "/go?url=https://sou-yun.cn/x"):
        h = client.get(path).headers
        assert h["x-content-type-options"] == "nosniff", path
        assert h["content-security-policy"] == _CSP, path


def test_index_script_src_is_self_only():
    """首页拆成 module 后不再有内联脚本，script-src 可以去掉 unsafe-inline。

    只解析 script-src 指令，别断言整个头没有 unsafe-inline——style-src 还有。
    """
    def script_src(csp: str) -> str:
        return [p.strip() for p in csp.split(";") if p.strip().startswith("script-src")][0]

    assert script_src(_CSP_INDEX) == "script-src 'self'"
    assert "unsafe-inline" in _CSP.split("style-src")[1].split(";")[0]


def test_other_pages_keep_the_loose_csp(client):
    """/music、/login、/admin 仍是内联脚本，CSP 不能一起收紧。"""
    for path in ("/music", "/login.html"):
        h = client.get(path).headers
        assert h["content-security-policy"] == _CSP, path


def test_static_modules_and_css_are_no_cache(client):
    js = client.get("/js/api.js")
    assert js.status_code == 200
    assert "javascript" in js.headers["content-type"]
    assert "no-cache" in js.headers["cache-control"]
    css = client.get("/css/index.css")
    assert css.status_code == 200
    assert "text/css" in css.headers["content-type"]
    assert "no-cache" in css.headers["cache-control"]


def test_csp_keeps_the_single_file_frontend_alive():
    """CSP 的宽松处是**按页面实际需要什么**定的，不许随手收紧。

    前端是一整页内联 JS + 内联 style 属性（硬规则 1：无构建链），
    去掉 `'unsafe-inline'` 页面当场变白；封面走 `*_PUBLIC_URL`（跨源 https），
    去掉 `img-src … https:` 所有封面消失。这条测试是给下一个想"收紧 CSP"
    的人留的说明。
    """
    assert "script-src 'self' 'unsafe-inline'" in _CSP
    assert "style-src 'self' 'unsafe-inline'" in _CSP
    assert "https:" in _CSP.split("img-src")[1].split(";")[0]   # 封面跨源
    assert "frame-ancestors 'none'" in _CSP                     # 不许被嵌
    assert "object-src 'none'" in _CSP


# ── 2. HSTS 只在真的 TLS 上发 ──────────────────────────────────────────

def test_no_hsts_over_plain_http(client):
    """TestClient 默认是 http：LAN 上就这么用，不该发 HSTS。"""
    assert "strict-transport-security" not in client.get("/").headers


def test_hsts_when_lucky_says_https(client):
    """Lucky 终结 TLS 后 ASGI 的 scheme 仍是 http，真凭据是 X-Forwarded-Proto。"""
    h = client.get("/", headers={"X-Forwarded-Proto": "https"}).headers
    assert h["strict-transport-security"] == _HSTS


def test_hsts_when_host_is_the_public_domain(client, monkeypatch):
    """公网域名 + 反代说 http，仍然要发 HSTS（decisions/0056）。

    这是部署后实测出来的形状：Lucky 终结 TLS 后**不传** `X-Forwarded-Proto`，
    deck 在应用域名下过的那层 nginx 还会按自己收到的 http 写成 `http`。
    只认这个头的话，公网上一条 HSTS 都发不出来。
    """
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "deck_public", "https://deck.tinyseven.cc:7777")
    h = client.get(
        "/",
        headers={"Host": "deck.tinyseven.cc:7777", "X-Forwarded-Proto": "http"},
    ).headers
    assert h["strict-transport-security"] == _HSTS


def test_lan_ip_host_stays_plain(client, monkeypatch):
    """LAN 上 `http://<nas-ip>:9100` 不是公网域名，不许判成 https——否则登不出去。"""
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "deck_public", "https://deck.tinyseven.cc:7777")
    h = client.get(
        "/",
        headers={"Host": "192.168.31.231:9100", "X-Forwarded-Proto": "http"},
    ).headers
    assert "strict-transport-security" not in h


def test_hsts_max_age_is_deliberately_short():
    """30 天，不是一年——公网证书 2026-11-24 到期，续期由 Lucky 的 ACME 跑，
    我没法在这次改动里证明它一定续得上。证书死了又带一年 HSTS，
    浏览器会拒绝加载且不给「继续访问」。确认续期在跑之后再提上去。
    """
    assert "max-age=2592000" in _HSTS
    assert "preload" not in _HSTS          # preload 是撤不回来的，永远别加


# ── 3. 不覆盖别人设过的头 ──────────────────────────────────────────────

def test_pub_page_keeps_its_sandbox_csp(client):
    """0048 定的 sandbox CSP 不能被中间件换成全站 CSP——换了就等于取消隔离。"""
    pages.publish("sec-check", "<div>hi</div>", title="t", public=True)
    h = client.get("/pub/sec-check/").headers
    assert h["content-security-policy"].startswith("sandbox allow-scripts")
    assert "default-src" not in h["content-security-policy"]
    assert h["x-content-type-options"] == "nosniff"    # 这个 0048 也设了，值一样


def test_deck_go_failure_keeps_no_referrer(client):
    """0012 给帮手页定的是 no-referrer（票据在 URL 里，不许漏给第三方）。"""
    h = client.get("/deck-go", params={"ticket": "not-a-ticket"}).headers
    assert h["referrer-policy"] == "no-referrer"
    assert h["cache-control"] == "no-store"


# ── 4. 反代出去的第三方应用不戴 deck 的头 ──────────────────────────────

def test_abs_proxy_path_is_skipped(client):
    """/audiobookshelf/... 是 ABS 自己的页面，deck 只转发（0012）。

    替它定 CSP 只会把它弄坏：它的资源形状不由我们说了算。
    这里上游连不上（conftest 把地址钉成死端口），502 是 deck 自己发的，
    正好能看清中间件有没有插手。
    """
    h = client.get("/audiobookshelf/api/libraries").headers
    assert "content-security-policy" not in h
    assert "x-frame-options" not in h


# ── 5. cookie 的 Secure 跟着协议走 ─────────────────────────────────────

def test_session_cookie_secure_only_over_https(client):
    """写死 secure=True 的话，LAN 上 http://<nas-ip>:9100 登录完就掉线。"""
    _login(client)
    plain = client.post("/api/login", json={"name": "seven", "password": "x" * 12})
    assert plain.status_code == 200
    assert not any("secure" in c.lower() for c in plain.headers.get_list("set-cookie")), (
        "明文请求上不该发 Secure cookie"
    )

    tls = client.post(
        "/api/login",
        json={"name": "seven", "password": "x" * 12},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert tls.status_code == 200
    set_cookies = tls.headers.get_list("set-cookie")
    assert set_cookies, "登录该发 cookie"
    assert all("secure" in c.lower() for c in set_cookies), set_cookies
    # httponly 与 samesite 是原来就有的，别在加 secure 时弄丢
    assert all("httponly" in c.lower() for c in set_cookies)
    assert all("samesite=lax" in c.lower() for c in set_cookies)


def test_session_cookie_secure_on_the_public_domain(client, monkeypatch):
    """公网域名进来的登录也要 `Secure`，哪怕反代说 http（decisions/0056）。

    公网上走的就是这条路：浏览器 → Lucky(7777, TLS) → deck。反代传的
    `X-Forwarded-Proto` 是 `http`（或根本没有），只看它的话，公网会话 cookie
    会一直是明文可用的那种。
    """
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "deck_public", "https://deck.tinyseven.cc:7777")
    _login(client)
    r = client.post(
        "/api/login",
        json={"name": "seven", "password": "x" * 12},
        headers={"Host": "deck.tinyseven.cc:7777", "X-Forwarded-Proto": "http"},
    )
    assert r.status_code == 200
    assert all("secure" in c.lower() for c in r.headers.get_list("set-cookie"))
