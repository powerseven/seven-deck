"""「谁在用」：一台设备记住多个成员，点一下切换（decisions/0031）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def _client() -> TestClient:
    return TestClient(create_app(mcp_token="t0k"))


def _login(client: TestClient, name: str, password: str) -> dict:
    r = client.post("/api/login", json={"name": name, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["user"]


def test_switch_between_saved_members():
    a = users.add_user("七七", "pass123456", role="admin")
    b = users.add_user("kiwi", "pass5678")

    client = _client()
    _login(client, "七七", "pass123456")
    rows = client.get("/api/sessions").json()["sessions"]
    assert [(u["name"], u["active"]) for u in rows] == [("七七", True)]

    # 同一台设备再登一个人：两个都记住，新登录的是当前
    _login(client, "kiwi", "pass5678")
    rows = client.get("/api/sessions").json()["sessions"]
    assert {u["name"] for u in rows} == {"七七", "kiwi"}
    assert next(u for u in rows if u["name"] == "kiwi")["active"] is True

    # 切回七七
    r = client.post("/api/switch", json={"id": a["id"]})
    assert r.status_code == 200
    assert r.json()["user"]["name"] == "七七"
    assert client.get("/api/me").json()["user"]["name"] == "七七"

    # 切回 kiwi
    client.post("/api/switch", json={"id": b["id"]})
    assert client.get("/api/me").json()["user"]["name"] == "kiwi"


def test_switch_rejects_unknown_member():
    users.add_user("七七", "pass123456", role="admin")
    client = _client()
    _login(client, "七七", "pass123456")
    r = client.post("/api/switch", json={"id": "u_nobody"})
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "not_saved"


def test_logout_keeps_others_switchable():
    """退出当前 ≠ 把设备清空：其他人还在名单里，点一下就能切回去。"""
    a = users.add_user("七七", "pass123456", role="admin")
    users.add_user("kiwi", "pass5678")
    client = _client()
    _login(client, "七七", "pass123456")
    _login(client, "kiwi", "pass5678")

    client.post("/api/logout")  # 退出 kiwi
    assert client.get("/api/me").status_code == 401

    rows = client.get("/api/sessions").json()["sessions"]
    assert [u["name"] for u in rows] == ["七七"]  # 七七还记着
    assert client.post("/api/switch", json={"id": a["id"]}).status_code == 200
    assert client.get("/api/me").json()["user"]["name"] == "七七"

    client.post("/api/logout/all")
    assert client.get("/api/sessions").json()["sessions"] == []
    assert client.post("/api/switch", json={"id": a["id"]}).status_code == 404


def test_sessions_empty_on_fresh_device():
    client = _client()
    assert client.get("/api/sessions").json()["sessions"] == []
    # 设备上谁都没登录过：切谁都不行
    assert client.post("/api/switch", json={"id": "u_x"}).status_code == 404
