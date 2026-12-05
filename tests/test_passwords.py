"""P0（decisions/0085）：密码下限统一（成员 8、管理员 10）。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def _client() -> TestClient:
    return TestClient(create_app(mcp_token=""))


def test_first_account_is_admin_and_needs_ten_chars():
    with pytest.raises(ValueError):
        users.add_user("seven", "x" * 8)          # 首账号自动 admin
    first = users.add_user("seven", "x" * 10)
    assert first["role"] == "admin"


def test_add_user_member_threshold():
    users.add_user("seven", "x" * 10)
    with pytest.raises(ValueError):
        users.add_user("m4", "x" * 4)
    with pytest.raises(ValueError):
        users.add_user("m7", "x" * 7)
    assert users.add_user("m8", "x" * 8)["role"] == "member"


def test_add_user_admin_threshold():
    users.add_user("seven", "x" * 10)
    with pytest.raises(ValueError):
        users.add_user("a9", "x" * 9, role="admin")
    assert users.add_user("a10", "x" * 10, role="admin")["role"] == "admin"


def test_reset_and_update_respect_target_role():
    users.add_user("seven", "x" * 10)
    member = users.add_user("kiwi", "x" * 8)
    adm = users.add_user("boss", "x" * 10, role="admin")

    with pytest.raises(ValueError):
        users.reset_password(member["id"], "x" * 7)
    assert users.reset_password(member["id"], "x" * 8) is not None
    with pytest.raises(ValueError):
        users.reset_password(adm["id"], "x" * 9)
    assert users.reset_password(adm["id"], "x" * 10) is not None

    with pytest.raises(ValueError):
        users.update_user(member["id"], password="x" * 4)


def test_change_password_respects_role():
    adm = users.add_user("seven", "x" * 10)
    users.add_user("kiwi", "x" * 8)
    with pytest.raises(ValueError):
        users.change_password(adm["id"], "x" * 10, "y" * 9)
    users.change_password(adm["id"], "x" * 10, "y" * 10)

    member = users.find_user("kiwi")
    with pytest.raises(ValueError):
        users.change_password(member["id"], "x" * 8, "z" * 7)
    users.change_password(member["id"], "x" * 8, "z" * 8)


def test_api_admin_password_and_users_role_matrix():
    users.add_user("seven", "x" * 10)
    c = _client()
    assert c.post("/api/login", json={"name": "seven", "password": "x" * 10}).status_code == 200
    member = c.post("/api/users", json={"name": "kiwi", "password": "x" * 8}).json()["user"]

    r = c.put(f"/api/admin/users/{member['id']}/password", json={"password": "x" * 7})
    assert r.status_code == 400
    assert "8" in r.json()["error"]["message"]
    assert c.put(f"/api/admin/users/{member['id']}/password", json={"password": "x" * 8}).status_code == 200

    r = c.post("/api/users", json={"name": "a9", "password": "x" * 9, "role": "admin"})
    assert r.status_code == 400
    assert c.post("/api/users", json={"name": "a10", "password": "x" * 10, "role": "admin"}).status_code == 200

    admin_id = users.find_user("seven")["id"]
    assert c.put(f"/api/admin/users/{admin_id}/password", json={"password": "x" * 9}).status_code == 400
    assert c.put(f"/api/admin/users/{admin_id}/password", json={"password": "x" * 10}).status_code == 200


def test_old_account_login_not_forced_to_change():
    # 模拟升级前已存在的 4 位账号：直接写哈希，不经过 add_user 的新策略
    users.add_user("seven", "x" * 10)
    data = users._load()
    data["users"].append({
        "id": "u_old", "name": "old", "role": "member",
        "password_hash": users.hash_password("abcd"), "bindings": {},
    })
    users._save(data)
    assert users.check_login("old", "abcd") is not None
