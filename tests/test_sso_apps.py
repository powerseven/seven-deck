# -*- coding: utf-8 -*-
"""Dockge / Lucky / Octop / WeKnora / Hermes 的代登录（decisions/0019）。

不打真网：MockTransport 回放。验的是
「请求形状对不对」（dockge 的 socket.io 分包、lucky 的大写字段）与
「令牌怎么来」。
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient
from types import SimpleNamespace

from seven_deck.main import create_app


@pytest.fixture()
def client():
    return TestClient(create_app())


def _login_cookie():
    """/api/sso-apps 带登录门（decisions/0055），要读的测试先拿一枚会话 cookie。"""
    from seven_deck import users

    if not users.list_users():
        users.add_user("seven", "x" * 12, role="admin")
    u = users.list_users()[0]
    return {"deck_session": users.make_session(str(u["id"]), users.session_epoch(u))}


# ── Dockge：socket.io 轮询协议 ─────────────────────────────────────────

class _SioServer:
    """极简 engine.io v4 轮询服务器（回放 dockge 的真实形状）。"""

    def __init__(self):
        self.sid = "sio-abcd"
        self.connected = False
        self.pending: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        text = ""

        # 握手：GET 无 sid → "0{...}"
        if request.method == "GET" and "sid" not in params:
            return httpx.Response(200, text='0{"sid":"%s"}' % self.sid)

        sid = params.get("sid")

        # namespace 连接："40" → 排队回 "40{sid}"
        if request.method == "POST":
            text = request.read().decode()
            if text == "40":
                self.pending.append('40{"sid":"x"}')
                return httpx.Response(200, text="")
            if text.startswith("42"):
                payload = json.loads(text[3:])
                event, data = payload[0], payload[1]
                if event == "login":
                    # 与服务端一致：第一个参数是对象
                    ok = isinstance(data, dict) and data.get("username") == "u" and data.get("password") == "p" and data.get("token") == ""
                    self.pending.append("431" + json.dumps(
                        [{"ok": True, "token": "dockge-jwt"} if ok else {"ok": False, "msg": "auth unsuccessful"}]
                    ))
                    return httpx.Response(200, text="")
                if event == "loginByToken":
                    self.pending.append("431" + json.dumps(
                        [{"ok": data == "dockge-jwt"}]
                    ))
                    return httpx.Response(200, text="")
            return httpx.Response(400, text="61close")
        # GET 带 sid：取出所有排队包
        if request.method == "GET":
            if not self.connected:
                self.connected = True
                return httpx.Response(200, text='40{"sid":"x"}')
            out = "\x1e".join(self.pending) if self.pending else ""
            self.pending.clear()
            return httpx.Response(200, text=out)
        return httpx.Response(400, text="61close")


def test_dockge_login_records(monkeypatch):
    """完整回放 dockge socket.io 登录：请求形状 + token 落点。"""
    from seven_deck.adapters import dockge as mod
    from seven_deck.adapters.base import AuthError

    srv = _SioServer()
    monkeypatch.setattr(mod, "make_client", lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(srv.handler)))

    cred = asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "u", "p"))
    assert cred["token"] == "dockge-jwt"
    assert cred["user_id"] == "u"

    with pytest.raises(AuthError):
        asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "u", "WRONG"))


def test_dockge_check_token_uses_loginbytoken(monkeypatch):
    from seven_deck.adapters import dockge as mod

    srv = _SioServer()
    monkeypatch.setattr(mod, "make_client", lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(srv.handler)))
    assert asyncio.run(mod.check_token(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "dockge-jwt")) is True
    assert asyncio.run(mod.check_token(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "expired-jwt")) is False


def test_dockge_js_emits_object_shape():
    """帮手页的注入 JS 也要按对象形状发（与 0017 旧版的位置参数区分开）。"""
    from seven_deck import sso

    js = sso.get("dockge").login_js
    assert "emit('login',{username:" in js
    assert "emit('login',c.username" not in js  # 位置参数形状已废弃


# ── Lucky ──────────────────────────────────────────────────────────────

def test_lucky_login_as_capital_fields(monkeypatch):
    """Lucky 前端真发 Account/Password/TwoFA（大写）；小写字段会被当成空账号。"""
    from seven_deck.adapters import lucky as mod
    from seven_deck.adapters.base import AuthError

    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/login":
            bodies.append(json.loads(request.read().decode()))
            ok = bodies[-1].get("Account") == "lu" and bodies[-1].get("Password") == "pw"
            return httpx.Response(200, json=({"ret": 0, "token": "lucky-jwt"} if ok else {"ret": 2, "msg": "IncorrectAccountOrPassword"}))
        if request.method == "GET" and request.url.path == "/api/baseconfigure":
            assert request.headers.get(mod.CHECK_HEADER) == "lucky-jwt"
            return httpx.Response(200, json={})
        return httpx.Response(404, text="no")

    monkeypatch.setattr(mod, "make_client", lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    cred = asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "lu", "pw"))
    assert cred["token"] == "lucky-jwt"
    assert bodies[0] == {"Account": "lu", "Password": "pw", "TwoFA": ""}
    assert asyncio.run(mod.check_token(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "lucky-jwt")) is True

    with pytest.raises(AuthError):
        asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "lu", "WRONG"))


# ── Octop ──────────────────────────────────────────────────────────────

def test_octop_login_shape(monkeypatch):
    """Octop：POST /api/auth/login {username,password} → access_token。"""
    from seven_deck.adapters import octop as mod
    from seven_deck.adapters.base import AuthError

    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "POST" and p == "/api/auth/login":
            bodies.append(json.loads(request.read().decode()))
            ok = bodies[-1].get("username") == "oc" and bodies[-1].get("password") == "pw"
            return httpx.Response(200, json={"access_token": "octop-tok"}) if ok else httpx.Response(
                401, json={"error": {"code": "AUTH_FAILED", "message": "认证失败。", "details": {}}}
            )
        if request.method == "GET" and p == "/api/auth/status":
            assert request.headers.get("X-Octop-Access-Token") == "octop-tok"
            return httpx.Response(200, json={"authenticated": True})
        return httpx.Response(404, text="no")

    monkeypatch.setattr(mod, "make_client", lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    cred = asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "oc", "pw"))
    assert cred["token"] == "octop-tok"
    assert bodies[0] == {"username": "oc", "password": "pw"}
    assert asyncio.run(mod.check_token(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "octop-tok")) is True
    with pytest.raises(AuthError):
        asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "oc", "WRONG"))


# ── WeKnora ────────────────────────────────────────────────────────────

def test_weknora_login_email_password(monkeypatch):
    """WeKnora：POST /api/v1/auth/login {email,password} → {token, refresh_token}。"""
    from seven_deck.adapters import weknora as mod
    from seven_deck.adapters.base import AuthError

    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "POST" and p == "/api/v1/auth/login":
            bodies.append(json.loads(request.read().decode()))
            ok = bodies[-1].get("email") == "a@b.c" and bodies[-1].get("password") == "pw"
            return httpx.Response(
                200, json={"success": True, "token": "wk-tok", "refresh_token": "wk-rf", "user": {"id": 7}}
            ) if ok else httpx.Response(401, json={"success": False, "message": "Invalid email or password", "memberships": None})
        if request.method == "GET" and p == "/api/v1/auth/me":
            assert request.headers.get("Authorization") == "Bearer wk-tok"
            return httpx.Response(200, json={"user": {}})
        return httpx.Response(404, text="no")

    monkeypatch.setattr(mod, "make_client", lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    cred = asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "a@b.c", "pw"))
    assert cred["token"] == "wk-tok"
    assert cred["refresh"] == "wk-rf"
    assert bodies[0] == {"email": "a@b.c", "password": "pw"}
    assert asyncio.run(mod.check_token(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "wk-tok")) is True
    with pytest.raises(AuthError):
        asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "a@b.c", "WRONG"))


# ── Hermes ─────────────────────────────────────────────────────────────

def test_hermes_login_shape(monkeypatch):
    """Hermes：POST /api/auth/login {username,password} → {token,userId,theme}。"""
    from seven_deck.adapters import hermes as mod
    from seven_deck.adapters.base import AuthError

    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if request.method == "POST" and p == "/api/auth/login":
            bodies.append(json.loads(request.read().decode()))
            ok = bodies[-1].get("username") == "hm" and bodies[-1].get("password") == "pw"
            return httpx.Response(200, json={"token": "hm-tok", "userId": 3, "theme": "dark9"}) if ok else httpx.Response(
                401, json={"error": "Invalid username or password"}
            )
        if request.method == "GET" and p == "/api/auth/me":
            assert request.headers.get("Authorization") == "Bearer hm-tok"
            return httpx.Response(200, json={"user": {}})
        return httpx.Response(404, text="no")

    monkeypatch.setattr(mod, "make_client", lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    cred = asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "hm", "pw"))
    assert cred["token"] == "hm-tok"
    assert cred["user_id"] == "3"
    assert bodies[0] == {"username": "hm", "password": "pw"}
    assert asyncio.run(mod.check_token(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "hm-tok")) is True
    with pytest.raises(AuthError):
        asyncio.run(mod.authenticate(SimpleNamespace(lucky_url="http://l", dockge_url="http://d", octop_url="http://o", weknora_url="http://w", hermes_url="http://h"), "hm", "WRONG"))


# ── 绑定面板能看到 14 个 ──────────────────────────────────────────────

def test_sso_apps_lists_new_apps(client):
    r = client.get("/api/sso-apps", cookies=_login_cookie())
    keys = [a["key"] for a in r.json()["apps"]]
    for k in ("dockge", "octop", "weknora", "hermes"):
        assert k in keys
    assert len(keys) == 14
    assert "kavita" not in keys  # 0064：Kavita 当天下线，Readest 无登录不入表


def test_sso_apps_needs_login(client):
    """未登录不给这张表（decisions/0055）。

    表里是家里有哪些应用、各自的主机名前缀与落点——对没登录的人来说
    就是一份免费的踩点清单。它不含凭据，但也没理由公开。
    """
    r = client.get("/api/sso-apps")
    assert r.status_code == 401
    body = r.json()
    assert "apps" not in body
    assert body["error"]["code"] == "unauthorized"
