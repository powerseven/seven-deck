"""管理员重置密码（decisions/0032）：重置即登出该成员所有旧会话。"""

from __future__ import annotations

import hashlib
import hmac
import time

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def _client() -> TestClient:
    return TestClient(create_app(mcp_token="t0k"))


def test_reset_kills_old_sessions_and_new_password_works():
    admin = users.add_user("七七", "pass123456", role="admin")
    member = users.add_user("kiwi", "pass5678")

    member_client = _client()
    r = member_client.post("/api/login", json={"name": "kiwi", "password": "pass5678"})
    assert r.status_code == 200
    assert member_client.get("/api/me").status_code == 200

    admin_client = _client()
    admin_client.post("/api/login", json={"name": "七七", "password": "pass123456"})
    r = admin_client.patch(f"/api/users/{member['id']}", json={"password": "newpass999"})
    assert r.status_code == 200

    # 旧会话立刻失效（cookie 还在，但代数对不上）
    assert member_client.get("/api/me").status_code == 401

    # 旧密码不行，新密码行
    assert users.check_login("kiwi", "pass5678") is None
    fresh = _client()
    assert fresh.post("/api/login", json={"name": "kiwi", "password": "newpass999"}).status_code == 200
    assert fresh.get("/api/me").status_code == 200


def test_reset_requires_admin_and_length():
    users.add_user("七七", "pass123456", role="admin")
    member = users.add_user("kiwi", "pass5678")

    member_client = _client()
    member_client.post("/api/login", json={"name": "kiwi", "password": "pass5678"})
    r = member_client.patch(f"/api/users/{member['id']}", json={"password": "whatever99"})
    assert r.status_code == 403

    admin_client = _client()
    admin_client.post("/api/login", json={"name": "七七", "password": "pass123456"})
    r = admin_client.patch(f"/api/users/{member['id']}", json={"password": "short"})
    assert r.status_code == 400


def test_self_change_keeps_own_session():
    """自助改密码（要旧密码）不踢自己；管理员重置才踢。"""
    u = users.add_user("七七", "pass123456", role="admin")
    client = _client()
    client.post("/api/login", json={"name": "七七", "password": "pass123456"})

    r = client.post("/api/me/password", json={"old": "pass123456", "new": "newpass999"})
    assert r.status_code == 200
    assert client.get("/api/me").status_code == 200  # 自己这条还在
    assert users.session_epoch(users.find_user_by_id(u["id"])) == 0


def test_legacy_three_part_session_readonly():
    """P0（decisions/0085）：v1 旧会话只在 /api/whoami 只读可用，写接口一律 401。"""
    u = users.add_user("七七", "pass123456", role="admin")
    exp = str(int(time.time()) + 3600)
    body = f"{u['id']}.{exp}"
    sig = hmac.new(users._secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    legacy = f"{body}.{sig}"

    client = _client()
    client.cookies.set(users.COOKIE_NAME, legacy)
    r = client.get("/api/whoami")
    assert r.status_code == 200
    assert r.json()["user"] == "七七"
    assert client.get("/api/me").status_code == 401
