"""P0（decisions/0084）：ABS 代理先鉴权、剥 deck Cookie、Bearer 透传、WS 1008。"""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from seven_deck import netutil, proxy, users
from seven_deck.main import create_app


def _client() -> TestClient:
    return TestClient(create_app(mcp_token=""))


def _login(c: TestClient, name="seven", password="pass123456") -> str:
    users.add_user(name, password, role="admin")
    r = c.post("/api/login", json={"name": name, "password": password})
    assert r.status_code == 200, r.text
    return next(
        raw.split(";", 1)[0].split("=", 1)[1]
        for raw in r.headers.get_list("set-cookie")
        if raw.startswith("deck_session=") and not raw.startswith('deck_session=""')
    )


def test_strip_helpers():
    cookie = "abs_other=1; deck_session=x; deck_saved=y; deck_sso=z; deck_logged_out=1"
    assert proxy._strip_deck_cookies(cookie) == "abs_other=1"
    headers = [
        (b"set-cookie", b"deck_session=evil; Path=/"),
        (b"set-cookie", b"abs_ok=1; Path=/"),
        (b"content-type", b"text/plain"),
    ]
    out = proxy._strip_deck_set_cookie(headers)
    assert (b"set-cookie", b"abs_ok=1; Path=/") in out
    assert all(b"deck_session" not in value for key, value in out if key == b"set-cookie")


def test_unauthenticated_http_returns_401_without_upstream(monkeypatch):
    calls = []

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=b"{}")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(proxy, "_client", client)
    c = _client()
    assert c.get("/audiobookshelf/api/libraries").status_code == 401
    assert c.post("/audiobookshelf/api/progress", json={"x": 1}).status_code == 401
    assert calls == []

    # ABS Bearer 但没有 deck Cookie 也是 401（代理只认 host-only deck_session）
    r = c.get("/audiobookshelf/api/libraries", headers={"Authorization": "Bearer abs-token"})
    assert r.status_code == 401
    assert calls == []


def test_authenticated_proxy_strips_deck_cookies_and_keeps_bearer(monkeypatch):
    seen = {}

    async def stream_body():
        yield json.dumps({"ok": True}).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        seen["cookie"] = request.headers.get("cookie", "")
        seen["authorization"] = request.headers.get("authorization", "")
        return httpx.Response(
            200,
            content=stream_body(),
            headers=[(b"content-type", b"application/json"),
                     (b"set-cookie", b"deck_session=evil; Path=/"),
                     (b"set-cookie", b"abs_ok=1; Path=/")],
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(proxy, "_client", client)
    c = _client()
    session = _login(c)

    r = c.get(
        "/audiobookshelf/api/libraries",
        headers={
            "Cookie": f"deck_session={session}; deck_saved=abc; deck_sso=def; abs_other=1",
            "Authorization": "Bearer abs-token",
        },
    )
    assert r.status_code == 200
    assert "deck_session" not in seen["cookie"]
    assert "deck_saved" not in seen["cookie"]
    assert "deck_sso" not in seen["cookie"]
    assert "abs_other=1" in seen["cookie"]
    assert seen["authorization"] == "Bearer abs-token"

    set_cookies = r.headers.get_list("set-cookie")
    assert all("deck_session" not in x for x in set_cookies), set_cookies
    assert any("abs_ok=1" in x for x in set_cookies)


def test_websocket_denied_without_login_and_upstream_untouched(monkeypatch):
    called = []

    async def boom(*a, **k):
        called.append(True)
        raise AssertionError("未登录不应该连上游")

    monkeypatch.setattr("websockets.connect", boom)
    c = _client()
    with c.websocket_connect("/audiobookshelf/socket.io/?EIO=4&transport=websocket") as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1008
    assert called == []


def test_websocket_cross_origin_denied(monkeypatch):
    called = []

    async def boom(*a, **k):
        called.append(True)
        raise AssertionError("跨源不应该连上游")

    monkeypatch.setattr("websockets.connect", boom)
    c = _client()
    session = _login(c)
    with c.websocket_connect(
        "/audiobookshelf/socket.io/?EIO=4&transport=websocket",
        headers={"cookie": f"deck_session={session}", "origin": "https://evil.example"},
    ) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1008
    assert called == []


def test_websocket_same_origin_and_session_passes_gate():
    """鉴权 + 同源判定都通过（真正建连由 HTTP 转发测试覆盖，WS 不在此处连真网）。"""
    u = users.add_user("seven", "pass123456", role="admin")
    session = users.make_session(u["id"], users.session_epoch(u))
    ws = SimpleNamespace(
        cookies={"deck_session": session},
        scope={
            "type": "websocket",
            "scheme": "ws",
            "path": "/audiobookshelf/socket.io/",
            "headers": [(b"host", b"testserver"), (b"origin", b"http://testserver")],
        },
    )
    assert proxy._proxy_user_ws(ws) is not None
    assert netutil.origin_ok(ws.scope) is True
