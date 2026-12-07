"""P0（decisions/0085）：公开面收敛、/dl 鉴权与清理、发布权限、body 上限。"""

from __future__ import annotations

import os
import time
from fastapi.testclient import TestClient

from seven_deck import downloads, pages, publish_tokens, users
from seven_deck.config import ROOT
from seven_deck.main import create_app


def _client() -> TestClient:
    return TestClient(create_app(mcp_token=""))


def _admin_client() -> TestClient:
    users.add_user("seven", "pass123456", role="admin")
    c = _client()
    assert c.post("/api/login", json={"name": "seven", "password": "pass123456"}).status_code == 200
    return c


def _member_client(admin: TestClient) -> TestClient:
    r = admin.post("/api/users", json={"name": "kiwi", "password": "pass123456"})
    assert r.status_code == 200, r.text
    c = _client()
    assert c.post("/api/login", json={"name": "kiwi", "password": "pass123456"}).status_code == 200
    return c


def test_openapi_requires_writable_login_and_docs_are_closed():
    c = _client()
    anon = c.get("/openapi.json")
    assert anon.status_code == 401
    assert anon.json()["error"]["code"] == "unauthorized"
    assert c.get("/docs").status_code == 404
    assert c.get("/redoc").status_code == 404
    admin = _admin_client()
    schema = admin.get("/openapi.json")
    assert schema.status_code == 200
    assert schema.headers.get("cache-control") == "no-store"
    assert "BookmarkCreate" in schema.json()["components"]["schemas"]


def test_health_services_requires_login_and_health_stays_minimal():
    c = _client()
    assert c.get("/api/health/services").status_code == 401

    admin = _admin_client()
    r = admin.get("/api/health/services")
    assert r.status_code == 200
    body = r.json()
    assert set(body) >= {"ok", "up"}
    assert r.headers.get("cache-control") == "no-store"

    member = _member_client(admin)
    assert member.get("/api/health/services").status_code == 200

    pub = _client().get("/api/health")
    assert pub.status_code == 200
    payload = pub.json()
    assert payload["ok"] is True
    assert "up" not in payload
    assert "paths" not in payload

    who = _client().get("/api/whoami")
    assert who.status_code == 200
    assert who.headers.get("x-user") == ""
    assert who.json()["user"] == ""


def test_dl_auth_and_cleanup(tmp_path):
    c = _client()
    assert c.get("/api/dl-auth").status_code == 401
    assert c.get("/api/dl/auth").status_code in (401, 404)

    old = tmp_path / "old.wav"
    new = tmp_path / "new.wav"
    sub = tmp_path / "subdir"
    sub.mkdir()
    nested = sub / "nested.wav"
    outside = tmp_path.parent / "outside.wav"
    for p in (old, new, nested, outside):
        p.write_bytes(b"x")
    now = time.time()
    old_time = now - 10 * 86400
    os.utime(old, (old_time, old_time))
    os.utime(nested, (old_time, old_time))
    os.utime(outside, (old_time, old_time))

    symlink = tmp_path / "link.wav"
    try:
        symlink.symlink_to(outside)
    except OSError:
        symlink = None

    removed = downloads.cleanup(tmp_path, ttl_days=7, now=now)
    assert removed == ["old.wav"]
    assert not old.exists() and new.exists()
    assert sub.is_dir() and nested.exists()
    assert outside.exists()
    if symlink is not None:
        assert symlink.is_symlink()
    assert downloads.cleanup(tmp_path, ttl_days=7, now=now) == []
    assert downloads.cleanup(tmp_path, ttl_days=0, now=now) == []
    assert downloads.cleanup(tmp_path / "missing", ttl_days=7, now=now) == []


def test_published_page_has_noindex_and_sandbox_csp():
    pages.publish("sec-pub", "<div>hi</div>", title="t", public=True)
    r = _client().get("/pub/sec-pub/")
    assert r.status_code == 200
    assert "noindex" in r.headers["x-robots-tag"]
    assert r.headers["content-security-policy"].startswith("sandbox")


def test_public_publish_requires_admin_and_does_not_write():
    admin = _admin_client()
    member = _member_client(admin)

    before = pages.list_pages()
    r = member.post("/api/pages", json={
        "title": "m", "slug": "member-public", "html": "<div>x</div>", "public": True})
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "forbidden"
    assert pages.get_page("member-public") is None
    assert pages.list_pages() == before

    # 私有页成员仍可发
    r2 = member.post("/api/pages", json={
        "title": "m", "slug": "member-private", "html": "<div>x</div>", "public": False})
    assert r2.status_code == 200

    # 管理员可以发公开
    r3 = admin.post("/api/pages", json={
        "title": "a", "slug": "admin-public", "html": "<div>x</div>", "public": True})
    assert r3.status_code == 200

    # 发布专用令牌不是管理员，public=true 403
    token = publish_tokens.create("t")["token"]
    r4 = _client().post(
        "/api/publish",
        json={"title": "p", "slug": "token-public", "html": "<div>x</div>", "public": True},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert r4.status_code == 403
    assert pages.get_page("token-public") is None


def test_body_limit_non_media_and_publish_exception():
    admin = _admin_client()
    big = b"x" * (2 * 1024 * 1024)
    r = admin.post("/api/bookmarks", content=big,
                   headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"

    # /api/publish 上限 3 MiB：2 MiB 不该被 deck 413（业务解析失败可以）
    r2 = admin.post("/api/publish", content=big,
                    headers={"Content-Type": "application/json"})
    assert r2.status_code != 413

    # chunked（没有 Content-Length）也不能绕过 413
    def _chunks():
        for _ in range(3):
            yield b"x" * (1024 * 1024)

    r_chunked = admin.post("/api/bookmarks", content=_chunks(),
                           headers={"Content-Type": "application/json"})
    assert r_chunked.status_code == 413

    # /audiobookshelf 不设 deck 层上限：未登录先 401，而不是 413
    small_client = _client()
    r3 = small_client.post("/audiobookshelf/api/progress", content=big,
                           headers={"Content-Type": "application/octet-stream"})
    assert r3.status_code == 401


def test_nginx_dl_and_deck_go_guards_are_present():
    """无法在本沙箱起 nginx；至少把配置契约钉住，真实生效留验收节点。"""
    text = (ROOT / "infra/web-front/nginx.conf").read_text(encoding="utf-8")
    assert "autoindex on" not in text
    assert "autoindex off" in text
    assert "auth_request /_dl_auth;" in text
    assert "proxy_pass http://192.168.31.231:9100/api/dl-auth;" in text
    assert 'X-Robots-Tag "noindex, nofollow"' in text
    assert text.count("client_max_body_size 1m;") >= 13  # 13 个 /deck-go + /dl


def test_reader_ting_pod_have_deck_back_entry():
    """reader/ting/pod 外壳必须有「回七小站」入口；真实生效留人工验收（P2-2）。"""
    text = (ROOT / "infra/web-front/nginx.conf").read_text(encoding="utf-8")
    js = (ROOT / "infra/web-front/static/deck-back.js").read_text(encoding="utf-8")
    injection = "sub_filter '</body>' '<script src=\"/deck-back.js\" defer></script></body>';"
    # reader + ting + pod 各一处，缺任何一处都会让一个入口没有返回链接。
    assert text.count(injection) == 3
    assert text.count("location = /deck-back.js {") == 2  # book 域 + audiobook 域
    for loc in ("location /reader/ {", "location /ting/ {", "location /pod/ {"):
        block = text[text.index(loc):]
        assert injection in block, loc
        assert 'proxy_set_header Accept-Encoding "";' in block, loc
    assert "回七小站" in js
    assert "position:fixed" in js
    # 返回目标不再写死 deck 域名：可用 window.SEVEN_DECK_HOME 覆盖，默认从
    # 当前主机把首段换成 deck.*（评审 P3-2）。
    assert "deck.tinyseven.cc" not in js
    assert "SEVEN_DECK_HOME" in js
    assert "deck.' + parts.slice(1)" in js


def test_dl_ttl_zero_means_disabled(monkeypatch):
    from seven_deck.config import Settings

    monkeypatch.setattr("seven_deck.config.load_env", lambda *a, **k: None)
    monkeypatch.setenv("DECK_DL_TTL_DAYS", "0")
    assert Settings().dl_ttl_days == 0
    monkeypatch.setenv("DECK_DL_TTL_DAYS", "-1")
    assert Settings().dl_ttl_days == -1
