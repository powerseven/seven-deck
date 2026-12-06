"""批注 PUT 顺序：Calibre 会话 → CSRF → deck 用户身份（decisions/0087 §5.9）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import annotations, users
from seven_deck.main import create_app


def test_put_checks_calibre_before_csrf_and_identity(monkeypatch):
    import seven_deck.adapters.calibre as cal

    async def ok(_settings, _token):
        return True

    async def name(_settings, _token):
        return "someone"

    monkeypatch.setattr(cal, "check_session", ok)
    monkeypatch.setattr(cal, "session_username", name)
    user = users.add_user("annotator", "pass123456", role="member")
    deck = users.make_session(user["id"], users.session_epoch(user))
    c = TestClient(create_app(mcp_token=""))
    c.headers.pop("origin", None)
    item = {"id": "a1", "cfi": "cfi", "text": "x"}

    # 没有 Calibre 会话：即使跨源 + 有 deck 会话，也先 401。
    r = c.put(
        "/api/annotations/1",
        json={"items": [item]},
        headers={"Cookie": f"deck_session={deck}", "Origin": "https://evil.example"},
    )
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "need_calibre_login"
    assert annotations.list_for(user["id"], "1") == []

    # 有 Calibre 会话但跨源：403，不读 body、不落盘。
    r = c.put(
        "/api/annotations/1",
        json={"items": [item]},
        headers={"Cookie": f"deck_session={deck}; session=CW", "Origin": "https://evil.example"},
    )
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "csrf_rejected"
    assert annotations.list_for(user["id"], "1") == []

    # 同源 + 两个身份都通过：落盘。
    r = c.put(
        "/api/annotations/1",
        json={"items": [item]},
        headers={"Cookie": f"deck_session={deck}; session=CW", "Origin": "http://testserver"},
    )
    assert r.status_code == 200
    assert annotations.list_for(user["id"], "1")[0]["text"] == "x"


def test_put_requires_deck_identity_after_calibre_and_csrf(monkeypatch):
    import seven_deck.adapters.calibre as cal

    async def ok(_settings, _token):
        return True

    async def name(_settings, _token):
        return "ghost"

    monkeypatch.setattr(cal, "check_session", ok)
    monkeypatch.setattr(cal, "session_username", name)
    c = TestClient(create_app(mcp_token=""))
    r = c.put(
        "/api/annotations/1",
        json={"items": [{"id": "a1", "cfi": "cfi"}]},
        headers={"Cookie": "session=CW", "Origin": "http://testserver"},
    )
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "need_user_identity"
    assert annotations.list_for("ghost", "1") == []


def test_annotation_accepts_personal_bearer_after_calibre_session(monkeypatch):
    """评审 P2-1：个人 Bearer 是 deck 身份回退，不能只认 Cookie。"""
    import seven_deck.adapters.calibre as cal

    async def ok(_settings, _token):
        return True

    async def name(_settings, _token):
        return "someone"

    monkeypatch.setattr(cal, "check_session", ok)
    monkeypatch.setattr(cal, "session_username", name)
    user = users.add_user("bearer-annotator", "pass123456", role="member")
    token = users.issue_token(user["id"], "annotation-test")["token"]
    c = TestClient(create_app(mcp_token=""))
    headers = {
        "Cookie": "session=CW",
        "Authorization": f"Bearer {token}",
        "Origin": "http://testserver",
    }
    item = {"id": "b1", "cfi": "cfi", "text": "bearer 写入"}
    r = c.put("/api/annotations/77", json={"items": [item]}, headers=headers)
    assert r.status_code == 200, r.text
    got = c.get("/api/annotations/77", headers=headers)
    assert got.status_code == 200, got.text
    assert got.json()["items"][0]["text"] == "bearer 写入"
    assert annotations.list_for(user["id"], "77")[0]["text"] == "bearer 写入"
