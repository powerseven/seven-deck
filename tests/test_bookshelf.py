"""个人书架 API：按人隔离、幂等、降级、不写 Calibre。"""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient

from seven_deck import db, users
from seven_deck.main import create_app


def _cookie(user: dict) -> str:
    return users.make_session(user["id"], users.session_epoch(user))


def _client(user: dict) -> TestClient:
    c = TestClient(create_app(mcp_token=""))
    c.headers.update(
        {
            "Cookie": f"deck_session={_cookie(user)}",
            "Origin": "http://testserver",
        }
    )
    return c


def _member(name: str) -> dict:
    return users.add_user(name, "pass123456", role="member")


def _rows(uid: str) -> int:
    with db.read_conn() as con:
        return int(
            con.execute(
                "select count(*) from bookshelf_items where user_id=?", (uid,)
            ).fetchone()[0]
        )


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_empty_shelf_and_add_is_idempotent(calibre_metadata, book_public):
    alice = _member("shelf-alice")
    c = _client(alice)

    empty = c.get("/api/bookshelf")
    assert empty.status_code == 200
    assert empty.json()["items"] == [] and empty.json()["total"] == 0

    first = c.post("/api/bookshelf", json={"book_id": "44"})
    assert first.status_code == 200, first.text
    item = first.json()["item"]
    assert item["title"] == "三体全集"
    assert item["author"] == "刘慈欣"
    assert item["read_then"] == "/reader/read/44"
    assert item["read_url"] == "https://book.example/reader/read/44"
    assert item["cover_url"].endswith("/reader/cover/44")
    assert item["available"] is True
    assert item["record"] is None

    again = c.post("/api/bookshelf", json={"book_id": "44"})
    assert again.status_code == 200
    assert again.json()["item"]["book_id"] == "44"
    assert _rows(alice["id"]) == 1


def test_candidates_search_and_on_shelf(calibre_metadata, book_public):
    alice = _member("shelf-cand")
    c = _client(alice)
    c.post("/api/bookshelf", json={"book_id": "45"})

    r = c.get("/api/bookshelf/candidates", params={"q": "系统"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1
    row = body["items"][0]
    assert row["book_id"] == "45"
    assert row["on_shelf"] is True
    assert row["author"] == "德内拉·梅多斯"


def test_invalid_book_ids_and_missing_book(calibre_metadata, book_public):
    alice = _member("shelf-bad")
    c = _client(alice)
    for bad in ("../x", "0", "abc", "1" * 13, ""):
        r = c.post("/api/bookshelf", json={"book_id": bad})
        assert r.status_code == 400, (bad, r.status_code, r.text)

    missing = c.post("/api/bookshelf", json={"book_id": "999"})
    assert missing.status_code == 404


def test_cross_user_isolation(calibre_metadata, book_public):
    alice = _member("shelf-owner")
    bob = _member("shelf-other")
    ca, cb = _client(alice), _client(bob)
    ca.post("/api/bookshelf", json={"book_id": "44"})

    assert cb.get("/api/bookshelf").json()["total"] == 0
    assert cb.delete("/api/bookshelf/44").status_code == 404
    assert ca.get("/api/bookshelf").json()["total"] == 1
    assert ca.delete("/api/bookshelf/44").status_code == 200
    assert ca.delete("/api/bookshelf/44").status_code == 404


def test_unauthenticated_requests_are_401(calibre_metadata):
    c = TestClient(create_app(mcp_token=""))
    assert c.get("/api/bookshelf").status_code == 401
    assert c.post("/api/bookshelf", json={"book_id": "44"}).status_code == 401
    assert c.get("/api/bookshelf/candidates").status_code == 401
    assert c.delete("/api/bookshelf/44").status_code == 401
    assert c.get("/api/reading-records").status_code == 401


def test_library_unavailable_degrades_list_but_not_add(
    calibre_metadata, book_public, monkeypatch, tmp_path
):
    alice = _member("shelf-degrade")
    c = _client(alice)
    c.post("/api/bookshelf", json={"book_id": "44"})

    monkeypatch.setattr(
        "seven_deck.core.config.settings.calibre_metadata_db",
        str(tmp_path / "gone" / "metadata.db"),
    )

    listed = c.get("/api/bookshelf")
    assert listed.status_code == 200
    body = listed.json()
    assert body["degraded"] is True
    assert body["items"][0]["title"] == "三体全集"
    assert body["items"][0]["available"] is None

    add = c.post("/api/bookshelf", json={"book_id": "45"})
    assert add.status_code == 502
    cand = c.get("/api/bookshelf/candidates", params={"q": "三体"})
    assert cand.status_code == 502

    # 移出仍可用（不依赖书库）
    assert c.delete("/api/bookshelf/44").status_code == 200


def test_shelf_never_writes_calibre(calibre_metadata, book_public):
    before = _sha(calibre_metadata)
    alice = _member("shelf-readonly")
    c = _client(alice)
    c.post("/api/bookshelf", json={"book_id": "44"})
    c.get("/api/bookshelf")
    c.get("/api/bookshelf/candidates", params={"q": ""})
    c.delete("/api/bookshelf/44")
    assert _sha(calibre_metadata) == before


def test_shelf_page_has_no_public_link_without_explicit_origin(
    calibre_metadata, monkeypatch
):
    from seven_deck.core.config import settings

    monkeypatch.setattr(settings, "reader_public_raw", "")
    monkeypatch.setattr(settings, "calibre_public_raw", "")
    alice = _member("shelf-nopublic")
    c = _client(alice)
    item = c.post("/api/bookshelf", json={"book_id": "44"}).json()["item"]
    assert item["read_url"] == ""
    assert item["cover_url"] == ""
    assert item["read_then"] == "/reader/read/44"


def test_book_deleted_from_library_keeps_row_and_disables_reading(
    calibre_metadata, book_public
):
    import sqlite3

    alice = _member("shelf-deleted")
    c = _client(alice)
    c.post("/api/bookshelf", json={"book_id": "44"})

    con = sqlite3.connect(str(calibre_metadata))
    try:
        con.execute("delete from books where id=44")
        con.commit()
    finally:
        con.close()

    body = c.get("/api/bookshelf").json()
    assert body["degraded"] is False
    item = body["items"][0]
    assert item["available"] is False
    assert item["title"] == "三体全集"  # 用加入时快照兜底
    assert c.delete("/api/bookshelf/44").status_code == 200


def test_shelf_paging_boundaries_return_400_not_500(calibre_metadata, book_public):
    """书架列表：超大 offset/非法 limit 一律 400，边界值 200（P2-2）。"""
    alice = _member("shelf-page")
    c = _client(alice)

    huge = "9" * 5000
    for params in (
        {"offset": "9223372036854775808"},
        {"offset": huge},
        {"offset": "9" * 4301},
        {"offset": "-1"},
        {"offset": "abc"},
        {"offset": "1000001"},
        {"offset": "1.0"},
        {"offset": "+1"},
        {"limit": huge},
        {"limit": "9" * 4301},
        {"limit": "0"},
        {"limit": "101"},
        {"limit": "abc"},
    ):
        r = c.get("/api/bookshelf", params=params)
        assert r.status_code == 400, (params, r.status_code, r.text)
        assert r.json()["error"]["code"] == "bad_request", params

    assert c.get("/api/bookshelf", params={"offset": "0"}).status_code == 200
    assert c.get("/api/bookshelf", params={"offset": "1000000"}).status_code == 200
    assert c.get("/api/bookshelf", params={"limit": "100"}).status_code == 200


def test_candidates_paging_and_query_boundaries(calibre_metadata, book_public):
    """候选列表：分页 400；NUL/C0/超长搜索词 400，不得返回整库（P2-2/P3-1）。"""
    alice = _member("shelf-cand-bounds")
    c = _client(alice)

    huge = "9" * 5000
    for params in (
        {"offset": "9223372036854775808"},
        {"offset": huge},
        {"offset": "9" * 4301},
        {"offset": "1000001"},
        {"offset": "-1"},
        {"offset": "abc"},
        {"limit": huge},
        {"limit": "9" * 4301},
        {"limit": "0"},
        {"limit": "51"},
        {"limit": "abc"},
    ):
        r = c.get("/api/bookshelf/candidates", params=params)
        assert r.status_code == 400, (params, r.status_code, r.text)
        assert r.json()["error"]["code"] == "bad_request", params

    for q in ("\x00", "\x01", "\x7f", "a" * 201):
        r = c.get("/api/bookshelf/candidates", params={"q": q})
        assert r.status_code == 400, (repr(q), r.status_code, r.text)
        assert r.json()["error"]["code"] == "bad_request", repr(q)

    ok = c.get("/api/bookshelf/candidates", params={"q": "", "offset": "1000000"})
    assert ok.status_code == 200
    assert ok.json()["items"] == []
    assert c.get("/api/bookshelf/candidates", params={"limit": "50"}).status_code == 200


def test_huge_json_integer_returns_400_not_500(calibre_metadata, book_public):
    """超大 JSON 整数字面量在解析层就 400，不落库、不 500（评审 P2-1）。"""
    alice = _member("shelf-huge-json")
    c = _client(alice)
    huge = "9" * 5000

    for raw in (
        f'{{"book_id": {huge}}}',
        f'{{"book_id": "44", "extra": {huge}}}',
    ):
        r = c.post(
            "/api/bookshelf",
            content=raw,
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 400, (r.status_code, r.text)
        assert r.json()["error"]["code"] == "bad_request"
        assert "internal_error" not in r.text and "Traceback" not in r.text

    assert _rows(alice["id"]) == 0
