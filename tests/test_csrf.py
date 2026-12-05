"""P0（decisions/0085）：Cookie 认证 + 非安全方法的同源校验。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app

BODY = {"url": "https://example.com/x", "name": "x"}


def _login() -> tuple[TestClient, str]:
    if users.find_user("seven") is None:
        users.add_user("seven", "pass123456", role="admin")
    c = TestClient(create_app(mcp_token=""))
    # 本文件要测「缺 Origin」矩阵；去掉 conftest 的默认头，按用例显式给。
    c.headers.pop("origin", None)
    r = c.post("/api/login", json={"name": "seven", "password": "pass123456"})
    assert r.status_code == 200
    session = next(
        raw.split(";", 1)[0].split("=", 1)[1]
        for raw in r.headers.get_list("set-cookie")
        if raw.startswith("deck_session=") and not raw.startswith('deck_session=""')
    )
    return c, session


def _post(c: TestClient, session: str, headers: dict) -> int:
    h = {"Cookie": f"deck_session={session}"}
    h.update(headers)
    return c.post("/api/bookmarks", json=BODY, headers=h).status_code


def test_origin_matrix():
    c, session = _login()
    assert _post(c, session, {"Origin": "https://evil.example"}) == 403
    assert _post(c, session, {"Origin": "http://testserver"}) == 200
    assert _post(c, session, {"Sec-Fetch-Site": "cross-site"}) == 403
    assert _post(c, session, {"Sec-Fetch-Site": "same-origin"}) == 200
    assert _post(c, session, {}) == 403   # fail-closed


def test_port_must_match():
    c, session = _login()
    assert _post(c, session, {"Origin": "http://testserver:7777"}) == 403


def test_bearer_skips_csrf_and_safe_methods_are_untouched():
    if users.find_user("seven") is None:
        users.add_user("seven", "pass123456", role="admin")
    token = users.issue_token(users.find_user("seven")["id"])["token"]
    c = TestClient(create_app(mcp_token=""))
    r = c.post("/api/bookmarks", json=BODY, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200

    # GET 不受 CSRF 影响（即使带可写 Cookie + 跨源 Origin）
    c2, session = _login()
    assert c2.get("/api/bookmarks", headers={"Origin": "https://evil.example",
                                            "Cookie": f"deck_session={session}"}).status_code == 200


def test_login_is_not_blocked_by_csrf():
    c = TestClient(create_app(mcp_token=""))
    r = c.post("/api/login", json={"name": "seven", "password": "pass123456"})
    assert r.status_code == 200  # 首账号 bootstrap，无 Origin 也不 403


def test_sso_and_v1_do_not_trigger_csrf():
    u = users.add_user("seven", "pass123456", role="admin")
    sso = users.make_sso_session(u["id"], users.session_epoch(u))
    c = TestClient(create_app(mcp_token=""))
    r = c.post("/api/bookmarks", json=BODY, headers={"Cookie": f"deck_sso={sso}"})
    assert r.status_code == 401  # 原路由未登录，不是 403

    import hashlib
    import hmac
    import time

    exp = str(int(time.time()) + 3600)
    body = f"{u['id']}.{exp}"
    legacy = body + "." + hmac.new(users._secret(), body.encode(), hashlib.sha256).hexdigest()
    r2 = c.post("/api/bookmarks", json=BODY, headers={"Cookie": f"deck_session={legacy}"})
    assert r2.status_code == 401


def test_switch_saved_cookie_is_also_origin_checked():
    a = users.add_user("seven", "pass123456", role="admin")
    users.add_user("kiwi", "pass5678")
    c = TestClient(create_app(mcp_token=""))
    c.post("/api/login", json={"name": "seven", "password": "pass123456"})
    c.post("/api/login", json={"name": "kiwi", "password": "pass5678"})
    saved = c.cookies.get(users.SAVED_COOKIE)
    assert saved
    # 只带 deck_saved + 跨源 Origin：切人必须被 403 拦下
    r = c.post("/api/switch", json={"id": a["id"]},
               headers={"Cookie": f"deck_saved={saved}", "Origin": "https://evil.example"})
    assert r.status_code == 403


def test_cw_session_cookie_put_is_origin_checked(monkeypatch):
    """B-2：Calibre-Web `session` 也是 Cookie 凭据，PUT 不能绕过同源校验。"""
    import seven_deck.adapters.calibre as cal
    from seven_deck import annotations, users

    async def _ok(_settings, _token):
        return True

    async def _name(_settings, _token):
        return "kiwi"

    monkeypatch.setattr(cal, "check_session", _ok)
    monkeypatch.setattr(cal, "session_username", _name)
    kiwi = users.add_user("kiwi", "pass123456")
    c = TestClient(create_app(mcp_token=""))
    c.headers.pop("origin", None)
    item = {"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "text": "evil"}
    cookie = {"Cookie": "session=FAKE-CW"}

    evil = c.put("/api/annotations/222", json={"items": [item]},
                 headers={**cookie, "Origin": "https://evil.example"})
    assert evil.status_code == 403
    assert annotations.list_for(kiwi["id"], "222") == []  # 没有落盘

    missing = c.put("/api/annotations/222", json={"items": [item]}, headers=cookie)
    assert missing.status_code == 403

    same = c.put("/api/annotations/222", json={"items": [item]},
                 headers={**cookie, "Origin": "http://testserver"})
    assert same.status_code == 200
    assert annotations.list_for(kiwi["id"], "222")[0]["text"] == "evil"

    # 无 CW 会话仍是原路由 401，不被 CSRF 改成 403
    anon = c.put("/api/annotations/222", json={"items": []},
                 headers={"Origin": "https://evil.example"})
    assert anon.status_code == 401
