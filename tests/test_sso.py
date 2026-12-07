# -*- coding: utf-8 -*-
"""跨应用免登录（decisions/0012）：凭据库、票据、绑定/发牌接口、ABS 原生代理。

不打真网：代登录与验 token 全部用假的（monkeypatch 模块级函数），
ABS 代理用 httpx 的 MockTransport。
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from seven_deck import handoff, users, vault
from seven_deck.main import create_app
from seven_deck.adapters import abs as abs_mod
from seven_deck.adapters import calibre as calibre_mod
from seven_deck.adapters import emby as emby_mod


@pytest.fixture(autouse=True)
def no_env_tokens(monkeypatch):
    """测试环境不要把本机 .env 的真密钥播进凭据库。"""
    monkeypatch.setattr(vault.settings, "emby_key", "", raising=False)
    monkeypatch.setattr(vault.settings, "abs_key", "", raising=False)
    monkeypatch.setattr(vault.settings, "emby_user", "", raising=False)
    yield


# ── 凭据库 ──────────────────────────────────────────────────────────────

def test_vault_roundtrip_and_status():
    users.add_user("kiwi", "pass123456")
    uid = users.find_user("kiwi")["id"]
    assert vault.status(uid) == {svc: None for svc in vault.SERVICES}

    vault.set_credential(uid, "emby", "kiwi_emby", "pw-secret-123", "tok3-secret-456", "e111", "srv1")
    got = vault.get_credential(uid, "emby")
    assert got == {
        "username": "kiwi_emby", "password": "pw-secret-123", "token": "tok3-secret-456",
        "refresh": "", "extra": "", "token_user_id": "e111", "server_id": "srv1",
    }
    # extra（decisions/0063 引入的通用字段）能加密往返
    vault.set_credential(uid, "calibre", "kiwi_cw", "pw", "tok", extra='{"id":1,"theme":"dark"}')
    got_cw = vault.get_credential(uid, "calibre")
    assert json.loads(got_cw["extra"])["theme"] == "dark"
    vault.clear(uid, "calibre")
    assert vault.status(uid)["emby"] == {"username": "kiwi_emby"}
    assert vault.has(uid, "emby") is True
    assert vault.username_of(uid, "emby") == "kiwi_emby"
    # 密文不落明文（用足够长的串，避免短串在 base64 里撞上）
    raw = json.dumps(vault._load())
    assert "pw-secret-123" not in raw and "tok3-secret-456" not in raw

    vault.set_credential(uid, "emby", "kiwi_emby", "pw-secret-789", "tok3-secret-789", "e111")
    assert vault.get_credential(uid, "emby")["token"] == "tok3-secret-789"  # 覆盖式更新

    assert vault.clear(uid, "emby") is True
    assert vault.get_credential(uid, "emby") is None
    assert vault.clear(uid, "emby") is False


def test_vault_bad_or_tampered_blob_returns_none():
    users.add_user("kiwi", "pass123456")
    uid = users.find_user("kiwi")["id"]
    vault.set_credential(uid, "abs", "u", "p", "t", "a1")
    data = vault._load()
    data[uid]["abs"]["secret_enc"] = "garbage-not-fernet"
    vault._save(data)
    assert vault.get_credential(uid, "abs") is None

    vault.clear(uid, "abs")
    assert vault.get_credential(uid, "abs") is None
    with pytest.raises(ValueError):
        vault.set_credential(uid, "plex", "u", "p", "t")  # 不认识的应用


def test_seed_from_env_gives_admin_only():
    admin = users.add_user("七七", "pass123456")
    member = users.add_user("kiwi", "pass123456")
    monkeypatch_settings = SimpleNamespace(
        emby_key="adminkey", abs_key="adminjwt", emby_user="e777"
    )
    import seven_deck.vault as v

    original = v.settings
    v.settings = monkeypatch_settings  # type: ignore[assignment]
    try:
        seeded = v.seed_from_env()
        assert set(seeded) == {"emby", "abs"}
        # 再播一遍无害
        assert v.seed_from_env() == []
    finally:
        v.settings = original

    cred = vault.get_credential(admin["id"], "emby")
    assert cred["token"] == "adminkey" and cred["password"] == ""
    assert cred["token_user_id"] == "e777"
    assert vault.has(member["id"], "emby") is False  # 家人不吃管理员的播种
    assert vault.get_credential(admin["id"], "abs")["token"] == "adminjwt"


# ── 票据 ────────────────────────────────────────────────────────────────

def test_check_then_guard():
    """落点白名单只认本应用的前缀（decisions/0083）。

    这条守的是 2026-11-29 修掉的那次退化：`then_prefix="/"` 被当白名单，
    于是 `/api/users`、`//evil.example/x`、`/%2e%2e/...` 都能签成跳转目标。
    """
    assert handoff.check_then("abs", "/audiobookshelf/item/9") == "/audiobookshelf/item/9"
    assert handoff.check_then("abs", "") == "/"
    assert handoff.check_then("abs", "/") == "/"
    assert handoff.check_then("abs", "/item/9") == "/item/9"
    assert handoff.check_then("calibre", "/reader/read/484") == "/reader/read/484"
    assert handoff.check_then("calibre", "/book/44") == "/book/44"
    assert handoff.check_then("emby", "/web/index.html?appstart=item-1_srv") == "/web/index.html?appstart=item-1_srv"
    assert (
        handoff.check_then("emby", "/web/index.html#!/item?id=1&serverId=s")
        == "/web/index.html#!/item?id=1&serverId=s"
    )
    for bad in (
        "https://evil.example/x",
        "//evil.example/x",          # 协议相对 URL：浏览器会当跨站
        "/%2e%2e/api/users",         # 编码穿越
        "/api/users",
        "/etc/passwd",
        "/audiobookshelf_evil",       # 前缀必须按「路径段」比，不能按字符串前缀
        "x" * 300,
    ):
        with pytest.raises(ValueError):
            handoff.check_then("abs", bad)
    with pytest.raises(ValueError):
        handoff.check_then("qb", "/")


def test_ticket_roundtrip_and_replay_and_expiry():
    users.add_user("kiwi", "pass123456")
    uid = users.find_user("kiwi")["id"]
    t = handoff.issue("abs", uid, "/audiobookshelf/item/9", host="deck.tinyseven.cc:7777")
    pay = handoff.consume(t, host="deck.tinyseven.cc:7777")
    assert pay["svc"] == "abs" and pay["uid"] == uid and pay["then"] == "/audiobookshelf/item/9"
    # 2026-11-01 起是**幂等**不是一次性（REUSE_WINDOW=60）：预取/重试/刷新都算同一张票。
    # 2026-11-29 把这条断言改回现状（0083），过期/签名/域名不匹配仍然要拒。
    again = handoff.consume(t, host="deck.tinyseven.cc:7777")
    assert again["jti"] == pay["jti"]
    with pytest.raises(ValueError):
        handoff.consume(t + "x", host="deck.tinyseven.cc:7777")  # 签名毁了

    t2 = handoff.issue("emby", uid, "", host="emby.tinyseven.cc:7777")
    assert handoff.consume(t2, host="emby.tinyseven.cc:7777")["svc"] == "emby"
    # 反代转发的 Host 头可能带不带端口，带不带都认同一张票（0013）
    t2b = handoff.issue("emby", uid, "", host="emby.tinyseven.cc")
    assert handoff.consume(t2b, host="emby.tinyseven.cc:7777")["svc"] == "emby"
    with pytest.raises(ValueError):
        handoff.consume(t2, host="deck.tinyseven.cc:7777")  # 域名对不上

    # 改一个字节露馅
    body, _, _ = t.partition(".")
    forged = body[:-2] + ("A" if body[-1] != "A" else "B") + t.split(".")[1]
    with pytest.raises(ValueError):
        handoff.consume(forged, host="deck.tinyseven.cc:7777")

    # 过期（把时钟拨回去再验）
    t3 = handoff.issue("abs", uid, "")
    real_time = time.time
    try:
        handoff.time.time = lambda: real_time() + 31  # type: ignore[assignment]
        with pytest.raises(ValueError):
            handoff.consume(t3, host="")
    finally:
        handoff.time.time = real_time  # type: ignore[assignment]


# ── 代登录取 token（ensure_token 的静默保鲜） ─────────────────────────────

def test_ensure_token_fresh_token_no_callout():
    users.add_user("kiwi", "pass123456")
    uid = users.find_user("kiwi")["id"]
    vault.set_credential(uid, "emby", "u", "p", "tok", "e1", "srv")

    calls = {"n": 0}
    async def fake_check(st, token, user_id):
        calls["n"] += 1
        return True

    original = emby_mod.check_token
    emby_mod.check_token = fake_check
    try:
        cred = asyncio.run(vault.ensure_token("emby", uid))
    finally:
        emby_mod.check_token = original
    assert cred["token"] == "tok" and calls["n"] == 1


def test_ensure_token_reauths_on_stale():
    users.add_user("kiwi", "pass123456")
    uid = users.find_user("kiwi")["id"]
    vault.set_credential(uid, "abs", "u", "p", "old", "a1")
    vault.update_token(uid, "abs", "old", "a1")

    async def fake_check(st, token):
        return False

    async def fake_auth(st, username, password):
        assert username == "u" and password == "p"
        return {"token": "new", "user_id": "a1"}

    o_check, o_auth = abs_mod.check_token, abs_mod.authenticate
    abs_mod.check_token, abs_mod.authenticate = fake_check, fake_auth
    try:
        cred = asyncio.run(vault.ensure_token("abs", uid))
    finally:
        abs_mod.check_token, abs_mod.authenticate = o_check, o_auth
    assert cred["token"] == "new"
    assert vault.get_credential(uid, "abs")["token"] == "new"
    # 自动重登/身份回填必须留下审计（P2-4/U13），且不含密码。
    from seven_deck.services import audit as audit_svc

    repairs = [x for x in audit_svc.tail(50) if x["tool"] == "binding.repair"]
    assert any(x["params"].get("action") == "identity_backfilled" for x in repairs)
    assert any(x["params"].get("action") == "ensure_token_relogin" for x in repairs)
    dump = str(repairs)
    assert "new" not in dump and "password" not in dump.lower()


def test_ensure_token_no_password_and_dead_token_raises():
    users.add_user("kiwi", "pass123456")
    uid = users.find_user("kiwi")["id"]
    vault.set_credential(uid, "abs", "u", "", "dead", "a1")  # 密钥播种这类：无密码

    async def fake_check(st, token):
        return False

    o_check = abs_mod.check_token
    abs_mod.check_token = fake_check
    try:
        with pytest.raises(vault.VaultError):
            asyncio.run(vault.ensure_token("abs", uid))
    finally:
        abs_mod.check_token = o_check


# ── 绑定与发牌接口 + deck-go 全链路 ──────────────────────────────────────

async def fake_emby_auth(st, username, password):
    assert password == "pw"
    return {"token": "etok", "user_id": "e111", "server_id": "srv1"}


async def fake_abs_auth(st, username, password):
    if password != "pw":
        from seven_deck.adapters.base import AuthError

        raise AuthError("Audiobookshelf 用户名或密码不对")
    return {"token": "atok", "user_id": "a222"}


async def fake_calibre_auth(st, username, password):
    if password != "pw":
        from seven_deck.adapters.base import AuthError

        raise AuthError("Calibre-Web 用户名或密码不对")
    # Calibre-Web 的「令牌」是一份签名 session cookie
    return {"token": "session=eyJjb29raWUi.sig-value", "user_id": username, "server_id": ""}


@pytest.fixture()
def bound_client(monkeypatch):
    """登录好的客户端 + 静音掉真网的代登录；EMBY 公网域固定，方便 domian 断言。"""
    monkeypatch.setattr(emby_mod, "authenticate", fake_emby_auth)
    monkeypatch.setattr(abs_mod, "authenticate", lambda *a, **k: fake_abs_auth(*a, **k))
    monkeypatch.setattr(calibre_mod, "authenticate", lambda *a, **k: fake_calibre_auth(*a, **k))
    monkeypatch.setattr(vault.settings, "emby_public", "https://emby.tinyseven.cc:7777", raising=False)
    # calibre handoff 只认显式公网 raw（评审 P2-2），不再用派生属性 calibre_public。
    monkeypatch.setattr(vault.settings, "reader_public_raw", "", raising=False)
    monkeypatch.setattr(vault.settings, "calibre_public_raw", "https://book.tinyseven.cc:7777", raising=False)
    users.add_user("kiwi", "pass123456")  # 第一个账号=管理员
    client = TestClient(create_app(mcp_token=""))
    with client:
        client.post("/api/login", json={"name": "kiwi", "password": "pass123456"})
        yield client


def test_bind_lifecycle(bound_client):
    c = bound_client
    # 2026-11-29：vault.status() 一直返回 {svc: {"username": …} | None}，
    # 测试却断言成 bool（0083）。这里按真实契约断言——「有没有」看 None / 非 None。
    assert c.get("/api/bind").json()["bind"] == {svc: None for svc in vault.SERVICES}
    assert c.get("/api/me").json()["user"]["vault"] == {svc: None for svc in vault.SERVICES}

    r = c.post("/api/bind/emby", json={"username": "kiwi", "password": "pw"})
    assert r.status_code == 200
    assert r.json()["bind"]["emby"] == {"username": "kiwi"}
    assert c.get("/api/me").json()["user"]["vault"]["emby"] == {"username": "kiwi"}

    bad = c.post("/api/bind/abs", json={"username": "kiwi", "password": "wrong"})
    assert bad.status_code == 401
    assert vault.has(users.find_user("kiwi")["id"], "abs") is False  # 失败不落库

    assert c.delete("/api/bind/emby").json()["bind"]["emby"] is None
    assert c.post("/api/bind/emby", json={"username": "", "password": "p"}).status_code == 400
    assert c.post("/api/bind/plex", json={"username": "x", "password": "p"}).status_code == 404


def test_bind_calibre_and_handoff(bound_client, monkeypatch):
    """Calibre-Web：绑一次 → 换票 → 帮手页把 session cookie 写进本域。"""
    c = bound_client
    uid = users.find_user("kiwi")["id"]

    r = c.post("/api/bind/calibre", json={"username": "kiwi", "password": "pw"})
    assert r.status_code == 200
    assert r.json()["bind"]["calibre"] == {"username": "kiwi"}
    assert c.get("/api/me").json()["user"]["vault"]["calibre"] == {"username": "kiwi"}

    async def ensured(svc, user_id):
        assert svc == "calibre" and user_id == uid
        return {
            "username": "kiwi", "password": "pw", "token": "sess-value",
            "token_user_id": "kiwi", "server_id": "",
        }

    monkeypatch.setattr(vault, "ensure_token", ensured)

    # 目的地：书页 /book/44；越界的路径要拒
    r2 = c.post("/api/handoff/calibre", json={"then": "/book/44"})
    assert r2.status_code == 200
    url = r2.json()["url"]
    assert url.startswith("https://book.tinyseven.cc:7777/deck-go?ticket=")

    page = c.get("/deck-go?ticket=" + url.split("ticket=")[1], headers={"Host": "book.tinyseven.cc:7777"})
    assert page.status_code == 200
    body = page.text
    # Calibre-Web 的会话绑 IP+UA → 必须让浏览器自己登一次（页面带账号密码）
    assert "fetch('/login'" in body
    assert 'username:"kiwi"' in body and 'password:"pw"' in body
    assert 'var then="/book/44"' in body

    # 目的地校验：只许 /book…（和应用根）
    assert handoff.check_then("calibre", "/book/44") == "/book/44"
    assert handoff.check_then("calibre", "/") == "/"
    with pytest.raises(ValueError):
        handoff.check_then("calibre", "/admin")
    bad = c.post("/api/handoff/calibre", json={"then": "/admin"})
    assert bad.status_code == 400


def test_handoff_ticket_flow(bound_client, monkeypatch):
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "abs_public_raw", "https://audiobook.example", raising=False)
    c = bound_client
    uid = users.find_user("kiwi")["id"]
    vault.set_credential(uid, "abs", "kiwi", "pw", "atok", "a222")

    async def ensured(svc, user_id):
        assert svc == "abs" and user_id == uid
        return {"username": "kiwi", "password": "pw", "token": "atok", "token_user_id": "", "server_id": ""}

    monkeypatch.setattr(vault, "ensure_token", ensured)

    # 没绑过的应用直接说不
    r = c.post("/api/handoff/emby", json={})
    assert r.status_code == 400 and r.json()["error"]["code"] == "not_bound"

    r = c.post("/api/handoff/abs", json={"then": "/audiobookshelf/item/9"})
    assert r.status_code == 200
    url = r.json()["url"]
    # 2026-11-03 起 ABS 是独立域（audiobook.tinyseven.cc）；票据的基址读表，不写死 testserver
    from seven_deck import sso
    from seven_deck.services import sso as sso_svc

    assert url.startswith(sso_svc.public_url(sso.get("abs")) + "/deck-go?ticket=")

    page = c.get(url)
    assert page.status_code == 200
    body = page.text
    assert 'var then="/audiobookshelf/item/9"' in body
    assert "localStorage.setItem('token',\"atok\")" in body
    assert "location.replace(then)" in body
    assert "no-store" in page.headers["cache-control"]

    # 幂等（REUSE_WINDOW=60）：预取/重试拿到的同一张票要能继续走完
    again = c.get(url)
    assert again.status_code == 200 and "跳转失败" not in again.text


def test_handoff_refuses_explicit_internal_public_url(bound_client, monkeypatch):
    """公网地址被误填成内网时 handoff 要明确 400，不能把内网 URL 下发（P3-1）。"""
    from seven_deck.config import settings

    c = bound_client
    uid = users.find_user("kiwi")["id"]
    vault.set_credential(uid, "qbittorrent", "kiwi", "pw", "qtok")
    monkeypatch.setattr(settings, "qb_public_raw", "http://192.168.1.9:8085", raising=False)

    r = c.post("/api/handoff/qbittorrent", json={})
    assert r.status_code == 400, r.text
    assert r.json()["error"]["code"] == "not_configured"
    assert "192.168" not in r.text


def test_handoff_emby_helper_writes_credentials_blob(bound_client, monkeypatch):
    c = bound_client
    uid = users.find_user("kiwi")["id"]
    vault.set_credential(uid, "emby", "kiwi", "pw", "etok", "e111", "srv1")

    async def ensured(svc, user_id):
        return {"username": "kiwi", "password": "pw", "token": "etok", "token_user_id": "e111", "server_id": "srv1"}

    monkeypatch.setattr(vault, "ensure_token", ensured)

    url = c.post("/api/handoff/emby", json={"then": "/web/index.html?appstart=item-9_srv1"}).json()["url"]
    host = "emby.tinyseven.cc:7777"  # emby 的票要落在它的域名上
    with c:
        page = c.get("/deck-go?ticket=" + url.split("ticket=")[1],
                     headers={"Host": host} if host else None)
    assert page.status_code == 200
    body = page.text
    assert "servercredentials3" in body and '"srv1"' in body and '"e111"' in body
    assert '"etok"' in body
    # 2026-11-03：字段名是 LastConnectionMode，旧名 ConnectionMode Emby 4.9.3 不认（0083 勘误）
    assert "e.LastConnectionMode=1" in body
    assert "e.ConnectionMode=1" not in body
    assert 'var then="/web/index.html?appstart=item-9_srv1"' in body
    assert "location.replace(then)" in body


def test_deck_go_rejects_stale_and_foreign(bound_client, monkeypatch):
    c = bound_client
    uid = users.find_user("kiwi")["id"]
    vault.set_credential(uid, "abs", "kiwi", "pw", "atok", "a222")

    t = handoff.issue("abs", uid, "", host="testserver")
    # 过期票
    real = time.time
    monkeypatch.setattr(handoff.time, "time", lambda: real() + 31)
    page = c.get("/deck-go?ticket=" + t)
    assert "过期" in page.text or "跳转失败" in page.text
    monkeypatch.setattr(handoff.time, "time", real)


def test_deck_go_unbound_member_explains(bound_client, monkeypatch):
    c = bound_client
    uid = users.find_user("kiwi")["id"]
    vault.clear(uid, "abs")
    t = handoff.issue("abs", uid, "", host="testserver")
    page = c.get("/deck-go?ticket=" + t)
    assert "账号中心" in page.text  # 引导去绑定，而不是崩溃页


# ── ABS 原生代理 ────────────────────────────────────────────────────────

def test_abs_proxy_forwards_paths_and_body(bound_client, monkeypatch):
    seen = {}

    async def stream_body():
        yield json.dumps({"ok": True, "path_seen": True}).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["method"] = request.method
        seen["body"] = request.content
        # 内容按流给：代理是流式转发的，全量构造的响应过不了 aiter_raw
        return httpx.Response(200, content=stream_body(), headers={"content-type": "application/json"})

    import seven_deck.proxy as proxy

    monkeypatch.setattr(proxy, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))

    r = bound_client.get("/audiobookshelf/api/libraries")
    assert r.status_code == 200
    assert seen["method"] == "GET"
    assert "/audiobookshelf/api/libraries" in seen["url"] and "http://testserver" not in seen["url"]

    r2 = bound_client.post("/audiobookshelf/api/progress", json={"ct": 30})
    assert r2.status_code == 200 and seen["method"] == "POST"


def test_abs_proxy_serves_socket_io_polling(bound_client, monkeypatch):
    """socket.io 的轮询模式是普通 HTTP，必须被接走（WebSocket 的升级另走 forward_ws）。"""

    async def sio_body():
        yield b'0{"sid":"x"}'

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sio_body(), headers={"content-type": "text/plain"})

    import seven_deck.proxy as proxy

    monkeypatch.setattr(proxy, "_client", httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    r = bound_client.get("/audiobookshelf/socket.io/", params={"EIO": "4", "transport": "polling"})
    assert r.status_code == 200


def test_abs_proxy_down_serves_502_not_crash(bound_client, monkeypatch):
    import seven_deck.proxy as proxy

    def boom_factory():
        return httpx.AsyncClient(transport=httpx.MockTransport(
            lambda req: (_ for _ in ()).throw(httpx.ConnectError("nope"))))

    monkeypatch.setattr(proxy, "shared_client", boom_factory)
    r = bound_client.get("/audiobookshelf/api/libraries")
    assert r.status_code == 502  # 一个服务挂了不能拖垮整页（AGENTS 硬规则 3）


# ── 真的 abs.authenticate（decisions/0053）────────────────────────────────
#
# 上面那些 ensure_token 测试都把 `abs_mod.authenticate` 换成了替身，所以真函数
# 一次也没跑过——而它从头就是坏的：`abs.py` 忘了导入 `WriteError` / `AuthError`，
# 五条错误路径全部抛 `NameError: name 'WriteError' is not defined`。
# 这一节用 MockTransport 跑真函数，钉住「错误分类还在、话是人话」。


def _abs_st(url="https://abs.test"):
    return SimpleNamespace(abs_url=url, abs_key="", verify_tls=False)


def _patch_abs(monkeypatch, handler):
    monkeypatch.setattr(
        abs_mod, "make_client",
        lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def test_abs_authenticate_unconfigured_says_human_thing(monkeypatch):
    from seven_deck.adapters.base import WriteError

    with pytest.raises(WriteError) as ei:
        asyncio.run(abs_mod.authenticate(_abs_st(url=""), "u", "p"))
    assert "未配置 ABS_URL" in str(ei.value)
    # 用户看到的必须是这句，不是「name 'WriteError' is not defined」
    assert "not defined" not in str(ei.value)


def test_abs_authenticate_bad_password_is_autherror(monkeypatch):
    """密码不对要说「密码不对」——它是 AuthError，不是 WriteError。

    vault.ensure_token 靠这个分类决定是叫人重新绑定还是当网络抖动放过；
    抛成 NameError 就等于把分类抹平，页面只会说「应用那边暂时联系不上」。
    """
    from seven_deck.adapters.base import AuthError

    _patch_abs(monkeypatch, lambda req: httpx.Response(401, text="Unauthorized"))
    with pytest.raises(AuthError) as ei:
        asyncio.run(abs_mod.authenticate(_abs_st(), "u", "wrong"))
    assert "用户名或密码不对" in str(ei.value)


def test_abs_authenticate_connect_failure_is_writeerror(monkeypatch):
    from seven_deck.adapters.base import WriteError

    def boom(req):
        raise httpx.ConnectError("no route")

    _patch_abs(monkeypatch, boom)
    with pytest.raises(WriteError) as ei:
        asyncio.run(abs_mod.authenticate(_abs_st(), "u", "p"))
    assert "连不上 Audiobookshelf" in str(ei.value)


def test_abs_authenticate_http_500_is_writeerror(monkeypatch):
    from seven_deck.adapters.base import WriteError

    _patch_abs(monkeypatch, lambda req: httpx.Response(500, text="boom"))
    with pytest.raises(WriteError) as ei:
        asyncio.run(abs_mod.authenticate(_abs_st(), "u", "p"))
    assert "HTTP 500" in str(ei.value)


def test_abs_authenticate_non_json_is_writeerror(monkeypatch):
    from seven_deck.adapters.base import WriteError

    _patch_abs(monkeypatch, lambda req: httpx.Response(200, text="<html>not json</html>"))
    with pytest.raises(WriteError) as ei:
        asyncio.run(abs_mod.authenticate(_abs_st(), "u", "p"))
    assert "不是 JSON" in str(ei.value)


def test_abs_authenticate_missing_token_is_writeerror(monkeypatch):
    from seven_deck.adapters.base import WriteError

    _patch_abs(monkeypatch, lambda req: httpx.Response(200, json={"user": {"id": "a1"}}))
    with pytest.raises(WriteError) as ei:
        asyncio.run(abs_mod.authenticate(_abs_st(), "u", "p"))
    assert "没有令牌" in str(ei.value)


def test_abs_authenticate_success_and_legacy_fallback(monkeypatch):
    """老版根路径 404 时退到 /auth/login；成功就给 token 与 user_id。"""
    seen = []

    def handler(req):
        seen.append(req.url.path)
        if req.url.path == "/login":
            return httpx.Response(404, text="")
        return httpx.Response(200, json={"token": "jwt-1", "user": {"id": "a1"}})

    _patch_abs(monkeypatch, handler)
    out = asyncio.run(abs_mod.authenticate(_abs_st(), "u", "p"))
    assert out == {"token": "jwt-1", "user_id": "a1", "server_id": ""}
    assert seen == ["/login", "/auth/login"]


def test_abs_authenticate_new_path_directly(monkeypatch):
    _patch_abs(monkeypatch, lambda req: httpx.Response(
        200, json={"accessToken": "jwt-2", "user": {"id": "a2"}}))
    out = asyncio.run(abs_mod.authenticate(_abs_st(), "u", "p"))
    assert out["token"] == "jwt-2" and out["user_id"] == "a2"
