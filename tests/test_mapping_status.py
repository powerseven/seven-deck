# -*- coding: utf-8 -*-
"""映射状态机与真实验证（decisions/0088）：ok/auth_failed/unreachable/mismatch。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.adapters import abs as abs_mod
from seven_deck.adapters import calibre as calibre_mod
from seven_deck.adapters import emby as emby_mod
from seven_deck.adapters import moviepilot as mp_mod
from seven_deck.adapters import qbittorrent as qb_mod
from seven_deck.adapters.base import AuthError
from seven_deck.config import settings
from seven_deck.main import create_app
from seven_deck.repository import users as user_repo
from seven_deck.services import audit as audit_svc
from seven_deck.services import catalog as catalog_svc


async def fake_emby_auth(st, username, password):
    if password != "pw":
        raise AuthError("Emby 用户名或密码不对")
    return {"token": "etok", "user_id": "e111", "server_id": "srv1"}


async def fake_calibre_auth(st, username, password):
    return {"token": "ctok", "user_id": username, "server_id": ""}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(emby_mod, "authenticate", fake_emby_auth)
    monkeypatch.setattr(calibre_mod, "authenticate", fake_calibre_auth)
    for name, value in {
        "emby_url": "http://emby.internal",
        "abs_url": "http://abs.internal",
        "qb_url": "http://qb.internal",
        "mp_url": "http://mp.internal",
        "reader_url": "http://reader.internal",
        "calibre_url": "http://cw.internal",
        "emby_key": "k",
        "emby_public_raw": "https://emby.example",
        "abs_public_raw": "https://abs.example",
        "qb_public_raw": "https://qb.example",
        "mp_public_raw": "https://mp.example",
        "calibre_public_raw": "https://book.example",
        "reader_public_raw": "https://book.example",
    }.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    users.add_user("status", "pass123456")
    c = TestClient(create_app(mcp_token=""))
    with c:
        c.post("/api/login", json={"name": "status", "password": "pass123456"})
        c.post("/api/me/bindings/emby", json={"username": "status", "password": "pw"})
        yield c


def _uid() -> str:
    return users.find_user("status")["id"]


def _emby_row(client) -> dict:
    return next(x for x in client.get("/api/me/bindings").json()["bindings"] if x["key"] == "emby")


def test_ok_check_marks_bound(client, monkeypatch):
    async def ok(st, token, uid=""):
        return True

    monkeypatch.setattr(emby_mod, "check_token", ok)
    r = client.get("/api/me/bindings/check?svc=emby")
    assert r.status_code == 200, r.text
    row = r.json()["bindings"][0]
    assert row["key"] == "emby"
    assert row["status"] == "bound"
    assert row["valid"] is True
    assert user_repo.credential(_uid(), "emby")["verify_state"] == "ok"


def test_auth_failure_marks_stale_and_keeps_old_credential(client, monkeypatch):
    async def expired(st, token, uid=""):
        return False

    async def reject(st, username, password):
        raise AuthError("密码失效")

    monkeypatch.setattr(emby_mod, "check_token", expired)
    monkeypatch.setattr(emby_mod, "authenticate", reject)
    r = client.get("/api/me/bindings/check?svc=emby")
    row = r.json()["bindings"][0]
    assert row["status"] == "stale"
    assert row["valid"] is False
    stored = user_repo.credential(_uid(), "emby")
    assert stored["verify_state"] == "auth_failed"
    # 失败不覆盖旧 token
    assert stored["token_user_id"] == "e111"


def test_unreachable_marks_service_offline(client, monkeypatch):
    async def boom(st, token, uid=""):
        raise RuntimeError("network down")

    monkeypatch.setattr(emby_mod, "check_token", boom)
    r = client.get("/api/me/bindings/check?svc=emby")
    row = r.json()["bindings"][0]
    assert row["status"] == "service_offline"
    assert row["valid"] is None
    assert user_repo.credential(_uid(), "emby")["verify_state"] == "unreachable"


def test_unknown_svc_is_400(client):
    assert client.get("/api/me/bindings/check?svc=plex").status_code == 400


def test_mismatch_needs_repair_until_rebind(client, monkeypatch):
    async def ok(st, token, uid=""):
        return True

    monkeypatch.setattr(emby_mod, "check_token", ok)
    user_repo.set_binding_identity(_uid(), "emby", "someone-else")
    row = _emby_row(client)
    assert row["status"] == "stale"
    assert row["needs_repair"] is True
    assert row["status_label"] == "映射冲突，需重绑"
    # 重绑写回一致
    assert client.post("/api/me/bindings/emby", json={"username": "status", "password": "pw"}).status_code == 200
    row = _emby_row(client)
    assert row["status"] == "bound"
    assert row["needs_repair"] is False
    stored = user_repo.credential(_uid(), "emby")
    assert stored["remote_id"] == stored["token_user_id"] == "e111"


def test_capability_unsupported_and_unconfigured_statuses():
    app = catalog_svc.ServiceSpec("x", "X", "x", "unsupported", "/", required=False)
    assert catalog_svc.status_of({"username": "u"}, app, True) == ("unsupported", "仅跳转")
    row = {"username": "u", "remote_id": "", "token_user_id": ""}
    assert catalog_svc.status_of(row, app, False)[0] == "unconfigured"
    assert catalog_svc.status_of(None, app, True)[0] == "unbound"
    # 空身份不能算共享
    assert catalog_svc.identity_of({"remote_id": "", "token_user_id": "", "username": ""}) == ""


# ── U6：五个必需服务的验证状态都要有参数化证据（评审 P2-5） ──────────────
#
# 之前只有 Emby 覆盖 ok/auth_failed/unreachable；其余四家只要换错函数名或
# 漏接 check，测试也全绿。这里对每一家都真的走一遍「绑定 → 检测」。
_REQUIRED_CASES = (
    ("emby", "emby", "emby", emby_mod, "check_token", "e111"),
    ("abs", "abs", "abs", abs_mod, "check_token", "a222"),
    ("reader", "calibre", "reader", calibre_mod, "check_session", "hub"),
    ("qbittorrent", "qbittorrent", "qbittorrent", qb_mod, "check_session", "hub"),
    ("moviepilot", "moviepilot", "moviepilot", mp_mod, "check_token", "hub"),
)


def _row_by_key(client, key: str) -> dict:
    return next(x for x in client.get("/api/me/bindings").json()["bindings"] if x["key"] == key)


@pytest.mark.parametrize(
    "api_svc,binding_key,display_key,mod,check_name,remote_id",
    _REQUIRED_CASES,
)
def test_required_service_ok_states(
    client, monkeypatch, api_svc, binding_key, display_key, mod, check_name, remote_id
):
    async def auth(st, username, password):
        return {"token": "tok", "user_id": remote_id, "server_id": "srv"}

    async def ok(st, token, *args):
        return True

    monkeypatch.setattr(mod, "authenticate", auth)
    monkeypatch.setattr(mod, check_name, ok)
    r = client.post(f"/api/me/bindings/{api_svc}", json={"username": "u", "password": "pw"})
    assert r.status_code == 200, r.text
    r = client.get(f"/api/me/bindings/check?svc={api_svc}")
    assert r.status_code == 200, r.text
    row = _row_by_key(client, display_key)
    assert row["status"] == "bound", (api_svc, row)
    assert row["valid"] is True
    assert user_repo.credential(_uid(), binding_key)["verify_state"] == "ok"


@pytest.mark.parametrize(
    "api_svc,binding_key,display_key,mod,check_name,remote_id",
    _REQUIRED_CASES,
)
def test_required_service_auth_failed_states(
    client, monkeypatch, api_svc, binding_key, display_key, mod, check_name, remote_id
):
    async def auth(st, username, password):
        return {"token": "tok", "user_id": remote_id, "server_id": "srv"}

    async def expired(st, token, *args):
        return False

    async def reject(st, username, password):
        raise AuthError("密码失效")

    monkeypatch.setattr(mod, "authenticate", auth)
    monkeypatch.setattr(mod, check_name, expired)
    assert client.post(
        f"/api/me/bindings/{api_svc}", json={"username": "u", "password": "pw"}
    ).status_code == 200
    monkeypatch.setattr(mod, "authenticate", reject)
    r = client.get(f"/api/me/bindings/check?svc={api_svc}")
    assert r.status_code == 200, r.text
    row = _row_by_key(client, display_key)
    assert row["status"] == "stale", (api_svc, row)
    assert row["valid"] is False
    assert user_repo.credential(_uid(), binding_key)["verify_state"] == "auth_failed"


@pytest.mark.parametrize(
    "api_svc,binding_key,display_key,mod,check_name,remote_id",
    _REQUIRED_CASES,
)
def test_required_service_unreachable_states(
    client, monkeypatch, api_svc, binding_key, display_key, mod, check_name, remote_id
):
    async def auth(st, username, password):
        return {"token": "tok", "user_id": remote_id, "server_id": "srv"}

    async def boom(st, token, *args):
        raise RuntimeError("network down")

    monkeypatch.setattr(mod, "authenticate", auth)
    monkeypatch.setattr(mod, check_name, boom)
    assert client.post(
        f"/api/me/bindings/{api_svc}", json={"username": "u", "password": "pw"}
    ).status_code == 200
    r = client.get(f"/api/me/bindings/check?svc={api_svc}")
    assert r.status_code == 200, r.text
    row = _row_by_key(client, display_key)
    assert row["status"] == "service_offline", (api_svc, row)
    assert user_repo.credential(_uid(), binding_key)["verify_state"] == "unreachable"


def test_bindcheck_relogin_writes_repair_audit_without_secrets(client, monkeypatch):
    """自动重登改 remote_id 也必须留审计，且不落密码（P2-4/U13）。"""
    async def expired(st, token, uid=""):
        return False

    async def relogin(st, username, password):
        return {"token": "etok2", "user_id": "e111", "server_id": "srv1"}

    monkeypatch.setattr(emby_mod, "check_token", expired)
    monkeypatch.setattr(emby_mod, "authenticate", relogin)
    assert client.get("/api/me/bindings/check?svc=emby").status_code == 200
    rows = audit_svc.tail(50)
    repairs = [x for x in rows if x["tool"] == "binding.repair"]
    assert repairs, rows
    assert any(x["params"].get("action") == "bindcheck_relogin" for x in repairs)
    dump = str(repairs)
    assert "pw" not in dump and "etok2" not in dump
