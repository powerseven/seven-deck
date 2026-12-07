"""具名响应模型与运行时字段/类型一致（递归 JSON Schema 校验）。

之前只检查「key 在 properties 里」，`vault: bool`、音乐专辑列表复用曲目
模型这类类型错误会在全绿下漏过（评审 P1-4）。这里对 200 JSON 做完整的
递归校验：`$ref` / `anyOf` / 数组元素 / `additionalProperties` / 标量类型。
"""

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


def _kind(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _matches_type(value, expected: str) -> bool:
    actual = _kind(value)
    if expected == "number":
        return actual in ("integer", "number")
    if expected == "integer":
        return actual == "integer" or (actual == "number" and float(value).is_integer())
    return actual == expected


def _validate(value, raw_schema, components, where: str) -> None:
    """递归校验；失败抛 AssertionError，信息带 JSON 路径。"""
    schema = _ref(raw_schema, components)
    if not schema:
        return

    if "anyOf" in schema:
        errors = []
        for option in schema["anyOf"]:
            try:
                _validate(value, option, components, where)
                return
            except AssertionError as exc:
                errors.append(str(exc))
        raise AssertionError(f"{where}: 不匹配 anyOf 任一分支（值={value!r}）: {errors}")

    if "oneOf" in schema:
        matched = 0
        first_error = ""
        for option in schema["oneOf"]:
            try:
                _validate(value, option, components, where)
                matched += 1
            except AssertionError as exc:
                if not first_error:
                    first_error = str(exc)
        assert matched == 1, f"{where}: oneOf 匹配 {matched} 个分支（值={value!r}）{first_error}"
        return

    if "allOf" in schema:
        for option in schema["allOf"]:
            _validate(value, option, components, where)
        return

    if "const" in schema:
        assert value == schema["const"], f"{where}: 期望常量 {schema['const']!r}，实际 {value!r}"
    if "enum" in schema:
        assert value in schema["enum"], f"{where}: {value!r} 不在 enum {schema['enum']!r}"

    expected = schema.get("type")
    if expected:
        types = expected if isinstance(expected, list) else [expected]
        assert any(_matches_type(value, t) for t in types), (
            f"{where}: 类型应为 {expected}，实际 {_kind(value)}（值={value!r}）"
        )

    if value is None:
        return

    if _kind(value) == "array":
        items = schema.get("items")
        assert items is not None, f"{where}: 数组缺少 items schema"
        for i, item in enumerate(value):
            _validate(item, items, components, f"{where}[{i}]")
        return

    if _kind(value) == "object":
        properties = schema.get("properties")
        additional = schema.get("additionalProperties")
        if isinstance(properties, dict):
            for key, item in value.items():
                if key in properties:
                    _validate(item, properties[key], components, f"{where}.{key}")
                elif isinstance(additional, dict):
                    _validate(item, additional, components, f"{where}.{key}")
                elif additional is False:
                    raise AssertionError(f"{where}.{key}: 模型禁止额外字段")
                else:
                    raise AssertionError(f"{where}.{key}: 不在模型字段里（{sorted(properties)}）")
        elif isinstance(additional, dict):
            for key, item in value.items():
                _validate(item, additional, components, f"{where}.{key}")
        else:
            assert additional is not False, f"{where}: 模型不允许任何字段"


def _get(client: TestClient, method: str, path: str, headers: dict, body=None):
    kwargs = {"json": body} if body is not None else {}
    r = client.request(method, path, headers=headers, **kwargs)
    assert r.status_code == 200, (method, path, r.status_code, r.text[:300])
    assert r.headers.get("content-type", "").startswith("application/json"), (method, path)
    return r.json()


def _check_response(client, method, path, headers, body=None) -> None:
    schema = client.app.openapi()
    components = schema["components"]["schemas"]
    payload = _get(client, method, path, headers, body)
    model_schema = _schema_for(path, method.lower(), schema, components)
    _validate(payload, model_schema, components, f"{method} {path}")


def _admin_client():
    c = TestClient(create_app(mcp_token=""))
    user = users.add_user("response-admin", "pass123456", role="admin")
    h = {
        "Origin": "http://testserver",
        "Cookie": f"deck_session={users.make_session(user['id'], users.session_epoch(user))}",
    }
    return c, user, h


def test_runtime_200_fields_and_types_are_covered_by_named_models():
    c, _user, h = _admin_client()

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
    for method, path, body in cases:
        _check_response(c, method, path, h, body)


def test_bound_vault_and_bind_payloads_match_models(monkeypatch):
    c, user, h = _admin_client()
    status = {
        "emby": {"username": "embyuser"},
        "abs": None,
        "calibre": {"username": "reader"},
    }
    monkeypatch.setattr("seven_deck.services.vault.status", lambda uid: status)

    me = _get(c, "GET", "/api/me", h)
    assert me["user"]["vault"]["emby"] == {"username": "embyuser"}
    assert me["user"]["vault"]["abs"] is None
    _check_response(c, "GET", "/api/me", h)

    bind = _get(c, "GET", "/api/bind", h)
    assert bind["bind"]["emby"] == {"username": "embyuser"}
    _check_response(c, "GET", "/api/bind", h)

    # 绑定 POST 也回同一形状；不触网，直接走已绑定状态。
    body = {"username": "embyuser", "password": "secret123"}
    from seven_deck.api import sso as sso_api

    async def fake_bind(uid, svc, username, password):
        return None

    monkeypatch.setattr(sso_api.accounts, "bind_user", fake_bind)
    r = c.post("/api/bind/emby", json=body, headers=h)
    assert r.status_code == 200, r.text
    _validate(
        r.json(),
        _schema_for("/api/bind/emby", "post", c.app.openapi(), c.app.openapi()["components"]["schemas"]),
        c.app.openapi()["components"]["schemas"],
        "POST /api/bind/emby",
    )


def test_music_list_endpoints_use_row_models(monkeypatch):
    c, _user, h = _admin_client()
    monkeypatch.setattr("seven_deck.services.music.music_emby_uid", lambda user: "emby-user")

    async def albums(limit, start, sort, user_id):
        return [
            {"ref": "a1", "title": "Album", "sub": "Artist", "year": 2020,
             "image": "", "count": None},
        ]

    async def artists(limit, user_id):
        return [{"ref": "ar1", "title": "Artist", "sub": "艺人", "image": ""}]

    async def album(album_id, user_id):
        return {"ref": "a1", "title": "Album", "sub": "Artist", "year": 2020,
                "image": "", "count": None, "tracks": []}

    monkeypatch.setattr("seven_deck.adapters.emby.music_albums", albums)
    monkeypatch.setattr("seven_deck.adapters.emby.music_artists", artists)
    monkeypatch.setattr("seven_deck.adapters.emby.music_album", album)
    monkeypatch.setattr(
        "seven_deck.music_playlists.scan",
        lambda: [{"name": "Mix", "path": "/music/Mix.m3u", "count": 3}],
    )

    for method, path in [
        ("GET", "/api/music/albums"),
        ("GET", "/api/music/artists"),
        ("GET", "/api/music/artists/ar1/albums"),
        ("GET", "/api/music/playlists"),
    ]:
        _check_response(c, method, path, h)


def test_health_services_probe_failure_is_declared(monkeypatch):
    c, _user, h = _admin_client()

    async def boom():
        raise RuntimeError("probe down")

    monkeypatch.setattr("seven_deck.services.health.probe_detail", boom)
    payload = _get(c, "GET", "/api/health/services", h)
    assert payload["ok"] is False
    assert payload["error"] == "probe down"
    _check_response(c, "GET", "/api/health/services", h)
