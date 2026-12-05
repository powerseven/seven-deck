from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def test_first_account_becomes_admin():
    first = users.add_user("七七", "pass123456")
    second = users.add_user("kiwi", "pass123456")
    assert first["role"] == "admin"
    assert second["role"] == "member"


def test_password_hash_ring_roundtrip():
    stored = users.hash_password("pass123456")
    assert users.verify_password("pass123456", stored) is True
    assert users.verify_password("bad", stored) is False
    assert stored != users.hash_password("pass123456"), "同样的密码存两次，结果要不一样（有盐）"


def test_login_and_session():
    created = users.add_user("kiwi", "pass123456")
    assert users.check_login("kiwi", "pass123456")["id"] == created["id"]
    assert users.check_login("kiwi", "wrong") is None
    assert users.check_login("nobody", "x") is None  # 没这个人

    # cookie 走一个来回
    value = users.make_session(created["id"])
    assert users.from_request({users.COOKIE_NAME: value})["name"] == "kiwi"
    assert users.from_request({users.COOKIE_NAME: "garbage"}) is None
    assert users.from_request({}) is None


def test_session_dies_when_user_deleted():
    created = users.add_user("kiwi", "pass123456")
    value = users.make_session(created["id"])
    users.delete_user(created["id"])
    assert users.from_request({users.COOKIE_NAME: value}) is None


def test_binding_of_filters_empty():
    admin = users.add_user("七七", "pass123456")
    users.update_user(admin["id"], bindings={"emby": "abc", "abs": " ", "calibre": "zzz"})
    user = users.find_user_by_id(admin["id"])
    assert users.binding_of(users.public_view(user)) == {"emby": "abc"}


def test_cannot_delete_last_admin():
    admin = users.add_user("七七", "pass123456")
    member = users.add_user("kiwi", "pass123456")
    with pytest.raises(ValueError):
        users.delete_user(admin["id"])  # 成员还在时，不能把唯一的管理员删了
    assert users.delete_user(member["id"]) is True
    assert users.count_users() == 1


def test_login_api_and_deck_needs_session():
    app = create_app(mcp_token="")
    client = TestClient(app)
    with client:
        # 没人没登录：/api/deck 要登录
        assert client.get("/api/deck").status_code == 401

        # 第一次启用：直接创建管理员
        resp = client.post("/api/login", json={"name": "七七", "password": "pass123456"})
        assert resp.status_code == 200
        assert resp.json()["user"]["role"] == "admin"
        assert client.get("/api/deck").status_code == 200

        # 登出后又进不去
        client.post("/api/logout")
        assert client.get("/api/deck").status_code == 401


def test_login_wrong_password_rejected():
    users.add_user("七七", "pass123456")
    client = TestClient(create_app(mcp_token=""))
    resp = client.post("/api/login", json={"name": "七七", "password": "nope"})
    assert resp.status_code == 401


def test_member_cannot_touch_admin_api():
    users.add_user("七七", "pass123456")
    client = TestClient(create_app(mcp_token=""))
    with client:
        client.post("/api/login", json={"name": "七七", "password": "pass123456"})
        member = client.post("/api/users", json={"name": "kiwi", "password": "pass123456"}).json()["user"]

        # 用 ano 客户端模拟成员登录
        member_client = TestClient(create_app(mcp_token=""))
        with member_client:
            member_client.post("/api/login", json={"name": "kiwi", "password": "pass123456"})
            assert member_client.get("/api/users").status_code == 403
            assert member_client.post("/api/users", json={"name": "x", "password": "yyyy"}).status_code == 403
            assert member_client.get("/api/service-users").status_code == 403


def test_admin_assigns_binding_then_deck_uses_it():
    """管理员把成员绑到某个 Emby 用户后，/api/deck 快照按那个人出。"""
    users.add_user("七七", "pass123456")
    client = TestClient(create_app(mcp_token=""))
    with client:
        client.post("/api/login", json={"name": "七七", "password": "pass123456"})
        member = client.post("/api/users", json={"name": "kiwi", "password": "pass123456"}).json()["user"]
        assert client.patch(
            f"/api/users/{member['id']}", json={"bindings": {"emby": "e111"}}
        ).status_code == 200

    member_client = TestClient(create_app(mcp_token=""))
    with member_client:
        member_client.post("/api/login", json={"name": "kiwi", "password": "pass123456"})
        data = member_client.get("/api/deck").json()
        assert data["user"]["bindings"] == {"emby": "e111"}


def test_member_name_keeps_single_quote_verbatim():
    """成员名里的单引号**原样存、原样出**——所以转义是前端的活（decisions/0055）。

    这条不是"允许注入"的宣言，是把可达性钉住：`add_user` 只校验 1-20 个字，
    `'` 过得去，`/api/users` 也原样返回。页面里 `delUser('${esc(u.id)}',
    '${esc(u.name)}')` 那处内联事件属性于是拿到一个能截断 JS 串的名字
    （`esc` 不转单引号）。护栏在 `tests/test_web_dom.py`，用 `jsq`。

    服务端**不**做"删掉危险字符"的净化：名字是给人看的，`O'Brien` 是合法姓名，
    砍掉撇号是把转义的责任推给数据、并且悄悄改用户输入。出口转义才对。
    """
    evil = "x');alert(1)//"  # 14 个字，在上限 20 之内
    assert len(evil) <= 20
    created = users.add_user(evil, "pass123456")
    assert created["name"] == evil, "存进去就被改了？那前端护栏的前提就不成立"
    assert users.find_user(evil)["name"] == evil
    assert [u["name"] for u in users.list_users()] == [evil]

    client = TestClient(create_app(mcp_token=""))
    with client:
        client.post("/api/login", json={"name": evil, "password": "pass123456"})
        assert client.get("/api/users").json()["users"][0]["name"] == evil


def test_clearing_bindings_removes_old_rows():
    """评审 P1-2：清空绑定后 binding_of 不能再返回旧账号。"""
    admin = users.add_user("七七", "pass123456")
    users.update_user(admin["id"], bindings={"emby": "e111", "abs": "a111"})
    assert users.binding_of(users.find_user_by_id(admin["id"])) == {"emby": "e111", "abs": "a111"}
    got = users.update_user(admin["id"], bindings={})
    assert got is not None
    assert users.binding_of(users.find_user_by_id(admin["id"])) == {}
    from seven_deck import db

    with db.read_conn() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM bindings WHERE user_id=?", (admin["id"],)
        ).fetchone()[0] == 0


def test_last_admin_cannot_be_demoted_atomically():
    """评审 P0-4：最后一个管理员降级必须在事务内判断。"""
    from seven_deck.repository import users as user_repo

    first = users.add_user("七七", "pass123456")
    second = users.add_user("kiwi", "pass123456", role="admin")
    got, reason = user_repo.set_role(second["id"], "member")
    assert got is not None and reason == ""
    got, reason = user_repo.set_role(first["id"], "member")
    assert got is None and reason == "last_admin"
    assert users.find_user_by_id(first["id"])["role"] == "admin"


def test_stale_full_snapshot_does_not_delete_concurrent_user():
    """评审 P0-4：旧整表快照回写也不能删掉并发新建的用户。"""
    alice = users.add_user("alice", "pass123456")
    snapshot = users._load()
    eve = users.add_user("eve", "pass123456")
    users.set_modules(alice["id"], ["now"])
    users._save(snapshot)
    assert users.find_user_by_id(eve["id"]) is not None
