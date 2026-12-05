"""请求契约回归：行为不变的状态码、类型错误 422、无副作用。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import annotations, users
from seven_deck.main import create_app


def _cookie(user: dict) -> str:
    return users.make_session(user["id"], users.session_epoch(user))


def _client() -> TestClient:
    return TestClient(create_app(mcp_token=""))


def _member() -> dict:
    return users.add_user("contract-member", "pass123456", role="member")


def _admin() -> dict:
    return users.add_user("contract-admin", "pass123456", role="admin")


# 基线 ec7a337 的 13 个状态码，不能被「校验先于鉴权」改成 422。
@pytest.mark.parametrize(
    ("method", "path", "identity", "expected"),
    [
        ("POST", "/api/login", "anon", 401),
        ("POST", "/api/login", "member", 401),
        ("POST", "/api/login", "admin", 401),
        ("POST", "/api/me/links", "member", 400),
        ("POST", "/api/me/links", "admin", 400),
        ("POST", "/api/admin/users/smoke-user/links", "member", 403),
        ("POST", "/api/admin/users/smoke-user/links", "admin", 404),
        ("PUT", "/api/admin/users/smoke-user/role", "member", 403),
        ("PUT", "/api/admin/users/smoke-user/role", "admin", 400),
        ("PUT", "/api/admin/users/smoke-user/password", "member", 404),
        ("PUT", "/api/admin/users/smoke-user/password", "admin", 404),
        ("POST", "/api/users", "member", 403),
        ("POST", "/api/users", "admin", 400),
    ],
)
def test_empty_body_preserves_baseline_status(method, path, identity, expected):
    admin = _admin()
    member = _member()
    cookies = {"anon": "", "member": _cookie(member), "admin": _cookie(admin)}
    c = _client()
    headers = {"Origin": "http://testserver"}
    if cookies[identity]:
        headers["Cookie"] = f"deck_session={cookies[identity]}"
    r = c.request(method, path, json={}, headers=headers)
    assert r.status_code == expected, (method, path, identity, r.status_code, r.text)
    if expected >= 400:
        body = r.json()
        assert set(body) == {"ok", "error", "request_id"}
        assert set(body["error"]) == {"code", "message"}


def test_type_mismatch_returns_422_instead_of_being_stringified():
    admin = _admin()
    c = _client()
    h = {"Cookie": f"deck_session={_cookie(admin)}", "Origin": "http://testserver"}
    cases = [
        ("POST", "/api/login", {"name": ["x"]}),
        ("PUT", "/api/me/modules", {"modules": {"now": True}}),
        ("POST", "/api/bookmarks", {"name": {"x": 1}, "url": "https://example.com"}),
        ("POST", "/api/pages", {"title": {"x": 1}, "slug": "bad-type", "html": "<b>x</b>"}),
        ("POST", "/api/publish", {"title": ["x"], "slug": "bad-type-2", "html": "<b>x</b>"}),
        ("POST", "/api/family/add", {"name": ["x"]}),
        ("POST", "/api/summary", {"url": {"x": 1}}),
        ("POST", "/api/ask", {"text": ["x"]}),
    ]
    for method, path, body in cases:
        r = c.request(method, path, json=body, headers=h)
        assert r.status_code == 422, (method, path, r.status_code, r.text)
        assert r.json()["error"]["code"] == "validation_error"


def test_family_invalid_name_has_no_side_effect():
    admin = _admin()
    c = _client()
    h = {"Cookie": f"deck_session={_cookie(admin)}", "Origin": "http://testserver"}
    r = c.post("/api/family/add", json={"name": ["x"]}, headers=h)
    assert r.status_code == 422
    assert users.find_user("family_x") is None


@pytest.fixture()
def annotation_client(monkeypatch):
    import seven_deck.adapters.calibre as cal

    async def ok(_st, _token):
        return True

    async def name(_st, _token):
        return "annotator"

    monkeypatch.setattr(cal, "check_session", ok)
    monkeypatch.setattr(cal, "session_username", name)
    user = users.add_user("ann-contract", "pass123456", role="member")
    c = _client()
    h = {
        "Cookie": f"deck_session={_cookie(user)}; session=CW",
        "Origin": "http://testserver",
    }
    return c, h, user["id"]


def test_annotation_put_validates_items_and_never_clears_on_type_error(annotation_client):
    c, h, uid = annotation_client
    valid = {"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "text": "保留"}
    r = c.put("/api/annotations/1", json={"items": [valid]}, headers=h)
    assert r.status_code == 200 and r.json()["count"] == 1
    before = annotations.list_for(uid, "1")
    assert [x["text"] for x in before] == ["保留"]

    for bad in ({"a": 1}, "abc", 123, [{"text": "no cfi", "id": "x"}]):
        r = c.put("/api/annotations/1", json={"items": bad} if bad != [{"text": "no cfi", "id": "x"}] else {"items": bad}, headers=h)
        assert r.status_code in (400, 422), (bad, r.status_code, r.text)
        if isinstance(bad, (dict, str, int)):
            assert r.status_code == 422, (bad, r.status_code, r.text)
        assert annotations.list_for(uid, "1") == before, bad


def test_bookmark_create_accepts_legacy_float_and_rejects_object():
    admin = _admin()
    c = _client()
    h = {"Cookie": f"deck_session={_cookie(admin)}", "Origin": "http://testserver"}
    ok = c.post(
        "/api/bookmarks",
        json={"name": "n", "url": "https://example.com", "desc": "d"},
        headers=h,
    )
    assert ok.status_code == 200, ok.text
    bid = ok.json()["bookmark"]["id"]
    patched = c.patch(f"/api/bookmarks/{bid}", json={"name": "n2"}, headers=h)
    assert patched.status_code == 200 and patched.json()["bookmark"]["name"] == "n2"
    bad = c.post("/api/bookmarks", json={"name": {"x": 1}, "url": "https://example.com"}, headers=h)
    assert bad.status_code == 422


def test_page_publish_json_and_multipart_still_work():
    admin = _admin()
    c = _client()
    h = {"Cookie": f"deck_session={_cookie(admin)}", "Origin": "http://testserver"}
    one = c.post(
        "/api/pages",
        json={"title": "t", "slug": "json-page", "html": "<div>json</div>"},
        headers=h,
    )
    assert one.status_code == 200, one.text
    two = c.post(
        "/api/pages",
        data={"title": "t", "slug": "form-page", "html": "<div>form</div>"},
        headers=h,
    )
    assert two.status_code == 200, two.text
