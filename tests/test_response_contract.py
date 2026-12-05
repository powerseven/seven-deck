"""具名响应模型与运行时字段一致（递归检查 200 响应 key ⊆ schema properties）。"""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def _ref(schema: dict, components: dict) -> dict:
    seen = set()
    while isinstance(schema, dict) and "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        if name in seen:
            return {}
        seen.add(name)
        schema = components.get(name) or {}
    return schema


def _template(path: str, method: str, schema: dict) -> str:
    for candidate, item in schema["paths"].items():
        if method not in item:
            continue
        pattern = re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(candidate))
        if re.fullmatch(pattern, path):
            return candidate
    raise KeyError(path)


def _schema_for(path: str, method: str, schema: dict, components: dict) -> dict:
    template = _template(path, method, schema)
    media = schema["paths"][template][method]["responses"]["200"]["content"]["application/json"]
    return _ref(media["schema"], components)


def _check(value, raw_schema, components, where):
    if value is None:
        return
    schema = _ref(raw_schema, components)
    if "anyOf" in schema:
        options = [x for x in schema["anyOf"] if x.get("type") != "null"]
        if options:
            _check(value, options[0], components, where)
        return
    if schema.get("type") == "array":
        items = schema.get("items") or {}
        for i, item in enumerate(value):
            _check(item, items, components, f"{where}[{i}]")
        return
    if schema.get("type") == "object" and "properties" in schema:
        for key, item in value.items():
            assert key in schema["properties"], f"{where}.{key} 不在模型字段里"
            _check(item, schema["properties"][key], components, f"{where}.{key}")


def test_runtime_200_fields_are_covered_by_named_models():
    c = TestClient(create_app(mcp_token=""))
    user = users.add_user("response-admin", "pass123456", role="admin")
    h = {
        "Origin": "http://testserver",
        "Cookie": f"deck_session={users.make_session(user['id'], users.session_epoch(user))}",
    }
    app = c.app
    schema = app.openapi()
    components = schema["components"]["schemas"]

    made_bookmark = c.post(
        "/api/bookmarks",
        json={"name": "b", "url": "https://example.com", "desc": "d"},
        headers=h,
    )
    assert made_bookmark.status_code == 200, made_bookmark.text
    bid = made_bookmark.json()["bookmark"]["id"]

    made_token = c.post("/api/tokens", json={"label": "t"}, headers=h)
    assert made_token.status_code == 200, made_token.text
    tid = made_token.json()["id"]

    made_page = c.post(
        "/api/publish",
        json={"title": "p", "slug": "response-contract", "html": "<div>x</div>"},
        headers=h,
    )
    assert made_page.status_code == 200, made_page.text

    throwaway = users.add_user("response-throwaway", "pass123456", role="member")

    cases = [
        ("GET", "/api/health", None),
        ("GET", "/api/reading", None),
        ("GET", "/api/services", None),
        ("GET", "/api/me/settings", None),
        ("PUT", "/api/me/ext", {}),
        ("GET", "/api/me/bindings", None),
        ("GET", "/api/me/bindings/check", None),
        ("GET", "/api/version", None),
        ("GET", "/api/team-feed", None),
        ("GET", "/api/admin/users", None),
        ("GET", "/api/health/services", None),
        ("GET", "/api/health/sso", None),
        ("GET", "/api/bootstrap-status", None),
        ("GET", "/api/pages", None),
        ("GET", "/api/pages-trash", None),
        ("GET", "/api/publish-tokens", None),
        ("POST", "/api/publish-tokens", {"label": "x"}),
        ("POST", "/api/logout", None),
        ("POST", "/api/logout/all", None),
        ("GET", "/api/sessions", None),
        ("GET", "/api/me", None),
        ("GET", "/api/tokens", None),
        ("GET", "/api/service-users", None),
        ("GET", "/api/users", None),
        ("POST", f"/api/family/delete/{throwaway['id']}", None),
        ("GET", "/api/whoami", None),
        ("GET", "/api/bind", None),
        ("GET", "/api/sso-apps", None),
        ("GET", "/api/bookmarks", None),
        ("POST", "/api/bookmarks", {"name": "b2", "url": "https://example.com/2"}),
        ("PATCH", f"/api/bookmarks/{bid}", {"name": "b3"}),
        ("GET", "/api/deck", None),
        ("GET", "/api/notifications", None),
        ("POST", "/api/notifications/read", None),
        ("GET", "/api/music/context", None),
        ("GET", "/api/player/history", None),
        ("POST", "/api/player/position", {}),
        ("GET", "/api/player/resume", None),
        ("GET", "/api/player/emby/missing/lyrics", None),
        ("GET", "/api/player/emby/missing", None),
        ("POST", "/api/player/emby/missing/progress", {}),
        ("GET", "/api/music", None),
        ("GET", "/api/library", None),
        ("GET", "/api/now", None),
        ("POST", "/api/ask", {"text": "状态怎么样"}),
        ("POST", "/api/ask/confirm", {"token": "missing"}),
        ("DELETE", f"/api/bookmarks/{bid}", None),
        ("DELETE", f"/api/tokens/{tid}", None),
        ("DELETE", "/api/publish-tokens/missing", None),
        ("DELETE", "/api/pages/response-contract", None),
    ]
    checked = 0
    for method, path, body in cases:
        kwargs = {"json": body} if body is not None else {}
        r = c.request(method, path, headers=h, **kwargs)
        assert r.status_code == 200, (method, path, r.status_code, r.text[:300])
        assert r.headers.get("content-type", "").startswith("application/json"), (method, path)
        model_schema = _schema_for(path, method.lower(), schema, components)
        checked += 1
        _check(r.json(), model_schema, components, f"{method} {path}")
    assert checked >= 30
