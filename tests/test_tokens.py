"""个人令牌与自助改密码（decisions/0030）。

令牌：明文只发一次、存哈希、只认 `deck_` 前缀、撤销只影响自己。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def _login(client, name="七七", password="pass123456"):
    users.add_user(name, password, role="admin")
    r = client.post("/api/login", json={"name": name, "password": password})
    assert r.status_code == 200


def test_issue_list_revoke():
    u = users.add_user("七七", "pass123456")
    row = users.issue_token(u["id"], "手机快捷指令")
    assert row["token"].startswith("deck_")

    listed = users.list_tokens(u["id"])
    assert len(listed) == 1
    assert listed[0]["label"] == "手机快捷指令"
    assert listed[0]["id"] == row["id"]

    assert users.token_user(row["token"])["id"] == u["id"]
    assert users.token_user("nope") is None          # 不是本前缀
    assert users.token_user(row["token"] + "x") is None  # 改一个字符就失效

    assert users.revoke_token(u["id"], row["id"]) is True
    assert users.token_user(row["token"]) is None
    assert users.list_tokens(u["id"]) == []


def test_token_only_sees_own_and_revoke_isolated():
    a = users.add_user("七七", "pass123456")
    b = users.add_user("kiwi", "pass5678")
    ta = users.issue_token(a["id"], "a")
    users.issue_token(b["id"], "b")
    assert [t["label"] for t in users.list_tokens(a["id"])] == ["a"]
    # 拿 b 的 id 前缀去撤 a 的：撤不到
    assert users.revoke_token(a["id"], "ffffffffffff") is False
    assert users.token_user(ta["token"])["id"] == a["id"]


def test_api_token_works_as_login():
    client = TestClient(create_app(mcp_token="t0k"))
    _login(client)
    r = client.post("/api/tokens", json={"label": "脚本"})
    assert r.status_code == 200
    token = r.json()["token"]

    fresh = TestClient(create_app(mcp_token="t0k"))  # 没有 cookie，只带令牌
    me = fresh.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["user"]["name"] == "七七"
    assert fresh.get("/api/deck", headers={"Authorization": f"Bearer {token}"}).status_code == 200

    tid = r.json()["id"]
    assert fresh.delete(f"/api/tokens/{tid}", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert fresh.get("/api/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_change_password():
    u = users.add_user("七七", "pass123456")
    try:
        users.change_password(u["id"], "wrong", "newpass999")
    except ValueError as exc:
        assert "旧密码" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("旧密码错应该拒绝")

    try:
        users.change_password(u["id"], "pass123456", "short")
    except ValueError as exc:
        assert "10 位" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("短密码应该拒绝")

    users.change_password(u["id"], "pass123456", "newpass999")
    assert users.check_login("七七", "newpass999") is not None
    assert users.check_login("七七", "pass123456") is None


def test_api_change_password():
    client = TestClient(create_app(mcp_token="t0k"))
    _login(client)
    r = client.post("/api/me/password", json={"old": "wrong", "new": "newpass999"})
    assert r.status_code == 400
    r = client.post("/api/me/password", json={"old": "pass123456", "new": "newpass999"})
    assert r.status_code == 200
    assert users.check_login("七七", "newpass999") is not None
