# -*- coding: utf-8 -*-
"""MoviePilot 免登录（decisions/0016）。

不打真网：代登录用假的，验的是「注入的形状」和「落点白名单」。
"""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient

from seven_deck import handoff, users, vault
from seven_deck.adapters import moviepilot as mp_mod
from seven_deck.main import create_app


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(users, "_USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(users, "_SESSION_FILE", tmp_path / "session.key")
    monkeypatch.setattr(vault, "_VAULT_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(vault, "_KEY_FILE", tmp_path / "vault.key")
    monkeypatch.setattr(vault.settings, "mp_user", "", raising=False)
    monkeypatch.setattr(vault.settings, "mp_pass", "", raising=False)
    users.add_user("kiwi", "pass123456")
    yield


async def fake_mp_auth(st, username, password):
    if password != "pw":
        from seven_deck.adapters.base import AuthError

        raise AuthError("MoviePilot 用户名或密码不对")
    return {"token": "mp-jwt-token", "user_id": "1", "server_id": ""}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(mp_mod, "authenticate", fake_mp_auth)
    monkeypatch.setattr(vault.settings, "mp_public", "https://mp.tinyseven.cc:7777", raising=False)
    c = TestClient(create_app(mcp_token=""))
    with c:
        c.post("/api/login", json={"name": "kiwi", "password": "pass123456"})
        yield c


# ── 落点白名单（MoviePilot 是 hash 路由） ──────────────────────────────

def test_check_then_moviepilot_hash_routes():
    assert handoff.check_then("moviepilot", "") == "/#/dashboard"
    assert handoff.check_then("moviepilot", "/#/dashboard") == "/#/dashboard"
    assert handoff.check_then("moviepilot", "/#/subscribe") == "/#/subscribe"
    for bad in ("/api/v1/user", "/etc/passwd", "https://evil.example/x"):
        with pytest.raises(ValueError):
            handoff.check_then("moviepilot", bad)


# ── 绑定 → 换票 → 帮手页 ──────────────────────────────────────────────

def test_bind_moviepilot_and_handoff(client, monkeypatch):
    uid = users.find_user("kiwi")["id"]

    r = client.post("/api/bind/moviepilot", json={"username": "admin", "password": "pw"})
    assert r.status_code == 200
    assert r.json()["bind"]["moviepilot"] == {"username": "admin"}
    # vault.status() 的契约是 {svc: {"username": …} | None}（0083）
    assert client.get("/api/me").json()["user"]["vault"]["moviepilot"] == {"username": "admin"}

    bad = client.post("/api/bind/moviepilot", json={"username": "admin", "password": "wrong"})
    assert bad.status_code == 401
    # 失败那次不落库，也不覆盖上一次成功的
    stored = vault.get_credential(uid, "moviepilot")
    assert stored["token"] == "mp-jwt-token" and stored["password"] == "pw"

    async def ensured(svc, user_id):
        return {
            "username": "admin", "password": "pw", "token": "mp-jwt-token",
            "token_user_id": "1", "server_id": "",
        }

    monkeypatch.setattr(vault, "ensure_token", ensured)

    r2 = client.post("/api/handoff/moviepilot", json={"then": "/#/dashboard"})
    assert r2.status_code == 200
    url = r2.json()["url"]
    assert url.startswith("https://mp.tinyseven.cc:7777/deck-go?ticket=")

    page = client.get("/deck-go?ticket=" + url.split("ticket=")[1], headers={"Host": "mp.tinyseven.cc:7777"})
    assert page.status_code == 200
    body = page.text
    # 注入的是 localStorage["auth"]，形状照 MoviePilot 自己的前端
    assert "localStorage.setItem('auth'" in body
    assert "mp-jwt-token" in body
    assert "remember:true" in body and "originalPath:null" in body
    assert 'var then="/#/dashboard"' in body


def test_moviepilot_login_endpoint_shape():
    """端点是 /api/v1/login/access-token（连字符），表单提交。"""
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = request.content.decode()
        return httpx.Response(200, json={
            "access_token": "jwt-123", "token_type": "bearer",
            "super_user": True, "user_id": 1, "user_name": "admin",
        })

    class FakeSettings:
        mp_url = "http://127.0.0.1:3000"
        verify_tls = False
        insecure = True

    import seven_deck.adapters.moviepilot as mp

    real_client = mp.make_client
    mp.make_client = lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        info = __import__("asyncio").run(mp.authenticate(FakeSettings(), "admin", "pw"))
    finally:
        mp.make_client = real_client
    assert seen["path"] == "/api/v1/login/access-token"
    assert "username=admin" in seen["body"] and "password=pw" in seen["body"]
    assert info["token"] == "jwt-123" and info["user_id"] == "1"


def test_moviepilot_mfa_is_reported():
    """开了二次验证的账号：说清楚，不猜。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, headers={"X-MFA-Required": "true"},
                              json={"success": False, "message": "需要二次验证"})

    class FakeSettings:
        mp_url = "http://127.0.0.1:3000"
        verify_tls = False
        insecure = True

    import seven_deck.adapters.moviepilot as mp
    from seven_deck.adapters.base import AuthError

    real_client = mp.make_client
    mp.make_client = lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(AuthError) as err:
            __import__("asyncio").run(mp.authenticate(FakeSettings(), "admin", "pw"))
    finally:
        mp.make_client = real_client
    assert "二次验证" in str(err.value)
