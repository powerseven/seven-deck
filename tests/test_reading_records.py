"""阅读记录/备注：CRUD、校验、隔离、生命周期与隐私。"""

from __future__ import annotations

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


def _count(uid: str) -> int:
    with db.read_conn() as con:
        return int(
            con.execute(
                "select count(*) from reading_records where user_id=?", (uid,)
            ).fetchone()[0]
        )


def test_upsert_list_get_delete(calibre_metadata, book_public):
    alice = _member("rec-alice")
    c = _client(alice)

    saved = c.put("/api/reading-records/44", json={"progress": 42, "note": "读到第二章"})
    assert saved.status_code == 200, saved.text
    rec = saved.json()["record"]
    assert rec["progress"] == 42 and rec["note"] == "读到第二章"
    assert rec["title"] == "三体全集"

    again = c.put("/api/reading-records/44", json={"progress": 60, "note": "再看一章"})
    assert again.status_code == 200
    assert again.json()["record"]["created_at"] == rec["created_at"]
    assert again.json()["record"]["updated_at"] >= rec["updated_at"]
    assert _count(alice["id"]) == 1

    one = c.get("/api/reading-records/44")
    assert one.status_code == 200
    assert one.json()["record"]["progress"] == 60

    listed = c.get("/api/reading-records")
    assert listed.status_code == 200
    assert listed.json()["total"] == 1
    assert listed.json()["items"][0]["book_id"] == "44"

    assert c.delete("/api/reading-records/44").status_code == 200
    assert c.get("/api/reading-records/44").status_code == 404
    assert c.delete("/api/reading-records/44").status_code == 404


def test_record_validation(calibre_metadata, book_public):
    alice = _member("rec-bad")
    c = _client(alice)

    # 类型错误走 422，不能被宽松转换后写进库
    for bad in ({"progress": "42"}, {"progress": 42.5}, {"progress": True}, {"note": 12}):
        r = c.put("/api/reading-records/44", json=bad)
        assert r.status_code == 422, (bad, r.status_code, r.text)

    # 值域错误由服务层返回 400
    for bad in ({"progress": -1}, {"progress": 101}, {"progress": 0, "note": "x" * 2001}):
        r = c.put("/api/reading-records/44", json=bad)
        assert r.status_code == 400, (bad, r.status_code, r.text)

    for bad in ("0", "abc", "1" * 13):
        r = c.put(f"/api/reading-records/{bad}", json={"progress": 1})
        assert r.status_code == 400, (bad, r.status_code, r.text)

    from seven_deck.services import bookshelf as bookshelf_svc

    assert bookshelf_svc.book_id_of(" 44 ") == "44"
    for bad in ("../x", "1/../../etc", "0", "abc", "1" * 13):
        try:
            bookshelf_svc.book_id_of(bad)
        except bookshelf_svc.BadRequest:
            continue
        raise AssertionError(f"书号应被拒绝：{bad!r}")

    assert c.get("/api/reading-records").json()["total"] == 0


def test_missing_progress_put_does_not_clear_existing_record(calibre_metadata, book_public):
    """PUT 是整体覆盖：缺 progress 必须 422，不能静默把已有进度/备注清空（P2-3）。

    注意：这是合法 JSON 对象但缺字段；原始空 body 会在 JSON 解析阶段返回 400，
    见下一条用例（评审 P3-1）。
    """
    alice = _member("rec-no-clear")
    c = _client(alice)
    c.put("/api/reading-records/44", json={"progress": 42, "note": "hello"})

    empty = c.put("/api/reading-records/44", json={})
    assert empty.status_code == 422, empty.text
    note_only = c.put("/api/reading-records/44", json={"note": "只带备注"})
    assert note_only.status_code == 422, note_only.text

    still = c.get("/api/reading-records/44").json()["record"]
    assert still["progress"] == 42
    assert still["note"] == "hello"


def test_no_body_put_returns_400_and_keeps_record(calibre_metadata, book_public):
    """无 body / 非法 JSON 是 400，不是 422；同样不得清空已有记录（评审 P3-1）。"""
    alice = _member("rec-no-body")
    c = _client(alice)
    c.put("/api/reading-records/44", json={"progress": 42, "note": "keep"})

    no_body = c.put("/api/reading-records/44")
    assert no_body.status_code == 400, no_body.text
    assert no_body.json()["error"]["code"] == "bad_request"

    broken = c.put(
        "/api/reading-records/44",
        content="{",
        headers={"Content-Type": "application/json"},
    )
    assert broken.status_code == 400, broken.text
    assert broken.json()["error"]["code"] == "bad_request"

    still = c.get("/api/reading-records/44").json()["record"]
    assert still["progress"] == 42
    assert still["note"] == "keep"


def test_nan_and_infinity_progress_are_rejected(calibre_metadata, book_public):
    """JSON 里的 NaN/Infinity 不能被宽松转成 int 落库（AC-22）。"""
    alice = _member("rec-nan")
    c = _client(alice)
    for raw in ('{"progress": NaN}', '{"progress": Infinity}', '{"progress": -Infinity}'):
        r = c.put(
            "/api/reading-records/44",
            content=raw,
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 422, (raw, r.status_code, r.text)
    assert c.get("/api/reading-records/44").status_code == 404


def test_records_are_isolated_per_user(calibre_metadata, book_public):
    alice = _member("rec-owner")
    bob = _member("rec-other")
    ca, cb = _client(alice), _client(bob)
    ca.put("/api/reading-records/44", json={"progress": 42, "note": "alice 的备注"})

    assert cb.get("/api/reading-records/44").status_code == 404
    assert cb.delete("/api/reading-records/44").status_code == 404
    assert cb.get("/api/reading-records").json()["total"] == 0

    cb.put("/api/reading-records/44", json={"progress": 7, "note": "bob"})
    assert ca.get("/api/reading-records/44").json()["record"]["note"] == "alice 的备注"
    assert cb.get("/api/reading-records/44").json()["record"]["note"] == "bob"


def test_record_and_shelf_lifecycles_are_independent(calibre_metadata, book_public):
    alice = _member("rec-life")
    c = _client(alice)
    c.post("/api/bookshelf", json={"book_id": "44"})
    c.put("/api/reading-records/44", json={"progress": 42, "note": "keep"})

    assert c.delete("/api/reading-records/44").status_code == 200
    shelf = c.get("/api/bookshelf").json()
    assert shelf["total"] == 1
    assert shelf["items"][0]["record"] is None

    c.put("/api/reading-records/44", json={"progress": 50})
    assert c.delete("/api/bookshelf/44").status_code == 200
    assert c.get("/api/reading-records/44").status_code == 200


def test_record_sort_by_title(calibre_metadata, book_public):
    alice = _member("rec-sort")
    c = _client(alice)
    c.put("/api/reading-records/45", json={"progress": 1, "note": "系统"})
    c.put("/api/reading-records/44", json={"progress": 2, "note": "三体"})
    titles = [x["title"] for x in c.get("/api/reading-records?sort=title").json()["items"]]
    assert titles == sorted(titles)


def test_note_never_enters_audit(calibre_metadata, book_public):
    alice = _member("rec-audit")
    c = _client(alice)
    secret = "私人备注-不要进审计"
    c.put("/api/reading-records/44", json={"progress": 42, "note": secret})
    with db.read_conn() as con:
        rows = con.execute(
            "select tool, params_json, result_json from audit where tool=?",
            ("reading.record.save",),
        ).fetchall()
    assert rows
    for row in rows:
        assert secret not in row["params_json"]
        assert secret not in row["result_json"]


def test_note_is_returned_as_text_and_escaped_by_frontend(calibre_metadata, book_public):
    alice = _member("rec-xss")
    c = _client(alice)
    payload = "<script>alert(1)</script>"
    rec = c.put(
        "/api/reading-records/44", json={"progress": 1, "note": payload}
    ).json()["record"]
    assert rec["note"] == payload

    from pathlib import Path

    js = (Path(__file__).resolve().parents[1] / "web" / "js" / "bookshelf.js").read_text(
        encoding="utf-8"
    )
    # 备注必须走 esc()/textContent，不许 innerHTML 直接吃用户文本
    assert "${esc(rec.note)}" in js
    assert "innerHTML = note" not in js


def test_records_paging_boundaries_return_400_not_500(calibre_metadata, book_public):
    """记录列表：超大 offset/非法 limit 一律 400，sort=title 也先校验（P2-2）。"""
    alice = _member("rec-page")
    c = _client(alice)

    huge = "9" * 5000
    for params in (
        {"offset": "9223372036854775808"},
        {"offset": huge},
        {"offset": "9" * 4301},
        {"offset": "-1"},
        {"offset": "abc"},
        {"offset": "1000001"},
        {"limit": huge},
        {"limit": "9" * 4301},
        {"limit": "0"},
        {"limit": "101"},
        {"limit": "abc"},
        {"offset": "9223372036854775808", "sort": "title"},
    ):
        r = c.get("/api/reading-records", params=params)
        assert r.status_code == 400, (params, r.status_code, r.text)
        assert r.json()["error"]["code"] == "bad_request", params

    assert c.get("/api/reading-records", params={"offset": "1000000"}).status_code == 200
    assert c.get("/api/reading-records", params={"limit": "100"}).status_code == 200


def test_note_rejects_nul_and_lone_surrogate_without_overwriting(calibre_metadata, book_public):
    """备注非法 400，旧记录 progress/note 不变；合法中文/emoji/换行原样读回（P3-2）。"""
    alice = _member("rec-unicode")
    c = _client(alice)
    c.put("/api/reading-records/44", json={"progress": 42, "note": "旧备注"})

    import json

    for note in ("\ud800", "\udfff", "\x00", "a\x00b"):
        # httpx 的 json= 会按 UTF-8 直编码；孤立代理项先用 ensure_ascii 转义，
        # 才能真实测到服务端对 JSON 转义串的处理（评审 P3-2 的复现路径）。
        r = c.put(
            "/api/reading-records/44",
            content=json.dumps({"progress": 1, "note": note}, ensure_ascii=True),
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 400, (repr(note), r.status_code, r.text)
        assert r.json()["error"]["code"] == "bad_request"

    still = c.get("/api/reading-records/44").json()["record"]
    assert still["progress"] == 42
    assert still["note"] == "旧备注"

    good = "中文 😀 第二行\n第三行"
    saved = c.put("/api/reading-records/44", json={"progress": 55, "note": good})
    assert saved.status_code == 200, saved.text
    assert saved.json()["record"]["note"] == good
    assert c.get("/api/reading-records/44").json()["record"]["note"] == good


def test_huge_json_integer_progress_returns_400_not_500(calibre_metadata, book_public):
    """超大 JSON 整数进度在解析层就 400，旧记录不变、不 500（评审 P2-1）。"""
    alice = _member("rec-huge-json")
    c = _client(alice)
    c.put("/api/reading-records/44", json={"progress": 42, "note": "keep"})
    huge = "9" * 5000

    for raw in (
        f'{{"progress": {huge}}}',
        f'{{"progress": 1, "extra": {huge}}}',
    ):
        r = c.put(
            "/api/reading-records/44",
            content=raw,
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 400, (r.status_code, r.text)
        assert r.json()["error"]["code"] == "bad_request"
        assert "internal_error" not in r.text and "Traceback" not in r.text

    still = c.get("/api/reading-records/44").json()["record"]
    assert still["progress"] == 42
    assert still["note"] == "keep"
