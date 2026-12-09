"""个人书架 / 阅读记录服务层（decisions/0099）。"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from seven_deck import db, users
from seven_deck.models import CatalogRecord
from seven_deck.repository import media_catalog as repo
from seven_deck.services import bookshelf as svc
from seven_deck.services import media_catalog as catalog_svc

NOW = "2026-12-09T10:00:00+08:00"


def _seed() -> tuple[str, str]:
    alice = users.add_user("alice", "password123")
    bob = users.add_user("bob", "password123")
    with db.write_tx() as con:
        for book_id, title, author in (
            ("484", "三体", "刘慈欣"),
            ("485", "球状闪电", "刘慈欣"),
            ("486", "银河帝国", "阿西莫夫"),
        ):
            repo.upsert_record(
                con,
                CatalogRecord(
                    source="calibre",
                    source_item_id=book_id,
                    kind="book",
                    title=title,
                    year=2008,
                    cover_url=f"https://book.example/cover/{book_id}",
                    contributors=({"role": "author", "name": author},),
                ),
                NOW,
            )
        repo.upsert_record(
            con,
            CatalogRecord(
                source="emby", source_item_id="m1", kind="movie", title="肖申克的救赎",
            ),
            NOW,
        )
        repo.write_sync_state(
            con,
            "calibre",
            now=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ok=True,
            counts={"books": 3},
        )
    return alice["id"], bob["id"]


def test_empty_shelf_and_add_idempotent():
    a, _ = _seed()
    assert svc.list_shelf(a)["count"] == 0
    first = svc.add_book(a, "calibre:book:484")["item"]
    assert first["title"] == "三体"
    assert first["author"] == "刘慈欣"
    assert first["status"] == "wishlist"
    assert first["progress_percent"] is None
    assert first["added_at"]
    again = svc.add_book(a, "calibre:book:484", status="finished", progress_percent=100)
    assert again["item"]["status"] == "wishlist"
    assert again["item"]["progress_percent"] is None
    assert svc.list_shelf(a)["count"] == 1


def test_patch_progress_note_timestamps_and_idempotence(monkeypatch):
    a, _ = _seed()
    svc.add_book(a, "calibre:book:484")
    ticks = iter(
        [
            "2026-12-09T10:01:00+08:00",
            "2026-12-09T10:01:30+08:00",
            "2026-12-09T10:02:00+08:00",
        ]
    )
    monkeypatch.setattr(svc, "_now", lambda: next(ticks))
    got = svc.patch_book(
        a, "calibre:book:484", status="in_progress", progress_percent=42,
        progress_text="第 3 章", note="读到红岸基地",
    )["item"]
    assert got["status"] == "in_progress"
    assert got["progress_percent"] == 42
    assert got["progress_text"] == "第 3 章"
    assert got["note"] == "读到红岸基地"
    assert got["last_read_at"] == "2026-12-09T10:01:00+08:00"
    first_updated = got["updated_at"]
    same = svc.patch_book(
        a, "calibre:book:484", status="in_progress", progress_percent=42,
        progress_text="第 3 章", note="读到红岸基地",
    )["item"]
    assert same["updated_at"] == first_updated
    assert same["last_read_at"] == "2026-12-09T10:01:00+08:00"
    note_only = svc.patch_book(a, "calibre:book:484", note="")["item"]
    assert note_only["note"] == ""
    assert note_only["last_read_at"] == "2026-12-09T10:01:00+08:00"
    assert note_only["updated_at"] == "2026-12-09T10:02:00+08:00"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"progress_percent": -1},
        {"progress_percent": 101},
        {"progress_percent": "abc"},
        {"progress_percent": 1.5},
        {"progress_percent": True},
        {"progress_text": "x" * 121},
        {"note": "x" * 2001},
        {"status": "none"},
    ],
)
def test_patch_validation_does_not_partially_write(kwargs):
    a, _ = _seed()
    svc.add_book(a, "calibre:book:484", status="in_progress", progress_percent=10, note="原文")
    with pytest.raises(svc.BookShelfError) as got:
        svc.patch_book(a, "calibre:book:484", **kwargs)
    assert got.value.status == 400
    item = svc.get_book(a, "calibre:book:484")["item"]
    assert item["status"] == "in_progress"
    assert item["progress_percent"] == 10
    assert item["note"] == "原文"


@pytest.mark.parametrize("catalog_id", ["emby:movie:m1", "calibre:book:none", "bad"])
def test_add_rejects_non_calibre_missing_or_bad_id(catalog_id):
    a, _ = _seed()
    with pytest.raises(svc.BookShelfError) as got:
        svc.add_book(a, catalog_id)
    assert got.value.status == (400 if catalog_id in {"emby:movie:m1", "bad"} else 404)


def test_shelf_is_per_user_and_cross_user_cannot_write():
    a, b = _seed()
    svc.add_book(a, "calibre:book:484", note="A 的私人备注")
    assert svc.list_shelf(b)["count"] == 0
    with pytest.raises(svc.BookShelfError) as got:
        svc.get_book(b, "calibre:book:484")
    assert got.value.status == 404
    with pytest.raises(svc.BookShelfError) as got:
        svc.patch_book(b, "calibre:book:484", note="偷看")
    assert got.value.status == 404
    with pytest.raises(svc.BookShelfError) as got:
        svc.remove_book(b, "calibre:book:484")
    assert got.value.status == 403
    assert svc.get_book(a, "calibre:book:484")["item"]["note"] == "A 的私人备注"


def test_remove_is_idempotent_and_keeps_catalog_rows():
    a, _ = _seed()
    svc.add_book(a, "calibre:book:484")
    assert svc.remove_book(a, "calibre:book:484")["removed"] is True
    assert svc.remove_book(a, "calibre:book:484")["removed"] is False
    with db.read_conn() as con:
        assert repo.get_item(con, "calibre:book:484") is not None
    from seven_deck import audit

    rows = [
        row for row in audit.tail(50)
        if row["tool"] == "bookshelf.remove"
        and row["params"].get("catalog_id") == "calibre:book:484"
    ]
    assert [row["result"].get("removed") for row in rows] == [True, False]


def test_detail_and_patch_hide_legacy_none_row():
    """0098 MCP 的 status='none' 是「已移出」，不能当成正常书架条目返回。"""
    a, _ = _seed()
    with db.write_tx() as con:
        repo.shelf_upsert(
            con, a, "calibre:book:484", "none", "已移出的旧备注", NOW
        )
    with pytest.raises(svc.BookShelfError) as got:
        svc.get_book(a, "calibre:book:484")
    assert got.value.status == 404
    with pytest.raises(svc.BookShelfError) as patched:
        svc.patch_book(a, "calibre:book:484", note="试图改已移出的行")
    assert patched.value.status == 404
    assert svc.list_shelf(a)["count"] == 0


def test_readd_none_row_merges_legacy_notes_table_note():
    a, _ = _seed()
    with db.write_tx() as con:
        repo.shelf_upsert(con, a, "calibre:book:484", "none", "", NOW)
        repo.note_upsert(con, a, "calibre:book:484", "MCP legacy 备注", NOW)
    item = svc.add_book(a, "calibre:book:484")["item"]
    assert item["status"] == "wishlist"
    assert item["note"] == "MCP legacy 备注"


def test_readd_none_row_keeps_shelf_note_without_legacy_table():
    a, _ = _seed()
    with db.write_tx() as con:
        repo.shelf_upsert(
            con, a, "calibre:book:484", "none", "旧书架行上的备注", NOW
        )
    item = svc.add_book(a, "calibre:book:484")["item"]
    assert item["note"] == "旧书架行上的备注"


def test_readd_none_row_explicit_note_wins_over_legacy():
    a, _ = _seed()
    with db.write_tx() as con:
        repo.shelf_upsert(con, a, "calibre:book:484", "none", "", NOW)
        repo.note_upsert(con, a, "calibre:book:484", "旧 MCP 备注", NOW)
    item = svc.add_book(a, "calibre:book:484", note="本次备注")["item"]
    assert item["note"] == "本次备注"


def test_readd_none_row_prefers_nonempty_shelf_note_over_legacy_table():
    """两者都非空时，较新的 shelf.note 不能被较旧的 legacy 备注覆盖（评审 P2-1）。"""
    a, _ = _seed()
    with db.write_tx() as con:
        repo.shelf_upsert(
            con, a, "calibre:book:484", "none", "用户后来写的新备注", NOW
        )
        repo.note_upsert(con, a, "calibre:book:484", "较旧的 MCP 备注", NOW)
    item = svc.add_book(a, "calibre:book:484")["item"]
    assert item["note"] == "用户后来写的新备注"


def test_mcp_remove_then_readd_keeps_latest_shelf_note():
    """完整链路：HTTP 写新备注 → MCP 移出 → 首页重新加入，不能回退旧备注。"""
    a, _ = _seed()
    with db.write_tx() as con:
        repo.note_upsert(con, a, "calibre:book:484", "最初的 MCP 备注", NOW)
    svc.add_book(a, "calibre:book:484")
    svc.patch_book(a, "calibre:book:484", note="用户最新备注")
    catalog_svc.update_my_shelf(a, "calibre:book:484", "none", "用户最新备注")
    assert svc.list_shelf(a)["count"] == 0
    item = svc.add_book(a, "calibre:book:484")["item"]
    assert item["note"] == "用户最新备注"


def test_delete_user_cascades_shelf_and_notes_without_touching_catalog():
    """删用户时两张个人表由 FK 级联清理，catalog_items 必须保留（评审 P3-1）。"""
    _, b = _seed()
    svc.add_book(b, "calibre:book:484", note="B 的书架备注")
    with db.write_tx() as con:
        repo.note_upsert(con, b, "calibre:book:485", "B 的旧 MCP 备注", NOW)
    assert users.delete_user(b) is True
    with db.read_conn() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_user_shelf WHERE user_id=?", (b,)
        ).fetchone()[0] == 0
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_user_notes WHERE user_id=?", (b,)
        ).fetchone()[0] == 0
        assert repo.get_item(con, "calibre:book:484") is not None
        assert repo.get_item(con, "calibre:book:485") is not None


def test_candidates_search_author_paging_and_in_shelf():
    a, _ = _seed()
    svc.add_book(a, "calibre:book:484")
    first = svc.candidates(a, "", 0, 2)
    assert first["total"] == 3
    assert first["count"] == 2
    assert first["has_more"] is True
    assert first["freshness"] == "cached"
    assert first["hint"] == ""
    by_author = svc.candidates(a, "刘慈欣", 0, 10)
    assert {row["title"] for row in by_author["items"]} == {"三体", "球状闪电"}
    in_shelf = {row["catalog_id"]: row["in_shelf"] for row in by_author["items"]}
    assert in_shelf["calibre:book:484"] is True
    assert in_shelf["calibre:book:485"] is False
    none = svc.candidates(a, "没有这本书", 0, 10)
    assert none["items"] == [] and "没有匹配" in none["hint"]
    # Emby 条目永远不能出现在 Calibre 选书结果里。
    assert all(row["catalog_id"].startswith("calibre:book:") for row in first["items"])


def test_missing_and_deleted_book_keeps_record_but_disables_reader():
    a, _ = _seed()
    svc.add_book(a, "calibre:book:484", note="下架也要保留")
    with db.write_tx() as con:
        con.execute("UPDATE catalog_items SET status='missing' WHERE catalog_id='calibre:book:484'")
    item = svc.list_shelf(a)["items"][0]
    assert item["availability"] == "missing"
    assert item["reader_then"] == ""
    assert item["reader_ready"] is False
    assert item["note"] == "下架也要保留"
    # 已下架且不在书架的书不能被新加；已下架但已在书架的行不被删除。
    with db.write_tx() as con:
        con.execute("UPDATE catalog_items SET status='missing' WHERE catalog_id='calibre:book:485'")
    with pytest.raises(svc.BookShelfError) as got2:
        svc.add_book(a, "calibre:book:485")
    assert got2.value.status == 404
    with pytest.raises(svc.BookShelfError) as got3:
        svc.add_book(a, "calibre:book:484")
    assert got3.value.status == 404
    assert svc.list_shelf(a)["count"] == 1


def test_reader_deep_link_is_opt_in(monkeypatch):
    a, _ = _seed()
    svc.add_book(a, "calibre:book:484", status="in_progress")
    monkeypatch.setattr(svc.settings, "reader_url", "http://reader.internal", raising=False)
    monkeypatch.setattr(svc.settings, "reader_book_deeplink", False, raising=False)
    monkeypatch.setattr(svc.vault, "has", lambda uid, svc_name: True)
    monkeypatch.setattr(svc.catalog_svc, "public_url", lambda spec: "https://book.example")
    item = svc.list_shelf(a)["items"][0]
    assert item["reader_then"] == "/reader/"
    assert item["reader_deep_link"] is False
    assert item["reader_ready"] is True
    monkeypatch.setattr(svc.settings, "reader_book_deeplink", True, raising=False)
    item = svc.list_shelf(a)["items"][0]
    assert item["reader_then"] == "/reader/read/484"
    assert item["reader_deep_link"] is True


def test_notes_converge_to_shelf_note_for_calibre_books():
    a, _ = _seed()
    svc.add_book(a, "calibre:book:484")
    catalog_svc.set_my_note(a, "calibre:book:484", "MCP 写的备注")
    assert svc.get_book(a, "calibre:book:484")["item"]["note"] == "MCP 写的备注"
    assert catalog_svc.get_my_notes(a)["items"][0]["note"] == "MCP 写的备注"
    svc.patch_book(a, "calibre:book:484", note="HTTP 改的备注")
    assert catalog_svc.get_my_notes(a)["items"][0]["note"] == "HTTP 改的备注"
    with db.read_conn() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_user_notes WHERE user_id=?", (a,)
        ).fetchone()[0] == 0


def test_freshness_empty_and_stale_hints():
    a, _ = _seed()
    assert svc.candidates(a, "", 0, 10)["freshness"] == "cached"
    with db.write_tx() as con:
        con.execute("DELETE FROM catalog_items")
        repo.write_sync_state(con, "calibre", now=datetime.now(timezone.utc).isoformat(), ok=True)
    empty = svc.candidates(a, "", 0, 10)
    assert empty["freshness"] == "empty" and empty["hint"] == ""
    with db.write_tx() as con:
        repo.write_sync_state(con, "calibre", now=datetime.now(timezone.utc).isoformat(), ok=False, error="boom")
    stale = svc.candidates(a, "", 0, 10)
    assert stale["freshness"] == "stale" and stale["hint"]


def test_first_sync_failure_reports_failure_not_never_synced():
    """首次同步就失败时 last_ok_at 为空，提示应指向失败而不是「尚未同步」。"""
    a, _ = _seed()
    with db.write_tx() as con:
        con.execute("DELETE FROM catalog_sync_state WHERE source='calibre'")
        repo.write_sync_state(
            con, "calibre", now=datetime.now(timezone.utc).isoformat(),
            ok=False, error="boom",
        )
    got = svc.candidates(a, "", 0, 10)
    assert got["freshness"] == "stale"
    assert "上次同步失败" in got["hint"]
    assert "尚未同步" not in got["hint"]
