"""个人书架 HTTP 契约与隔离（decisions/0099）。"""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient

from seven_deck import db, users
from seven_deck.main import create_app
from seven_deck.models import CatalogRecord
from seven_deck.repository import media_catalog as repo
from seven_deck.services import media_catalog as catalog_svc

NOW = "2026-12-09T10:00:00+08:00"


def _seed_users_and_books() -> None:
    users.add_user("alice", "pass123456")
    users.add_user("bob", "pass123456")
    with db.write_tx() as con:
        for book_id, title in (("484", "三体"), ("485", "球状闪电")):
            repo.upsert_record(
                con,
                CatalogRecord(
                    source="calibre", source_item_id=book_id, kind="book",
                    title=title, year=2008,
                    cover_url=f"https://book.example/cover/{book_id}",
                    contributors=({"role": "author", "name": "刘慈欣"},),
                ),
                NOW,
            )
        repo.upsert_record(
            con,
            CatalogRecord(source="emby", source_item_id="m1", kind="movie", title="肖申克的救赎"),
            NOW,
        )
        repo.write_sync_state(
            con, "calibre", now=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ok=True, counts={},
        )


def _client(name: str = "alice") -> TestClient:
    c = TestClient(create_app(mcp_token=""))
    c.__enter__()
    r = c.post("/api/login", json={"name": name, "password": "pass123456"})
    assert r.status_code == 200, r.text
    return c


def _close(c: TestClient) -> None:
    c.__exit__(None, None, None)


def test_all_bookshelf_routes_are_anonymous_401():
    _seed_users_and_books()
    c = TestClient(create_app(mcp_token=""))
    cases = [
        ("GET", "/api/bookshelf", None),
        ("GET", "/api/bookshelf/candidates", None),
        ("GET", "/api/bookshelf/calibre:book:484", None),
        ("POST", "/api/bookshelf", {"catalog_id": "calibre:book:484"}),
        ("PATCH", "/api/bookshelf/calibre:book:484", {"note": "x"}),
        ("DELETE", "/api/bookshelf/calibre:book:484", None),
    ]
    for method, path, body in cases:
        r = c.request(method, path, json=body)
        assert r.status_code == 401, (method, path, r.text)
        assert r.json()["error"]["code"] == "unauthorized", (method, path, r.json())
        assert "request_id" in r.json()


def test_crud_response_shape_and_status():
    _seed_users_and_books()
    c = _client()
    try:
        assert c.get("/api/bookshelf").json() == {"ok": True, "count": 0, "items": []}
        made = c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484"})
        assert made.status_code == 200, made.text
        item = made.json()["item"]
        assert item["catalog_id"] == "calibre:book:484"
        assert item["title"] == "三体"
        assert item["author"] == "刘慈欣"
        assert item["status"] == "wishlist"
        assert item["reader_then"] in ("/reader/", "/reader/read/484")
        assert "source_item_id" not in item and "user_id" not in item

        listed = c.get("/api/bookshelf").json()
        assert listed["count"] == 1 and listed["items"][0]["catalog_id"] == "calibre:book:484"

        patched = c.patch(
            "/api/bookshelf/calibre:book:484",
            json={"status": "in_progress", "progress_percent": 42,
                  "progress_text": "第 3 章", "note": "读到红岸基地"},
        )
        assert patched.status_code == 200, patched.text
        body = patched.json()["item"]
        assert body["status"] == "in_progress"
        assert body["progress_percent"] == 42
        assert body["progress_text"] == "第 3 章"
        assert body["note"] == "读到红岸基地"
        assert body["last_read_at"]

        detail = c.get("/api/bookshelf/calibre:book:484").json()["item"]
        assert detail["note"] == "读到红岸基地"

        cleared = c.patch("/api/bookshelf/calibre:book:484", json={"note": None}).json()["item"]
        assert cleared["note"] == ""

        removed = c.delete("/api/bookshelf/calibre:book:484")
        assert removed.status_code == 200 and removed.json() == {"ok": True, "removed": True}
        assert c.get("/api/bookshelf").json()["count"] == 0
        again = c.delete("/api/bookshelf/calibre:book:484")
        assert again.status_code == 200 and again.json()["removed"] is False
    finally:
        _close(c)


def test_legacy_none_row_is_404_and_readd_merges_legacy_note():
    """0098 MCP 的 none 行不对外；重新加入时旧备注不能丢（P2-1/P2-2）。"""
    _seed_users_and_books()
    uid = users.find_user("alice")["id"]
    with db.write_tx() as con:
        repo.shelf_upsert(con, uid, "calibre:book:484", "none", "", NOW)
        repo.note_upsert(con, uid, "calibre:book:484", "MCP 旧备注", NOW)
    c = _client()
    try:
        assert c.get("/api/bookshelf/calibre:book:484").status_code == 404
        assert c.get("/api/bookshelf").json()["count"] == 0
        made = c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484"})
        assert made.status_code == 200, made.text
        item = made.json()["item"]
        assert item["status"] == "wishlist"
        assert item["note"] == "MCP 旧备注"
        # 幂等：再次 POST 不覆盖已加入的记录。
        again = c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484", "note": "新"})
        assert again.json()["item"]["note"] == "MCP 旧备注"
    finally:
        _close(c)


def test_mcp_remove_then_http_readd_keeps_latest_shelf_note():
    """MCP 移出后 HTTP 重新加入，较新的 shelf.note 不能被旧 legacy 备注覆盖。"""
    _seed_users_and_books()
    uid = users.find_user("alice")["id"]
    with db.write_tx() as con:
        repo.note_upsert(con, uid, "calibre:book:484", "最初的 MCP 备注", NOW)
    c = _client()
    try:
        first = c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484"})
        assert first.status_code == 200, first.text
        assert first.json()["item"]["note"] == "最初的 MCP 备注"
        patched = c.patch(
            "/api/bookshelf/calibre:book:484", json={"note": "用户最新备注"}
        )
        assert patched.status_code == 200, patched.text
        catalog_svc.update_my_shelf(
            uid, "calibre:book:484", "none", "用户最新备注"
        )
        assert c.get("/api/bookshelf").json()["count"] == 0
        readd = c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484"})
        assert readd.status_code == 200, readd.text
        assert readd.json()["item"]["note"] == "用户最新备注"
        # 再次 POST 仍是幂等，不反向覆盖。
        again = c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484"})
        assert again.json()["item"]["note"] == "用户最新备注"
    finally:
        _close(c)


def test_invalid_inputs_are_400_and_do_not_partially_write():
    _seed_users_and_books()
    c = _client()
    try:
        assert c.post("/api/bookshelf", json={"catalog_id": "bad"}).status_code == 400
        assert c.post("/api/bookshelf", json={"catalog_id": "emby:movie:m1"}).status_code == 400
        assert c.post("/api/bookshelf", json={"catalog_id": "calibre:book:none"}).status_code == 404
        assert c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484", "status": "none"}).status_code == 400
        c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484", "note": "原文"})
        for value in (-1, 101, "abc", 1.5, True):
            r = c.patch("/api/bookshelf/calibre:book:484", json={"progress_percent": value})
            assert r.status_code == 400, (value, r.text)
            assert r.json()["error"]["code"] == "bad_request"
        assert c.patch(
            "/api/bookshelf/calibre:book:484", json={"progress_text": "x" * 121}
        ).status_code == 400
        assert c.patch(
            "/api/bookshelf/calibre:book:484", json={"note": "x" * 2001}
        ).status_code == 400
        item = c.get("/api/bookshelf/calibre:book:484").json()["item"]
        assert item["note"] == "原文" and item["progress_percent"] is None
    finally:
        _close(c)


def test_empty_or_invalid_status_filter_is_400():
    """显式 `?status=` 不是省略，不能静默返回全部（评审 P3-2）。"""
    _seed_users_and_books()
    c = _client()
    try:
        for query in ("status=", "status=none", "status=bogus"):
            r = c.get(f"/api/bookshelf?{query}")
            assert r.status_code == 400, (query, r.text)
            assert r.json()["error"]["code"] == "bad_request"
        assert c.get("/api/bookshelf?status=finished").status_code == 200
    finally:
        _close(c)


def test_tenant_isolation_and_admin_only_sees_self():
    _seed_users_and_books()
    a = _client("alice")
    b = _client("bob")
    try:
        assert a.post(
            "/api/bookshelf",
            json={"catalog_id": "calibre:book:484", "note": "A 的备注", "user_id": "bob"},
        ).status_code == 200
        assert b.get("/api/bookshelf").json()["count"] == 0
        assert b.get("/api/bookshelf/calibre:book:484").status_code == 404
        assert b.patch(
            "/api/bookshelf/calibre:book:484", json={"note": "偷看"}
        ).status_code == 404
        assert b.delete("/api/bookshelf/calibre:book:484").status_code == 403
        assert a.get("/api/bookshelf").json()["items"][0]["note"] == "A 的备注"
    finally:
        _close(a)
        _close(b)


def test_candidates_search_and_filters():
    _seed_users_and_books()
    c = _client()
    try:
        c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484"})
        got = c.get("/api/bookshelf/candidates?q=刘慈欣&limit=12").json()
        assert got["ok"] is True
        assert {row["title"] for row in got["items"]} == {"三体", "球状闪电"}
        assert got["freshness"] == "cached"
        assert {row["catalog_id"]: row["in_shelf"] for row in got["items"]}["calibre:book:484"] is True
        assert c.get("/api/bookshelf/candidates?limit=0").status_code == 400
        assert c.get("/api/bookshelf/candidates?offset=-1").status_code == 400
        assert c.get("/api/bookshelf/candidates?q=" + "x" * 101).status_code == 400
    finally:
        _close(c)


def test_csrf_is_still_enforced_for_writes():
    _seed_users_and_books()
    c = _client()
    try:
        del c.headers["origin"]
        r = c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484"})
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "csrf_rejected"
    finally:
        _close(c)


def test_database_catalog_is_not_modified_by_shelf_crud():
    _seed_users_and_books()
    c = _client()
    try:
        with db.read_conn() as con:
            before = con.execute(
                "SELECT catalog_id, title, status FROM catalog_items ORDER BY catalog_id"
            ).fetchall()
        c.post("/api/bookshelf", json={"catalog_id": "calibre:book:484"})
        c.patch("/api/bookshelf/calibre:book:484", json={"note": "x"})
        c.delete("/api/bookshelf/calibre:book:484")
        with db.read_conn() as con:
            after = con.execute(
                "SELECT catalog_id, title, status FROM catalog_items ORDER BY catalog_id"
            ).fetchall()
        assert [tuple(r) for r in before] == [tuple(r) for r in after]
    finally:
        _close(c)
