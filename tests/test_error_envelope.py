"""统一错误信封：三键、固定 code、request_id 与例外。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def _admin_cookie() -> str:
    user = users.add_user("envelope-admin", "pass123456", role="admin")
    return users.make_session(user["id"], users.session_epoch(user))


def test_anonymous_api_error_is_envelope_with_request_id():
    c = TestClient(create_app(mcp_token=""))
    r = c.get("/api/deck", headers={"X-Request-Id": "trace-envelope"})
    assert r.status_code == 401
    body = r.json()
    assert body == {
        "ok": False,
        "error": {"code": "unauthorized", "message": "先登录（/login）"},
        "request_id": "trace-envelope",
    }
    assert r.headers["x-request-id"] == "trace-envelope"


def test_wrong_type_is_422_and_malformed_json_is_400():
    c = TestClient(create_app(mcp_token=""))
    h = {"Cookie": f"deck_session={_admin_cookie()}", "Origin": "http://testserver"}
    bad = c.post("/api/bookmarks", json={"name": {}, "url": "https://x.test"}, headers=h)
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "validation_error"

    malformed = c.post(
        "/api/bookmarks",
        content=b"{not json",
        headers={**h, "Content-Type": "application/json"},
    )
    assert malformed.status_code == 400
    assert malformed.json()["error"]["code"] == "bad_request"

    root_array = c.post("/api/bookmarks", json=[], headers=h)
    assert root_array.status_code == 400
    assert root_array.json()["error"]["code"] == "bad_request"


def test_health_sso_and_non_api_page_keep_legacy_shape():
    c = TestClient(create_app(mcp_token=""))
    sso = c.get("/api/health/sso")
    assert sso.status_code == 401
    assert "steps" in sso.json() and "error" not in sso.json()

    go = c.get("/go", params={"url": "ftp://example.com"})
    assert go.status_code == 400
    assert go.json() == {"error": "bad_url"}


def test_mcp_http_401_is_wrapped_and_preserves_www_authenticate():
    c = TestClient(create_app(mcp_token="s3cret"))
    r = c.post("/mcp", json={}, headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "unauthorized"
    assert r.headers.get("www-authenticate")
