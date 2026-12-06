"""中间件相对顺序（decisions/0085/0087）：MusicGate 在 BodyLimit/CSRF 外。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def test_music_gate_runs_before_body_limit_for_anonymous():
    """未登录音乐请求先得到 401，不能因为超大 body 先变成 413。"""
    c = TestClient(create_app(mcp_token=""))
    r = c.post(
        "/api/music/albums",
        content=b"x" * (2 * 1024 * 1024),
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"


def test_csrf_rejects_cross_origin_before_page_sso_side_effects():
    """带可写 Cookie 的跨源非安全请求在 CSRF 层被拒，不再触发 SSO 代登。"""
    c = TestClient(create_app(mcp_token=""))
    user = users.add_user("csrf-order", "pass123456", role="member")
    session = users.make_session(user["id"], users.session_epoch(user))
    r = c.post(
        "/login.html",
        headers={
            "Cookie": f"deck_session={session}",
            "Origin": "https://evil.example",
        },
    )
    assert r.status_code == 403
    body = r.json()
    code = body.get("error", {}).get("code") if isinstance(body.get("error"), dict) else body.get("error")
    assert code == "csrf_rejected"
    assert not any("session=" in value for value in r.headers.get_list("set-cookie"))
