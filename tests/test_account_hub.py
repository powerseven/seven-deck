# -*- coding: utf-8 -*-
"""统一账号中心（decisions/0091）：5 行映射、别名、权限、共享、审计、DOM。

全部用假适配器，不打真网；DB/凭据库由 conftest 隔离到临时目录。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from seven_deck import users, vault
from seven_deck.adapters import abs as abs_mod
from seven_deck.adapters import calibre as calibre_mod
from seven_deck.adapters import emby as emby_mod
from seven_deck.adapters.base import AuthError
from seven_deck.api import health as health_api
from seven_deck.config import settings
from seven_deck.main import create_app
from seven_deck.repository import users as user_repo
from seven_deck.services import audit as audit_svc
from seven_deck.services import catalog as catalog_svc


async def fake_emby_auth(st, username, password):
    if password != "pw":
        raise AuthError("Emby 用户名或密码不对")
    return {"token": "etok", "user_id": "e111", "server_id": "srv1"}


async def fake_calibre_auth(st, username, password):
    if password != "pw":
        raise AuthError("Calibre-Web 用户名或密码不对")
    return {"token": "ctok", "user_id": username, "server_id": ""}


async def fake_abs_auth(st, username, password):
    if password != "pw":
        raise AuthError("Audiobookshelf 用户名或密码不对")
    return {"token": "atok", "user_id": "a222", "server_id": ""}


@pytest.fixture()
def env(monkeypatch):
    monkeypatch.setattr(emby_mod, "authenticate", fake_emby_auth)
    monkeypatch.setattr(calibre_mod, "authenticate", fake_calibre_auth)
    monkeypatch.setattr(abs_mod, "authenticate", fake_abs_auth)
    # 所有必需服务都“已配置”，避免账号中心被 unconfigured 干扰。
    for name, value in {
        "emby_url": "http://emby.internal",
        "abs_url": "http://abs.internal",
        "qb_url": "http://qb.internal",
        "mp_url": "http://mp.internal",
        "reader_url": "http://reader.internal",
        "calibre_url": "http://cw.internal",
        "emby_key": "k",
        "abs_key": "k",
        "emby_user": "",
        "emby_public_raw": "https://emby.example",
        "abs_public_raw": "https://abs.example",
        "qb_public_raw": "https://qb.example",
        "mp_public_raw": "https://mp.example",
        "calibre_public_raw": "https://book.example",
        "reader_public_raw": "https://book.example",
        "ting_public": "https://abs.example/ting",
        "pod_public": "https://abs.example/pod",
    }.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    return monkeypatch


@pytest.fixture()
def client():
    users.add_user("hub", "pass123456")  # 第一个账号 = 管理员
    c = TestClient(create_app(mcp_token=""))
    with c:
        assert c.post("/api/login", json={"name": "hub", "password": "pass123456"}).status_code == 200
        yield c


def _uid(name: str = "hub") -> str:
    return users.find_user(name)["id"]


def test_snapshot_has_five_required_rows_without_internal_url(env, client):
    r = client.get("/api/me/bindings")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    keys = [row["key"] for row in body["bindings"][:5]]
    assert keys == ["emby", "abs", "reader", "qbittorrent", "moviepilot"]
    for row in body["bindings"]:
        assert "internal_url" not in row
        for field in (
            "binding_key", "capability", "configured", "status", "status_label",
            "last_verified_at", "last_used_at", "shared", "source", "needs_repair",
            "default_then", "public_url", "related", "valid",
        ):
            assert field in row, (row["key"], field)
    emby = body["bindings"][0]
    assert emby["capability"] == "handoff_only"
    assert emby["status"] == "unbound"
    assert emby["public_url"] == "https://emby.example"
    reader = body["bindings"][2]
    assert reader["binding_key"] == "calibre"
    assert reader["default_then"] == "/reader/"
    assert reader["label"] == "看书（Krea）"
    # 不泄露内网地址/密钥
    raw = r.text
    assert "internal" not in raw
    assert "k" * 2 not in raw


def test_anonymous_and_cross_user_are_denied(env):
    admin = users.add_user("boss", "pass123456", role="admin")
    member = users.add_user("kid", "pass123456", role="member")
    c = TestClient(create_app(mcp_token=""))
    assert c.get("/api/me/bindings").status_code == 401
    with c:
        c.post("/api/login", json={"name": "kid", "password": "pass123456"})
        r = c.get(f"/api/admin/users/{admin['id']}/bindings")
        assert r.status_code == 403
        # 成员只能看到自己：/api/admin/users 只回自己那条
        rows = c.get("/api/admin/users").json()["users"]
        assert [row["name"] for row in rows] == ["kid"]


def test_bind_writes_identity_source_and_verification(env, client):
    uid = _uid()
    r = client.post("/api/me/bindings/emby", json={"username": "hub", "password": "pw"})
    assert r.status_code == 200, r.text
    row = next(x for x in r.json()["bindings"] if x["key"] == "emby")
    assert row["status"] == "bound"
    assert row["source"] == "self"
    assert row["last_verified_at"]
    stored = user_repo.credential(uid, "emby")
    assert stored is not None
    assert stored["remote_id"] == stored["token_user_id"] == "e111"
    assert stored["verify_state"] == "ok"
    assert stored["source"] == "self"
    assert stored["last_used_at"] == ""


def test_wrong_password_does_not_store_or_overwrite(env, client):
    uid = _uid()
    good = client.post("/api/me/bindings/emby", json={"username": "hub", "password": "pw"})
    assert good.status_code == 200
    bad = client.post("/api/me/bindings/emby", json={"username": "hub", "password": "wrong"})
    assert bad.status_code == 401
    assert bad.json()["error"]["code"] == "auth_failed"
    stored = user_repo.credential(uid, "emby")
    assert stored["token_user_id"] == "e111"
    assert vault.get_credential(uid, "emby")["token"] == "etok"


def test_reader_alias_binds_calibre_and_handoff_lands_reader(env, client):
    uid = _uid()
    r = client.post("/api/me/bindings/reader", json={"username": "hub", "password": "pw"})
    assert r.status_code == 200, r.text
    row = next(x for x in r.json()["bindings"] if x["key"] == "reader")
    assert row["binding_key"] == "calibre"
    assert row["bound"] is True
    assert vault.has(uid, "calibre") is True
    handoff = client.post("/api/handoff/reader", json={})
    assert handoff.status_code == 200, handoff.text
    assert handoff.json()["url"].startswith("https://book.example/deck-go?ticket=")


def test_krea_alias_lands_on_reader(env, client):
    """`krea`/`reader` 是同一个书库入口；默认落点必须是 /reader/（P2-1）。"""
    assert client.post("/api/me/bindings/krea", json={"username": "hub", "password": "pw"}).status_code == 200
    assert catalog_svc.default_then("krea") == "/reader/"
    assert catalog_svc.default_then("reader") == "/reader/"
    handoff = client.post("/api/handoff/krea", json={})
    assert handoff.status_code == 200, handoff.text
    assert handoff.json()["url"].startswith("https://book.example/deck-go?ticket=")


def test_reader_handoff_works_with_only_reader_public(env, client, monkeypatch):
    """只配 READER_PUBLIC_URL 时，handoff 与账号中心必须用同一个 book origin（P2-3）。"""
    monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)
    monkeypatch.setattr(settings, "reader_public_raw", "https://book-only.example/reader/", raising=False)
    assert client.post("/api/me/bindings/reader", json={"username": "hub", "password": "pw"}).status_code == 200
    row = next(x for x in client.get("/api/me/bindings").json()["bindings"] if x["key"] == "reader")
    # 两个出口都必须是同一个 origin，不能一个带 /reader/ 一个不带。
    assert row["public_url"] == "https://book-only.example"
    handoff = client.post("/api/handoff/reader", json={})
    assert handoff.status_code == 200, handoff.text
    assert handoff.json()["url"].startswith("https://book-only.example/deck-go?ticket=")


def test_reader_row_opens_with_only_calibre_public(env, client, monkeypatch):
    """反过来只配 CALIBRE_PUBLIC_URL 时，reader 行也不能失去「打开」。"""
    monkeypatch.setattr(settings, "reader_public_raw", "", raising=False)
    monkeypatch.setattr(settings, "calibre_public_raw", "https://book-cw.example", raising=False)
    row = next(x for x in client.get("/api/me/bindings").json()["bindings"] if x["key"] == "reader")
    assert row["public_url"] == "https://book-cw.example"
    assert client.post("/api/me/bindings/reader", json={"username": "hub", "password": "pw"}).status_code == 200
    handoff = client.post("/api/handoff/reader", json={})
    assert handoff.status_code == 200, handoff.text
    assert handoff.json()["url"].startswith("https://book-cw.example/deck-go?ticket=")


def test_health_sso_missing_calibre_url_stops_at_cw_login(env, client, monkeypatch):
    """失败注入：缺 Calibre 地址时 hint 指向 CW 这一跳，且只给键名不下发地址。"""
    assert client.post(
        "/api/me/bindings/reader", json={"username": "hub", "password": "pw"}
    ).status_code == 200
    monkeypatch.setattr(settings, "calibre_url", "", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    r = client.get("/api/health/sso")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert [step["step"] for step in body["steps"]] == [
        "deck 会话", "账号映射（calibre）", "服务端登 Calibre-Web",
    ]
    assert body["steps"][-1]["ok"] is False
    assert "CALIBRE_URL/CW_URL 未配置" in body["steps"][-1]["hint"]
    assert "http://" not in r.text and "cw.internal" not in r.text


def test_health_sso_missing_reader_url_stops_at_reader_reachability(env, client, monkeypatch):
    """失败注入：CW 已通过但缺 READER_URL 时停在「reader 可达」，不再假装下一步。"""
    assert client.post(
        "/api/me/bindings/reader", json={"username": "hub", "password": "pw"}
    ).status_code == 200
    monkeypatch.setattr(settings, "calibre_url", "http://cw.internal", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    monkeypatch.setattr(settings, "reader_url", "", raising=False)

    async def fake_cw(uid: str) -> str:
        return "cw-session-value"

    monkeypatch.setattr(health_api, "_cw_silent_login", fake_cw)
    r = client.get("/api/health/sso")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert [step["step"] for step in body["steps"]] == [
        "deck 会话", "账号映射（calibre）", "服务端登 Calibre-Web", "reader 可达",
    ]
    assert body["steps"][-1]["ok"] is False
    assert "READER_URL/KREA_URL 未配置" in body["steps"][-1]["hint"]
    assert all(step["ok"] for step in body["steps"][:3])
    assert "reader 认这个会话" not in r.text
    assert "http://" not in r.text and "reader.internal" not in r.text


def test_health_sso_four_steps_ok_with_mocked_reader(env, client, monkeypatch):
    """四步全 ok 的 mock 链路：保持响应形状且不下发内网地址/会话值。"""
    assert client.post(
        "/api/me/bindings/reader", json={"username": "hub", "password": "pw"}
    ).status_code == 200
    monkeypatch.setattr(settings, "calibre_url", "http://cw.internal", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    monkeypatch.setattr(settings, "reader_url", "http://reader.internal", raising=False)

    async def fake_cw(uid: str) -> str:
        return "cw-session-value"

    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["cookie"] = request.headers.get("cookie", "")
        return httpx.Response(200, json={"authenticated": True})

    monkeypatch.setattr(health_api, "_cw_silent_login", fake_cw)
    monkeypatch.setattr(
        health_api.http_svc, "make_client",
        lambda *args, **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ),
    )
    r = client.get("/api/health/sso")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert [step["step"] for step in body["steps"]] == [
        "deck 会话", "账号映射（calibre）", "服务端登 Calibre-Web", "reader 认这个会话",
    ]
    assert all(step["ok"] for step in body["steps"])
    assert seen["path"] == "/reader/api/home"
    assert seen["cookie"] == "session=cw-session-value"
    assert "cw-session-value" not in r.text
    assert "http://" not in r.text and "internal" not in r.text


def test_health_sso_reader_exception_keeps_fixed_step_name_and_safe_hint(env, client, monkeypatch):
    """reader 返回 200 非 JSON 时仍固定第四步名，异常类型只进日志（评审 P3-4）。"""
    assert client.post(
        "/api/me/bindings/reader", json={"username": "hub", "password": "pw"}
    ).status_code == 200
    monkeypatch.setattr(settings, "calibre_url", "http://cw.internal", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    monkeypatch.setattr(settings, "reader_url", "http://reader.internal", raising=False)

    async def fake_cw(uid: str) -> str:
        return "cw-session-value"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, text="<html>reader login</html>",
            headers={"content-type": "text/html"},
        )

    monkeypatch.setattr(health_api, "_cw_silent_login", fake_cw)
    monkeypatch.setattr(
        health_api.http_svc, "make_client",
        lambda *args, **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ),
    )
    r = client.get("/api/health/sso")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is False
    assert [step["step"] for step in body["steps"]] == [
        "deck 会话", "账号映射（calibre）", "服务端登 Calibre-Web", "reader 认这个会话",
    ]
    assert all(step["ok"] for step in body["steps"][:3])
    assert body["steps"][-1]["ok"] is False
    assert "reader 不可达或返回异常" in body["steps"][-1]["hint"]
    assert "JSONDecodeError" not in r.text
    assert "http://" not in r.text and "internal" not in r.text
    assert "cw-session-value" not in r.text


def test_admin_binds_on_behalf_with_source_and_audit(env, client):
    member = users.add_user("lily", "pass123456", role="member")
    r = client.post(
        f"/api/admin/users/{member['id']}/bindings/abs",
        json={"username": "lily", "password": "pw"},
    )
    assert r.status_code == 200, r.text
    stored = user_repo.credential(member["id"], "abs")
    assert stored["source"] == "admin"
    # ABS 与 Emby 一样，读进度与换票用同一个上游身份。
    assert stored["remote_id"] == stored["token_user_id"] == "a222"
    # 管理员自己没被顺带绑上
    assert vault.has(_uid(), "abs") is False
    tail = audit_svc.tail(20)
    assert any(row["tool"] == "binding.bind" and row["params"].get("source") == "admin"
               for row in tail)
    dump = json.dumps(tail, ensure_ascii=False)
    assert '"pw"' not in dump and "password" not in dump


def test_unbind_is_idempotent_and_audited(env, client):
    uid = _uid()
    assert client.post("/api/me/bindings/emby", json={"username": "hub", "password": "pw"}).status_code == 200
    first = client.delete("/api/me/bindings/emby")
    assert first.status_code == 200
    assert all(x["key"] != "emby" or not x["bound"] for x in first.json()["bindings"])
    second = client.delete("/api/me/bindings/emby")
    assert second.status_code == 200
    assert vault.has(uid, "emby") is False
    assert any(row["tool"] == "binding.unbind" for row in audit_svc.tail(20))


def test_unbind_stops_old_identity_in_music_and_now(env, client, monkeypatch):
    """解绑后音符/进度不能再按旧上游身份取数（P1-2 的数据面）。"""
    from seven_deck.adapters import emby as emby_mod
    from seven_deck.services import deck as deck_svc

    uid = _uid()
    assert client.post("/api/me/bindings/emby", json={"username": "hub", "password": "pw"}).status_code == 200
    assert client.post("/api/me/bindings/abs", json={"username": "hub", "password": "pw"}).status_code == 200
    stored = user_repo.credential(uid, "emby")
    assert stored is not None
    assert stored["remote_id"] == "e111"

    seen: dict[str, object] = {}

    async def fake_albums(limit, start, sort, user_id):
        seen["music_uid"] = user_id
        return []

    async def fake_now(**kwargs):
        seen["binding"] = kwargs.get("binding")
        return []

    async def fake_user(user_id):
        seen["context_uid"] = user_id
        return {}

    monkeypatch.setattr(settings, "emby_user", "family-default", raising=False)
    # 只 patch 适配器模块：services.music 用 __getattr__ 委托到 emby；
    # 直接 setattr(services.music, ...) 会在 undo 时固化成真实模块属性，
    # 污染后续测试（monkeypatch 会 set 回旧值而不是删除）。
    monkeypatch.setattr(emby_mod, "music_albums", fake_albums)
    monkeypatch.setattr(emby_mod, "music_user", fake_user)
    monkeypatch.setattr(deck_svc, "now_items_cached", fake_now)

    assert client.get("/api/music/albums").status_code == 200
    assert seen["music_uid"] == "e111"
    client.get("/api/now?force=1")
    assert seen["binding"] == {"emby": "e111", "abs": "a222"}

    assert client.delete("/api/me/bindings/emby").status_code == 200
    assert client.delete("/api/me/bindings/abs").status_code == 200
    assert user_repo.credential(uid, "emby") is None
    assert user_repo.credential(uid, "abs") is None
    assert users.binding_of(users.find_user_by_id(uid)) == {}

    # 音乐接口不再拿旧 uid：解绑后回退家庭默认库，且 context 如实标记。
    after = client.get("/api/music/albums")
    assert after.status_code == 200, after.text
    assert seen["music_uid"] == "family-default"
    context = client.get("/api/music/context").json()
    assert context["bound"] is False
    assert context["default_used"] is True
    assert seen["context_uid"] == "family-default"
    client.get("/api/now?force=1")
    assert seen["binding"] == {}


def test_clearing_admin_dropdown_stops_old_music_identity(env, client, monkeypatch):
    """旧下拉清 id 后不得继续用 token_user_id：凭据保留但标记 mismatch（P3-2）。"""
    uid = _uid()
    assert client.post("/api/me/bindings/emby", json={"username": "hub", "password": "pw"}).status_code == 200
    assert user_repo.credential(uid, "emby")["token_user_id"] == "e111"

    monkeypatch.setattr(settings, "emby_user", "family-default", raising=False)
    seen: dict[str, str] = {}

    async def fake_albums(limit, start, sort, user_id):
        seen["music_uid"] = user_id
        return []

    monkeypatch.setattr(emby_mod, "music_albums", fake_albums)

    r = client.patch(f"/api/users/{uid}", json={"bindings": {}})
    assert r.status_code == 200, r.text
    row = user_repo.credential(uid, "emby")
    assert row is not None
    assert row["remote_id"] == ""
    assert row["token_user_id"] == "e111", "凭据/换票身份仍保留，不能静默丢"
    assert row["verify_state"] == "mismatch"

    # 数据面：不能按旧 e111 取数；回退家庭默认库。
    assert client.get("/api/music/albums").status_code == 200
    assert seen["music_uid"] == "family-default"

    emby_row = next(
        row for row in client.get("/api/me/bindings").json()["bindings"]
        if row["key"] == "emby"
    )
    assert emby_row["status"] == "stale"
    assert emby_row["needs_repair"] is True


def test_deck_go_records_last_used(env, client, monkeypatch):
    uid = _uid()
    assert client.post("/api/me/bindings/emby", json={"username": "hub", "password": "pw"}).status_code == 200
    assert user_repo.credential(uid, "emby")["last_used_at"] == ""

    async def ensured(svc, user_id):
        return {"username": "hub", "password": "pw", "token": "etok",
                "token_user_id": "e111", "server_id": "srv1"}

    from seven_deck import vault as vault_mod

    monkeypatch.setattr(vault_mod, "ensure_token", ensured)
    issued = client.post("/api/handoff/emby", json={})
    assert issued.status_code == 200, issued.text
    url = issued.json()["url"]
    page = client.get(url, headers={"Host": "emby.example"})
    assert page.status_code == 200, page.text
    assert "servercredentials3" in page.text
    stored = user_repo.credential(uid, "emby")
    assert stored["last_used_at"]


def test_shared_account_is_computed_not_stored(env, client):
    member = users.add_user("sam", "pass123456", role="member")
    assert client.post("/api/me/bindings/emby", json={"username": "hub", "password": "pw"}).status_code == 200
    # 另一个人也指向同一个上游身份 e111
    assert client.post(
        f"/api/admin/users/{member['id']}/bindings/emby",
        json={"username": "sam", "password": "pw"},
    ).status_code == 200
    rows = client.get("/api/me/bindings").json()["bindings"]
    emby = next(x for x in rows if x["key"] == "emby")
    assert emby["shared"] is True
    assert client.get("/api/me/bindings").json()["bindings"][0]["bound"] is True


def test_capability_matrix_matches_catalog(env, client):
    rows = client.get("/api/me/bindings").json()["bindings"]
    caps = {row["key"]: row["capability"] for row in rows}
    assert caps["emby"] == "handoff_only"
    assert caps["abs"] == caps["reader"] == caps["qbittorrent"] == caps["moviepilot"] == "full"
    apps = client.get("/api/sso-apps").json()["apps"]
    by_key = {a["key"]: a for a in apps}
    assert by_key["emby"]["capability"] == "handoff_only"
    assert by_key["abs"]["capability"] == "full"
    # reader 是 calibre 的展示别名，SSO 清单里仍是 calibre。
    assert "configured" in by_key["calibre"]
    assert by_key["calibre"]["capability"] == "full"


def test_admin_page_has_no_prompt_bind_and_no_duplicate_ids(env, client):
    html = (Path(__file__).resolve().parents[1] / "web" / "admin.html").read_text(encoding="utf-8")
    assert "adminBind(" not in html
    assert "bindform-" in html
    assert "autocomplete=\"new-password\"" in html
    ids = re.findall(r'id="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    # 5 个必需 key 由服务端给；页面不再靠内网地址判断可打开。
    assert "internal_url" not in html
    assert catalog_svc.REQUIRED[0].key == "emby"


def test_restoring_admin_mapping_clears_mismatch(env, client, monkeypatch):
    """管理员把旧下拉映射改回正确值后，状态要立刻恢复，不能还显示需重绑（P3-3）。"""
    uid = _uid()
    assert client.post("/api/me/bindings/emby", json={"username": "hub", "password": "pw"}).status_code == 200
    assert client.patch(f"/api/users/{uid}", json={"bindings": {}}).status_code == 200
    assert user_repo.credential(uid, "emby")["verify_state"] == "mismatch"

    assert client.patch(
        f"/api/users/{uid}", json={"bindings": {"emby": "e111"}}
    ).status_code == 200
    row = user_repo.credential(uid, "emby")
    assert row["remote_id"] == "e111"
    assert row["verify_state"] == ""
    assert row["last_verified_at"]

    emby_row = next(
        row for row in client.get("/api/me/bindings").json()["bindings"]
        if row["key"] == "emby"
    )
    assert emby_row["status"] == "bound"
    assert emby_row["needs_repair"] is False

    monkeypatch.setattr(settings, "emby_user", "family-default", raising=False)
    seen: dict[str, str] = {}

    async def fake_albums(limit, start, sort, user_id):
        seen["music_uid"] = user_id
        return []

    monkeypatch.setattr(emby_mod, "music_albums", fake_albums)
    assert client.get("/api/music/albums").status_code == 200
    assert seen["music_uid"] == "e111"


def test_missing_config_is_key_names_only_and_reader_specific(env, client, monkeypatch):
    """未配置只下发键名，可区分 reader/calibre/公网；绝不下发地址（P1）。"""
    monkeypatch.setattr(settings, "reader_url", "", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    monkeypatch.setattr(settings, "reader_public_raw", "", raising=False)
    monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)
    row = next(x for x in client.get("/api/me/bindings").json()["bindings"] if x["key"] == "reader")
    assert row["configured"] is False
    assert set(row["missing_config"]) >= {"reader_url", "calibre_url"}
    encoded = json.dumps(row)
    assert "internal" not in encoded
    assert "book.example" not in encoded
    assert "http://" not in encoded

    monkeypatch.setattr(settings, "reader_url", "http://reader.internal", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "http://cw.internal", raising=False)
    monkeypatch.setattr(settings, "reader_public_raw", "https://book.example", raising=False)
    row = next(x for x in client.get("/api/me/bindings").json()["bindings"] if x["key"] == "reader")
    assert row["configured"] is True
    assert row["missing_config"] == []
    assert row["public_url"] == "https://book.example"
    assert "http://" not in row["public_url"]
