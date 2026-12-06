"""OpenAPI：登录门、真实模型、错误信封、422 与正确 content-type。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app

REQUIRED_MODELS = {
    "HealthServicesResponse", "NowResponse", "LibraryResponse", "ReadingResponse",
    "TeamFeedResponse", "SessionsResponse", "TokenListResponse", "WhoamiResponse",
    "BindResponse", "BookmarkResponse", "PlayerResolveResponse",
    "PlayerLyricsResponse", "PlayerHistoryResponse", "PlayerSpotSaveResponse",
    "MusicAlbumListResponse", "MusicArtistListResponse",
    "MusicPlaylistListResponse", "MusicSearchResponse", "MusicFavoritesResponse",
    "PublishTokenListResponse", "AskResponse", "AgentChatResponse",
    "VisibilityModel", "MyLinkModel", "VaultStatusModel",
    "MusicAlbumModel", "MusicArtistModel", "MusicPlaylistModel",
}


def _cookie() -> str:
    user = users.add_user("openapi-admin", "pass123456", role="admin")
    return users.make_session(user["id"], users.session_epoch(user))


def _schema():
    c = TestClient(create_app(mcp_token=""))
    assert c.get("/openapi.json").status_code == 401
    c.cookies.clear()
    r = c.get("/openapi.json", headers={"Cookie": f"deck_session={_cookie()}"})
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-store"
    return r.json()


def _operations(schema):
    for path, item in schema["paths"].items():
        for method, op in item.items():
            if method in {"get", "post", "put", "patch", "delete"}:
                yield method.upper(), path, op


def test_openapi_models_and_gate():
    c = TestClient(create_app(mcp_token=""))
    anon = c.get("/openapi.json")
    assert anon.status_code == 401
    assert set(anon.json()) == {"ok", "error", "request_id"}
    assert c.get("/docs").status_code == 404
    assert c.get("/redoc").status_code == 404

    schema = _schema()
    components = schema["components"]["schemas"]
    for name in (
        "LoginRequest", "BookmarkCreate", "BookmarkUpdate", "PagePublish",
        "AskRequest", "BindingCreate", "PlayerPositionUpdate",
        "MusicFavoriteUpdate", "ErrorEnvelope", "AnnotationsReplace",
    ):
        assert name in components, name
    assert REQUIRED_MODELS <= set(components), REQUIRED_MODELS - set(components)
    assert "audiobookshelf" not in " ".join(schema["paths"])


def test_all_api_operations_have_real_named_200_and_error_envelope():
    schema = _schema()
    components = schema["components"]["schemas"]
    operation_ids = []
    for method, path, op in _operations(schema):
        operation_ids.append(op.get("operationId"))
        responses = op["responses"]
        if "200" not in responses:
            assert {"204", "302", "307"} & set(responses), (method, path, responses)
            continue
        ok = responses["200"]
        assert ok.get("content"), (method, path)
        for media_type, media in ok["content"].items():
            schema_ref = media.get("schema") or {}
            if media_type == "application/json":
                ref = schema_ref.get("$ref", "")
                assert ref, (method, path, schema_ref)
                model = ref.rsplit("/", 1)[-1]
                assert model in components, (method, path, model)
                assert model != "JsonObject", (method, path)
                props = components[model].get("properties") or {}
                assert props, (method, path, model)
            else:
                assert schema_ref.get("type") == "string", (method, path, media_type)
        if path.startswith("/api"):
            assert op["responses"]["422"]["content"]["application/json"]["schema"]["$ref"].endswith(
                "ErrorEnvelope"
            ), (method, path)
    assert len(operation_ids) == len(set(operation_ids))


def test_non_json_routes_declare_real_content_types():
    schema = _schema()
    expected = {
        ("GET", "/admin/users"): "text/html; charset=utf-8",
        ("GET", "/music"): "text/html; charset=utf-8",
        ("GET", "/music.html"): "text/html; charset=utf-8",
        ("GET", "/deck-go"): "text/html; charset=utf-8",
        ("GET", "/sw.js"): "application/javascript",
        ("GET", "/manifest.webmanifest"): "application/manifest+json",
        ("POST", "/api/agents/chat"): "text/event-stream",
        ("GET", "/api/player/{source}/{ref}/{index}"): "audio/mpeg",
    }
    for (method, path), content_type in expected.items():
        op = schema["paths"][path][method.lower()]
        content = op["responses"]["200"]["content"]
        assert content_type in content, (method, path, content)
        assert "application/json" not in content, (method, path, content)


def test_annotations_put_request_body_is_annotations_replace():
    schema = _schema()
    body = schema["paths"]["/api/annotations/{book_id}"]["put"]["requestBody"]
    ref = body["content"]["application/json"]["schema"]["$ref"]
    assert ref.endswith("AnnotationsReplace")
    items = schema["components"]["schemas"]["AnnotationsReplace"]["properties"]["items"]
    assert items["type"] == "array"
    assert items["items"]["$ref"].endswith("AnnotationItem")


def test_page_publish_declares_json_and_multipart():
    schema = _schema()
    for path in ("/api/pages", "/api/publish"):
        content = schema["paths"][path]["post"]["requestBody"]["content"]
        assert "application/json" in content
        assert "multipart/form-data" in content
        assert "file" in content["multipart/form-data"]["schema"]["properties"]
