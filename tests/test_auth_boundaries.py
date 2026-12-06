"""评审回归（C-1/H-1/H-2/H-3/M-1）：身份与 Cookie 转发边界。

四条攻击路径都必须有负向断言，不能只靠「全量测试绿」：
- C-1 伪造 / 旧 epoch / 已删用户 / sso / v1 塞进 deck_session，不得换 CW 会话；
- H-1 只读 sso / v1 调 /api/whoami 只返回身份，不得下发 CW session；
- H-2 非 deck 公网 host 调 /api/login 必须 403；
- H-3 转发 reader / CW 前必须剥掉 deck_*。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import time

import httpx
from fastapi.testclient import TestClient

import seven_deck.main as main
from seven_deck import book_session, inprogress, users, vault
from seven_deck.config import settings
from seven_deck.main import create_app


def _client() -> TestClient:
    return TestClient(create_app(mcp_token=""))


def _admin(name: str = "seven") -> dict:
    return users.add_user(name, "pass123456", role="admin")


def _session(user: dict) -> str:
    return users.make_session(user["id"], users.session_epoch(user))


def _legacy(user: dict) -> str:
    exp = str(int(time.time()) + 3600)
    body = f"{user['id']}.{exp}"
    sig = hmac.new(users._secret(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def _set_cookie_names(resp) -> list[str]:
    return [raw.split("=", 1)[0].strip() for raw in resp.headers.get_list("set-cookie")]


def _assert_no_cw_session(resp) -> None:
    assert "session" not in _set_cookie_names(resp), resp.headers.get_list("set-cookie")


def _page(client: TestClient, cookie: str):
    return client.get(
        "/",
        headers={
            "Cookie": cookie,
            "Host": "deck.tinyseven.cc:7777",
            "X-Forwarded-Proto": "https",
        },
    )


# ── C-1：未验签 uid 不能换 CW 会话 ──────────────────────────────────────


def test_session_uid_verifies_signature_aud_epoch_and_user(monkeypatch):
    u = _admin()
    good = _session(u)
    assert users.session_uid(good) == u["id"]
    assert users.session_uid(f"{u['id']}.anything.else") == ""
    assert users.session_uid(users.make_sso_session(u["id"], users.session_epoch(u))) == ""
    assert users.session_uid(_legacy(u)) == ""

    users.reset_password(u["id"], "newpass1234")
    assert users.session_uid(good) == ""       # 旧 epoch 作废
    fresh = users.find_user_by_id(u["id"])
    assert users.session_uid(_session(fresh)) == u["id"]

    dead = users.add_user("dead", "pass123456")
    dead_session = _session(dead)
    assert users.delete_user(dead["id"]) is True
    assert users.session_uid(dead_session) == ""


def test_forged_stale_sso_v1_and_deleted_sessions_do_not_mint_cw(monkeypatch):
    victim = _admin("victim")
    original_session = _session(victim)

    # 任何一次「用 uid 换 CW 会话」的尝试都要被记录；伪造路径必须一次都不触发。
    tried: list[str] = []
    monkeypatch.setattr(
        vault, "get_credential",
        lambda uid, svc: (tried.append(uid), {"username": "cw", "password": "cw"})[1],
    )

    c = _client()
    _assert_no_cw_session(_page(c, f"deck_session={victim['id']}.anything.else"))

    # 旧 epoch（密码重置后）
    users.reset_password(victim["id"], "newpass1234")
    _assert_no_cw_session(_page(c, f"deck_session={original_session}"))

    # sso 值塞进 deck_session
    sso = users.make_sso_session(victim["id"], users.session_epoch(users.find_user_by_id(victim["id"])))
    _assert_no_cw_session(_page(c, f"deck_session={sso}"))

    # v1 值塞进 deck_session
    _assert_no_cw_session(_page(c, f"deck_session={_legacy(victim)}"))

    # 已删用户的旧会话
    gone = users.add_user("gone", "pass123456")
    gone_session = _session(gone)
    users.delete_user(gone["id"])
    _assert_no_cw_session(_page(c, f"deck_session={gone_session}"))

    assert tried == [], f"未验签路径触发了 CW 登录: {tried}"


# ── H-1：只读 sso / v1 只能展示身份，不能换 CW 会话 ─────────────────────


def test_whoami_sso_only_returns_identity_without_cw_session(monkeypatch):
    u = _admin()
    vault.set_credential(u["id"], "calibre", "cw-user", "cw-pass", "")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(book_session, "_cw_login", lambda n, p: (calls.append((n, p)), "CW")[1])

    sso = users.make_sso_session(u["id"], users.session_epoch(u))
    c = _client()
    r = c.get(
        "/api/whoami",
        headers={"Cookie": f"deck_sso={sso}", "Host": "book.tinyseven.cc:7777"},
    )
    assert r.status_code == 200
    assert r.json()["user"] == u["name"]
    assert calls == []
    _assert_no_cw_session(r)


def test_whoami_v1_only_returns_identity_without_cw_session(monkeypatch):
    u = _admin()
    vault.set_credential(u["id"], "calibre", "cw-user", "cw-pass", "")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(book_session, "_cw_login", lambda n, p: (calls.append((n, p)), "CW")[1])

    c = _client()
    r = c.get(
        "/api/whoami",
        headers={"Cookie": f"deck_session={_legacy(u)}", "Host": "book.tinyseven.cc:7777"},
    )
    assert r.status_code == 200
    assert r.json()["user"] == u["name"]
    assert calls == []
    _assert_no_cw_session(r)


def test_whoami_valid_session_can_still_repair_cw_session(monkeypatch):
    u = _admin()
    vault.set_credential(u["id"], "calibre", "cw-user", "cw-pass", "")
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(book_session, "_cw_login", lambda n, p: (calls.append((n, p)), "CW-NEW")[1])

    c = _client()
    r = c.get(
        "/api/whoami",
        headers={
            "Cookie": f"deck_session={_session(u)}",
            "Host": "deck.tinyseven.cc:7777",
            "X-Forwarded-Proto": "https",
        },
    )
    assert r.status_code == 200 and r.json()["user"] == u["name"]
    assert calls == [("cw-user", "cw-pass")]
    cookies = r.headers.get_list("set-cookie")
    assert any(x.startswith("session=CW-NEW") for x in cookies), cookies
    assert r.headers.get("x-deck-session-fixed") == "1"


# ── H-2：配置里的应用公网 host 不能登录 deck ────────────────────────────


def test_login_host_matrix_rejects_application_and_unknown_public_hosts(monkeypatch):
    monkeypatch.setattr(settings, "deck_public", "https://deck.tinyseven.cc:7777")
    monkeypatch.setattr(settings, "emby_public", "https://emby.example.com")
    monkeypatch.setattr(settings, "abs_public", "https://abs.example.com")
    monkeypatch.setattr(settings, "calibre_public", "https://calibre.example.com")
    monkeypatch.setattr(settings, "mp_public", "https://mp.example.com")
    _admin()
    c = _client()

    allowed = [
        "deck.tinyseven.cc:7777",
        "deck.tinyseven.cc",
        "192.168.31.231:9100",
        "localhost:9100",
        "testserver",
    ]
    refused = [
        "book.tinyseven.cc:7777",
        "ting.tinyseven.cc:7777",
        "pod.tinyseven.cc:7777",
        "emby.example.com",
        "abs.example.com",
        "calibre.example.com",
        "mp.example.com",
        "evil.example.org",
        "8.8.8.8",
    ]

    for host in allowed:
        r = c.post(
            "/api/login",
            json={"name": "seven", "password": "pass123456"},
            headers={"Host": host, "X-Forwarded-Proto": "https"},
        )
        assert r.status_code == 200, (host, r.status_code, r.text)

    for host in refused:
        r = c.post(
            "/api/login",
            json={"name": "seven", "password": "pass123456"},
            headers={"Host": host, "X-Forwarded-Proto": "https"},
        )
        assert r.status_code == 403, (host, r.status_code, r.text)
        assert r.json()["error"]["code"] == "wrong_host"
        assert not any(
            raw.startswith("deck_session=") and not raw.startswith('deck_session=""')
            for raw in r.headers.get_list("set-cookie")
        ), host


# ── H-3：转发 reader / CW 前剥离 deck_* ─────────────────────────────────


def test_reader_forward_from_sso_middleware_strips_deck_cookies(monkeypatch):
    u = _admin()
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("cookie", ""))
        return httpx.Response(
            200, json={"authenticated": True, "user": {"name": u["name"], "role": "admin"}}
        )

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(main, "make_client", lambda *a, **k: async_client)

    c = _client()
    r = _page(
        c,
        f"deck_session={_session(u)}; deck_saved=SAVED; deck_sso=SSO; "
        "session=FAKE-CW; abs_other=1",
    )
    assert r.status_code == 200
    assert len(seen) == 1
    assert "deck_session" not in seen[0]
    assert "deck_saved" not in seen[0]
    assert "deck_sso" not in seen[0]
    assert "session=FAKE-CW" in seen[0]
    assert "abs_other=1" in seen[0]


def test_whoami_cw_forward_strips_deck_cookies(monkeypatch):
    u = _admin()
    vault.set_credential(u["id"], "calibre", "cw-user", "cw-pass", "")
    seen: list[str] = []
    login_calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("cookie", ""))
        return httpx.Response(200, text='<a href="/logout">seven</a>')

    def factory() -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handler))

    monkeypatch.setattr(book_session, "_http_client", factory)
    monkeypatch.setattr(book_session, "_cw_login", lambda n, p: (login_calls.append((n, p)), "CW")[1])

    c = _client()
    r = c.get(
        "/api/whoami",
        headers={
            "Cookie": f"deck_session={_session(u)}; deck_saved=SAVED; session=FAKE-CW",
            "Host": "deck.tinyseven.cc:7777",
            "X-Forwarded-Proto": "https",
        },
    )
    assert r.status_code == 200
    assert seen and "deck_session" not in seen[0] and "deck_saved" not in seen[0]
    assert "session=FAKE-CW" in seen[0]
    assert login_calls == []


def test_api_reading_and_inprogress_strip_deck_cookies(monkeypatch):
    u = _admin()
    seen: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("cookie", ""))
        return httpx.Response(200, json={"authenticated": True, "recent": []})

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(main, "make_client", lambda *a, **k: async_client)

    c = _client()
    r = c.get(
        "/api/reading",
        headers={"Cookie": f"deck_session={_session(u)}; deck_saved=SAVED; session=FAKE-CW; x=1"},
    )
    assert r.status_code == 200
    assert len(seen) == 1
    assert "deck_session" not in seen[0] and "deck_saved" not in seen[0]
    assert "session=FAKE-CW" in seen[0] and "x=1" in seen[0]

    seen.clear()

    async def handler2(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("cookie", ""))
        return httpx.Response(200, json={"authenticated": True, "recent": []})

    async_client2 = httpx.AsyncClient(transport=httpx.MockTransport(handler2))
    monkeypatch.setattr(inprogress, "make_client", lambda *a, **k: async_client2)

    rows = asyncio.run(
        inprogress._reading_now("deck_session=x; deck_saved=y; session=FAKE-CW; other=1")
    )
    assert rows == []
    assert len(seen) == 1
    assert "deck_session" not in seen[0] and "deck_saved" not in seen[0]
    assert "session=FAKE-CW" in seen[0] and "other=1" in seen[0]
