# -*- coding: utf-8 -*-
"""`/api/health/services`（decisions/0085）：登录门、成员/管理员字段与同轮数据。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import seven_deck.main as main
from seven_deck import users


@pytest.fixture()
def probe_stubs(monkeypatch):
    calls: dict[str, int] = {"cached": 0, "now": 0}

    async def fake_probe(_st, targets):
        calls["cached"] += 1
        return {"abs": False, "emby": True}

    async def fake_now(_st, targets):
        calls["now"] += 1
        return {"abs": True, "emby": True}

    def fake_details():
        return {
            "abs": {
                "last_success_at": "2026-12-05T07:00:00+00:00",
                "last_error_code": "connect_timeout",
                "last_error": "connect timeout http://192.168.31.231:13378?token=CANARY_SVC_TOKEN",
                "latency_ms": 2001,
            },
            "emby": {
                "last_success_at": "2026-12-05T07:01:00+00:00",
                "last_error_code": None,
                "last_error": None,
                "latency_ms": 12,
            },
        }

    monkeypatch.setattr(main, "probe_health", fake_probe)
    monkeypatch.setattr(main, "probe_health_now", fake_now)
    monkeypatch.setattr(main, "cached_details", fake_details)
    monkeypatch.setattr(main, "last_cached", lambda: True)
    return calls


def _users():
    if not users.list_users():
        users.add_user("admin", "x" * 12, role="admin")
        users.add_user("member", "x" * 12, role="member")
    return {u["name"]: u for u in users.list_users()}


def _client_for(name: str) -> TestClient:
    client = TestClient(main.create_app(mcp_token="t0k-" + "a" * 20))
    resp = client.post("/api/login", json={"name": name, "password": "x" * 12})
    assert resp.status_code == 200, resp.text
    return client


def test_anonymous_is_401(probe_stubs):
    client = TestClient(main.create_app(mcp_token="t0k-" + "a" * 20))
    resp = client.get("/api/health/services")
    assert resp.status_code == 401
    assert resp.json()["error"] == "unauthorized"
    assert resp.headers.get("x-request-id")
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in resp.headers["content-security-policy"]


def test_member_sees_codes_but_not_diagnostics(probe_stubs):
    people = _users()
    client = _client_for("member")
    resp = client.get("/api/health/services")
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True
    assert body["up"] == {"abs": False, "emby": True}
    assert body["cached"] is True
    row = next(item for item in body["services"] if item["id"] == "abs")
    assert row["last_success_at"] == "2026-12-05T07:00:00+00:00"
    assert row["last_error_code"] == "connect_timeout"
    assert row["last_error"] is None
    assert "target" not in row
    assert row["latency_ms"] == 2001


def test_admin_gets_sanitized_error_and_target(probe_stubs):
    _users()
    client = _client_for("admin")
    resp = client.get("/api/health/services")
    assert resp.status_code == 200
    body = resp.json()
    row = next(item for item in body["services"] if item["id"] == "abs")
    # 运维接口也不得回显内部地址/凭据：URL 替换成 [url]，token 被脱敏。
    assert "http://" not in row["last_error"]
    assert "192.168" not in row["last_error"]
    assert "CANARY_SVC_TOKEN" not in row["last_error"]
    assert row["last_error"] == "connect timeout [url]"
    assert row["target"].startswith("http://192.168.31.231")
    assert "?" not in row["target"]
    healthy = next(item for item in body["services"] if item["id"] == "emby")
    assert healthy["last_error"] is None


def test_mcp_token_is_admin_and_refresh(probe_stubs):
    token = "t0k-" + "a" * 20
    client = TestClient(main.create_app(mcp_token=token))
    resp = client.get(
        "/api/health/services?refresh=1",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["cached"] is False
    assert probe_stubs["now"] == 1
    assert any("target" in item for item in body["services"])


def test_member_refresh_is_ignored(probe_stubs):
    _users()
    client = _client_for("member")
    resp = client.get("/api/health/services?refresh=1")
    assert resp.status_code == 200
    assert probe_stubs["cached"] == 1
    assert probe_stubs["now"] == 0
    assert resp.json()["cached"] is True


def test_probe_failure_is_200_not_500(monkeypatch):
    async def boom(_st, _targets):
        raise RuntimeError("probe died")

    monkeypatch.setattr(main, "probe_health", boom)
    client = TestClient(main.create_app(mcp_token="t0k-" + "a" * 20))
    resp = client.get(
        "/api/health/services",
        headers={"Authorization": "Bearer t0k-" + "a" * 20},
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": False, "error": "probe_failed", "up": {}}


def test_registry_targets_failure_is_structured(monkeypatch):
    def boom():
        raise RuntimeError("services.yaml unreadable")

    monkeypatch.setattr(main, "health_targets", boom)
    client = TestClient(main.create_app(mcp_token="t0k-" + "a" * 20))
    resp = client.get(
        "/api/health/services",
        headers={"Authorization": "Bearer t0k-" + "a" * 20},
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "ok": False,
        "error": "registry_unavailable",
        "up": {},
    }
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers.get("x-request-id")


def test_registry_services_failure_is_structured(probe_stubs, monkeypatch):
    def boom():
        raise RuntimeError("services.yaml unreadable")

    monkeypatch.setattr(main, "load_services", boom)
    client = TestClient(main.create_app(mcp_token="t0k-" + "a" * 20))
    resp = client.get(
        "/api/health/services",
        headers={"Authorization": "Bearer t0k-" + "a" * 20},
    )
    assert resp.status_code == 200
    assert resp.json()["error"] == "registry_unavailable"
