"""深层嵌套 JSON：解析层输入错误统一 400，不 500（评审 P2-1）。

`json.loads` 对约 2 万层嵌套抛 `RecursionError`，它既不是 `JSONDecodeError`
也不是 `ValueError`；未捕获时会变成 500 `internal_error`，未登录的
`POST /api/login` 也能触发。这里按真实 HTTP 路径逐个端点验证。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app

DEEP_JSON = ("[" * 20000) + ("]" * 20000)


def _cookie(user: dict) -> str:
    return users.make_session(user["id"], users.session_epoch(user))


def _client(user: dict | None = None) -> TestClient:
    c = TestClient(create_app(mcp_token=""))
    headers = {"Origin": "http://testserver", "Content-Type": "application/json"}
    if user is not None:
        headers["Cookie"] = f"deck_session={_cookie(user)}"
    c.headers.update(headers)
    return c


def _member(name: str) -> dict:
    return users.add_user(name, "pass123456", role="member")


def test_deep_json_login_returns_400_not_500():
    c = _client()
    with c:
        r = c.post("/api/login", content=DEEP_JSON)
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "bad_request"


def test_deep_json_bookshelf_returns_400_not_500():
    alice = _member("deep-shelf")
    c = _client(alice)
    with c:
        r = c.post("/api/bookshelf", content=DEEP_JSON)
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "bad_request"


def test_deep_json_reading_record_returns_400_and_keeps_old_record(
    calibre_metadata, book_public
):
    alice = _member("deep-record")
    c = _client(alice)
    with c:
        saved = c.put(
            "/api/reading-records/44", json={"progress": 42, "note": "原备注"}
        )
        assert saved.status_code == 200, saved.text

        r = c.put("/api/reading-records/44", content=DEEP_JSON)
        assert r.status_code == 400, r.text
        assert r.json()["error"]["code"] == "bad_request"

        again = c.get("/api/reading-records/44")
        assert again.status_code == 200
        rec = again.json()["record"]
        assert rec["progress"] == 42
        assert rec["note"] == "原备注"


def test_deep_json_publish_returns_400_not_500():
    """`publish_body()` 是独立 JSON 解析路径，同样不能 500。"""
    admin = users.add_user("deep-publisher", "pass123456")
    c = _client(admin)
    with c:
        r = c.post("/api/publish", content=DEEP_JSON)
    assert r.status_code == 400, r.text
    body = r.json()
    code = body.get("error") or (body.get("error") or {}).get("code")
    if isinstance(code, dict):
        code = code.get("code")
    assert code == "bad_request", body
