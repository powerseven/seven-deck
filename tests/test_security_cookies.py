"""P0（decisions/0085）：会话 Cookie 拆两枚。

钉住：deck_session 只 host-only、deck_sso 父域且短命只读、受众不能互换、
v1 只读、登出删两种 domain、回滚开关与 /api/dl-auth。
"""

from __future__ import annotations

import hashlib
import hmac
import time

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app

ADMIN = ("seven", "pass123456")


def _app_client() -> TestClient:
    return TestClient(create_app(mcp_token=""))


def _make_admin() -> dict:
    return users.add_user(*ADMIN, role="admin")


def _set_cookie_values(resp) -> list[tuple[str, str, str]]:
    """(name, value, raw) for every Set-Cookie on the response."""
    out = []
    for raw in resp.headers.get_list("set-cookie"):
        name, _, rest = raw.partition("=")
        out.append((name.strip(), rest.split(";", 1)[0], raw))
    return out


def _sso_cookie(resp) -> str:
    for name, value, _raw in _set_cookie_values(resp):
        if name == users.SSO_COOKIE and value:
            return value
    raise AssertionError("没有 deck_sso")


def _login_deck(client: TestClient):
    return client.post(
        "/api/login",
        json={"name": ADMIN[0], "password": ADMIN[1]},
        headers={"Host": "deck.tinyseven.cc:7777", "X-Forwarded-Proto": "https"},
    )


def test_login_sets_host_only_session_and_short_lived_sso():
    _make_admin()
    c = _app_client()
    r = _login_deck(c)
    assert r.status_code == 200

    raw = r.headers.get_list("set-cookie")
    # 非空的 deck_session 一定没有 Domain（空值那条是清历史父域）
    sessions = [x for x in raw if x.startswith(users.COOKIE_NAME + "=") and not x.startswith(users.COOKIE_NAME + '=""')]
    assert sessions, raw
    assert all("Domain=" not in x for x in sessions), sessions
    assert all("HttpOnly" in x and "SameSite=lax" in x for x in sessions)
    assert all("Secure" in x for x in sessions)

    sso_raw = [x for x in raw if x.startswith(users.SSO_COOKIE + "=")][0]
    assert "Domain=tinyseven.cc" in sso_raw
    assert "HttpOnly" in sso_raw and "SameSite=lax" in sso_raw
    max_age = int(sso_raw.split("Max-Age=")[1].split(";")[0])
    assert 300 <= max_age <= 900


def test_book_domain_only_gets_sso_and_cannot_write():
    _make_admin()
    deck = _app_client()
    sso = _sso_cookie(_login_deck(deck))

    book = _app_client()
    who = book.get(
        "/api/whoami",
        headers={"Host": "book.tinyseven.cc:7777", "Cookie": f"{users.SSO_COOKIE}={sso}"},
    )
    assert who.status_code == 200
    assert who.json()["user"] == ADMIN[0]

    # 把 sso 的值塞进 deck_session（模拟坏浏览器/攻击者）→ 所有写接口 401
    denied = book.post(
        "/api/bookmarks",
        json={"url": "https://example.com", "title": "x"},
        headers={
            "Host": "book.tinyseven.cc:7777",
            "Origin": "https://book.tinyseven.cc:7777",
            "Cookie": f"{users.COOKIE_NAME}={sso}",
        },
    )
    assert denied.status_code == 401

    # 只带 sso 写接口同样 401（不是 403）
    denied2 = book.post(
        "/api/bookmarks",
        json={"url": "https://example.com", "title": "x"},
        headers={
            "Host": "book.tinyseven.cc:7777",
            "Origin": "https://book.tinyseven.cc:7777",
            "Cookie": f"{users.SSO_COOKIE}={sso}",
        },
    )
    assert denied2.status_code == 401


def test_login_on_application_host_is_refused():
    _make_admin()
    c = _app_client()
    r = c.post(
        "/api/login",
        json={"name": ADMIN[0], "password": ADMIN[1]},
        headers={"Host": "book.tinyseven.cc:7777"},
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "wrong_host"
    assert not any("deck_session=" in x and '=""' not in x for x in r.headers.get_list("set-cookie"))


def test_v1_legacy_session_is_whoami_only():
    u = _make_admin()
    exp = str(int(time.time()) + 3600)
    body = f"{u['id']}.{exp}"
    sig = hmac.new(users._secret(), body.encode(), hashlib.sha256).hexdigest()
    legacy = f"{body}.{sig}"

    c = _app_client()
    r = c.get("/api/whoami", headers={"Cookie": f"{users.COOKIE_NAME}={legacy}"})
    assert r.status_code == 200 and r.json()["user"] == ADMIN[0]
    assert c.get("/api/me", headers={"Cookie": f"{users.COOKIE_NAME}={legacy}"}).status_code == 401


def test_saved_cookie_only_accepts_v2_session():
    u = _make_admin()
    session = users.make_session(u["id"], users.session_epoch(u))
    sso = users.make_sso_session(u["id"], users.session_epoch(u))
    exp = str(int(time.time()) + 3600)
    body = f"{u['id']}.{exp}"
    legacy = body + "." + hmac.new(users._secret(), body.encode(), hashlib.sha256).hexdigest()

    parsed = users.parse_saved(f"garbage,{legacy},{sso},{session}")
    assert parsed == [session]


def test_dl_auth_accepts_session_and_sso_rejects_v1_and_anon():
    u = _make_admin()
    c = _app_client()
    assert c.get("/api/dl-auth").status_code == 401

    session = users.make_session(u["id"], users.session_epoch(u))
    sso = users.make_sso_session(u["id"], users.session_epoch(u))
    assert c.get("/api/dl-auth", headers={"Cookie": f"deck_session={session}"}).status_code == 204
    assert c.get("/api/dl-auth", headers={"Cookie": f"deck_sso={sso}"}).status_code == 204

    exp = str(int(time.time()) + 3600)
    body = f"{u['id']}.{exp}"
    legacy = body + "." + hmac.new(users._secret(), body.encode(), hashlib.sha256).hexdigest()
    assert c.get("/api/dl-auth", headers={"Cookie": f"deck_session={legacy}"}).status_code == 401


def test_logout_clears_both_domains_of_both_cookies():
    _make_admin()
    c = _app_client()
    _login_deck(c)
    r = c.post("/api/logout", headers={"Host": "deck.tinyseven.cc:7777"})
    raw = r.headers.get_list("set-cookie")
    assert any(x.startswith("deck_session=") and "Domain=tinyseven.cc" in x for x in raw)
    assert any(x.startswith("deck_session=") and "Domain=" not in x for x in raw)
    assert any(x.startswith("deck_sso=") and "Domain=tinyseven.cc" in x for x in raw)
    assert any(x.startswith("deck_sso=") and "Domain=" not in x for x in raw)


def test_cookie_split_rollback_restores_parent_domain_session():
    from seven_deck.config import settings

    settings.cookie_split = False
    _make_admin()
    c = _app_client()
    r = _login_deck(c)
    assert r.status_code == 200
    raw = r.headers.get_list("set-cookie")
    sessions = [x for x in raw if x.startswith("deck_session=") and not x.startswith('deck_session=""')]
    assert sessions and "Domain=tinyseven.cc" in sessions[0]
    assert not any(x.startswith("deck_sso=") for x in raw)
