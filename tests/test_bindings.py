# -*- coding: utf-8 -*-
"""应用绑定的两条接口（decisions/0083）。

`POST /api/me/bindings/{svc}` 与 `POST /api/admin/users/{uid}/bindings/{svc}`
以前直接调 `vault.set_credential(uid, svc, username, password)`，而 `token` 是
必填位置参数——于是两条接口**必定 400**
`set_credential() missing 1 required positional argument: 'token'`，
「应用绑定」整条链路在页面上是死的（`/admin/users` 的「帮他绑」也点不通）。

修法是抽一个 `_bind_user_svc()`：先 `sso.resolve(spec.auth)` 真登一次拿 token，
再落库——与 `/api/bind/{svc}` 同一条路。这里用假 `authenticate` 把两条接口都跑一遍。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import users, vault
from seven_deck.adapters import abs as abs_mod
from seven_deck.adapters import emby as emby_mod
from seven_deck.adapters.base import AuthError
from seven_deck.main import create_app


async def fake_emby_auth(st, username, password):
    if password != "pw":
        raise AuthError("Emby 用户名或密码不对")
    return {"token": "etok", "user_id": "e111", "server_id": "srv1"}


async def fake_abs_auth(st, username, password):
    if password != "pw":
        raise AuthError("Audiobookshelf 用户名或密码不对")
    return {"token": "atok", "user_id": "a222", "server_id": ""}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(emby_mod, "authenticate", fake_emby_auth)
    monkeypatch.setattr(abs_mod, "authenticate", fake_abs_auth)
    users.add_user("kiwi", "pass123456")  # 第一个账号 = 管理员
    c = TestClient(create_app(mcp_token=""))
    with c:
        c.post("/api/login", json={"name": "kiwi", "password": "pass123456"})
        yield c


def test_me_binding_actually_stores_a_token(client):
    uid = users.find_user("kiwi")["id"]
    r = client.post("/api/me/bindings/emby", json={"username": "kiwi", "password": "pw"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    stored = vault.get_credential(uid, "emby")
    assert stored is not None
    assert stored["token"] == "etok"
    assert stored["token_user_id"] == "e111"
    assert stored["server_id"] == "srv1"
    assert vault.has(uid, "emby") is True


def test_me_binding_wrong_password_is_401_and_does_not_store(client):
    uid = users.find_user("kiwi")["id"]
    r = client.post("/api/me/bindings/abs", json={"username": "kiwi", "password": "wrong"})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "auth_failed"
    assert vault.has(uid, "abs") is False


def test_admin_can_bind_on_behalf_of_a_member(client):
    """管理员「帮他绑」走的是另一条接口，以前同样少传 token。"""
    member = users.add_user("lily", "pass123456")
    r = client.post(
        f"/api/admin/users/{member['id']}/bindings/emby",
        json={"username": "lily", "password": "pw"},
    )
    assert r.status_code == 200, r.text
    stored = vault.get_credential(member["id"], "emby")
    assert stored is not None and stored["token"] == "etok"
    # 不该顺手把管理员自己也绑上
    assert vault.has(users.find_user("kiwi")["id"], "emby") is False


def test_binding_unknown_app_is_a_clean_400(client):
    r = client.post("/api/me/bindings/plex", json={"username": "x", "password": "p"})
    assert r.status_code == 400
    assert r.json()["ok"] is False
