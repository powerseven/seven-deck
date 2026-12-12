"""真实本地 Calibre-Web HTTP 替身：302 + Set-Cookie 的绑定/验证路径（评审 P1-1/P1-2）。

以前绑定相关用例全部 monkeypatch `calibre.authenticate`/`check_session`，
`741 passed` 仍然漏掉了「POST /login 返回 302、Set-Cookie 在 302 上」以及
「失效会话 GET / → 302 /login」这两条真实行为。这里用标准库
`http.server` 起一个本地替身，不打真网、不依赖 NAS。
"""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient

from seven_deck import users, vault
from seven_deck.adapters import calibre
from seven_deck.adapters.base import AuthError
from seven_deck.config import settings
from seven_deck.main import create_app
from seven_deck.repository import users as user_repo

USER = "tinyseven"
PASSWORD = "pw"
VALID_SESSION = "good"


class _CWHandler(BaseHTTPRequestHandler):
    """Calibre-Web 的最小替身，只实现本需求依赖的三条行为。"""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # noqa: D401 - 静音测试输出
        pass

    def _send(self, code: int, body: str = "", headers: list[tuple[str, str]] | None = None):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers or []:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def _session(self) -> str:
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "session":
                return value
        return ""

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 约定
        if self.path.startswith("/login"):
            # 登录页种一个匿名 session；真实 CW 的 Domain 常导致 cookiejar 丢它。
            self._send(
                200,
                '<form method="post" action="/login">'
                '<input type="password" name="password">'
                '<input type="hidden" name="csrf_token" value="tok"></form>',
                [("Set-Cookie", "session=anon; Path=/")],
            )
            return
        if self.path == "/":
            if self._session() == VALID_SESSION:
                self._send(200, '<a href="/logout">tinyseven</a>')
            else:
                # 失效/缺失会话：302 到 /login（spec/recon/calibre.md:147）
                self._send(302, "", [("Location", "/login")])
            return
        self._send(404, "not found")

    def do_POST(self):  # noqa: N802
        if not self.path.startswith("/login"):
            self._send(404, "not found")
            return
        length = int(self.headers.get("Content-Length", "0"))
        form = parse_qs(self.rfile.read(length).decode("utf-8"))
        username = (form.get("username") or [""])[0]
        password = (form.get("password") or [""])[0]
        csrf = (form.get("csrf_token") or [""])[0]
        if (username, password, csrf) != (USER, PASSWORD, "tok"):
            # 真实 CW 密码错回 401（spec/recon/calibre.md:145）
            self._send(401, '<input type="password" name="password">')
            return
        # 成功：302 到 /，会话 cookie 只在 302 响应头上
        self._send(
            302,
            "",
            [("Location", "/"), ("Set-Cookie", f"session={VALID_SESSION}; Path=/")],
        )


@pytest.fixture()
def cw_stub():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _CWHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class _StubSettings:
    verify_tls = True

    def __init__(self, url: str) -> None:
        self.calibre_url = url


def test_authenticate_reads_session_cookie_from_302(cw_stub):
    info = asyncio.run(calibre.authenticate(_StubSettings(cw_stub), USER, PASSWORD))
    assert info["token"] == VALID_SESSION
    assert info["user_id"] == USER


def test_authenticate_wrong_password_is_auth_error(cw_stub):
    with pytest.raises(AuthError):
        asyncio.run(calibre.authenticate(_StubSettings(cw_stub), USER, "wrong"))


def test_check_session_rejects_302_to_login(cw_stub):
    st = _StubSettings(cw_stub)
    assert asyncio.run(calibre.check_session(st, VALID_SESSION)) is True
    assert asyncio.run(calibre.check_session(st, "invalid")) is False
    assert asyncio.run(calibre.check_session(st, "")) is False


@pytest.fixture()
def real_calibre_settings(monkeypatch, cw_stub):
    """让绑定/验证接口走本地 HTTP 替身，而不是 monkeypatch 适配器函数。"""
    for name, value in {
        "calibre_url": cw_stub,
        "cw_url": "",
        "reader_url": "http://reader.internal",
        "reader_public_raw": "https://book.example",
        "calibre_public_raw": "",
    }.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    return cw_stub


def test_rebind_reader_through_real_302_and_verify(real_calibre_settings):
    """R1 核心：真实 302 下能落库并写 last_verified_at，失效 token 不再假阳性。"""
    users.add_user(USER, "pass123456")
    client = TestClient(create_app(mcp_token=""))
    client.headers.update({"Origin": "http://testserver"})
    with client:
        assert client.post(
            "/api/login", json={"name": USER, "password": "pass123456"}
        ).status_code == 200

        bound = client.post(
            "/api/me/bindings/reader", json={"username": USER, "password": PASSWORD}
        )
        assert bound.status_code == 200, bound.text
        assert bound.json()["ok"] is True

        uid = users.find_user(USER)["id"]
        stored = vault.get_credential(uid, "calibre")
        assert stored is not None
        assert stored["token"] == VALID_SESSION
        assert user_repo.credential(uid, "calibre")["last_verified_at"]

        # AC-05：先绑对再绑错，旧 token 与 last_verified_at 都不能被覆盖。
        good_token = vault.get_credential(uid, "calibre")["token"]
        good_verified = user_repo.credential(uid, "calibre")["last_verified_at"]
        bad = client.post(
            "/api/me/bindings/reader", json={"username": USER, "password": "wrong"}
        )
        assert bad.status_code == 401, bad.text
        assert bad.json()["error"]["code"] == "auth_failed"
        assert vault.get_credential(uid, "calibre")["token"] == good_token
        assert user_repo.credential(uid, "calibre")["last_verified_at"] == good_verified

        rows = client.get("/api/me/bindings").json()["bindings"]
        reader = next(row for row in rows if row["key"] == "reader")
        assert reader["status"] == "bound"
        assert reader["last_verified_at"]

        # 旧入口 /api/bind/calibre 走同一条 authenticate，真实 302 下也必须成功。
        legacy = client.post(
            "/api/bind/calibre", json={"username": USER, "password": PASSWORD}
        )
        assert legacy.status_code == 200, legacy.text

        # 同一条真实 check_session 路径复查一次：有效会话 → bound
        checked = client.get("/api/me/bindings/check?svc=reader")
        assert checked.status_code == 200, checked.text
        row = checked.json()["bindings"][0]
        assert row["key"] == "reader"
        assert row["status"] == "bound"
        assert row["valid"] is True

        # 模拟历史失效 token + 失效密码：必须变 stale，不能显示已绑定。
        vault.set_credential(
            uid,
            "calibre",
            USER,
            "wrong",
            token="invalid",
            token_user_id=USER,
            server_id="",
            source="self",
        )
        stale = client.get("/api/me/bindings/check?svc=reader")
        assert stale.status_code == 200, stale.text
        row = stale.json()["bindings"][0]
        assert row["status"] == "stale", row
        assert row["valid"] is False
        assert user_repo.credential(uid, "calibre")["verify_state"] == "auth_failed"
        assert vault.get_credential(uid, "calibre")["token"] == "invalid"


def test_rebind_reader_wrong_password_is_401(real_calibre_settings):
    users.add_user(USER, "pass123456")
    client = TestClient(create_app(mcp_token=""))
    client.headers.update({"Origin": "http://testserver"})
    with client:
        assert client.post(
            "/api/login", json={"name": USER, "password": "pass123456"}
        ).status_code == 200
        r = client.post(
            "/api/me/bindings/reader", json={"username": USER, "password": "wrong"}
        )
        assert r.status_code == 401, r.text
        assert r.json()["error"]["code"] == "auth_failed"
        assert vault.get_credential(users.find_user(USER)["id"], "calibre") is None


def test_handoff_reader_uses_book_origin(real_calibre_settings):
    """绑定成功后 handoff 必须落 book 域并默认 then=/reader/。"""
    users.add_user(USER, "pass123456")
    client = TestClient(create_app(mcp_token=""))
    client.headers.update({"Origin": "http://testserver"})
    with client:
        assert client.post(
            "/api/login", json={"name": USER, "password": "pass123456"}
        ).status_code == 200
        assert client.post(
            "/api/me/bindings/reader", json={"username": USER, "password": PASSWORD}
        ).status_code == 200

        r = client.post("/api/handoff/reader", json={})
        assert r.status_code == 200, r.text
        url = r.json()["url"]
        assert url.startswith("https://book.example/deck-go?ticket=")
