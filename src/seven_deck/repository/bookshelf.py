"""个人书架与阅读记录的 SQL（decisions/0097）。

只在 repository 写 SQL；服务层/API 不直接碰表。所有读写都带 `user_id=?`，
不存在「管理员可以查别人书架」的函数。个人数据只落 deck SQLite，不写回
Calibre 容器。
"""

from __future__ import annotations

from typing import Any

from .. import db


def _decode(row: Any, with_record: bool) -> dict[str, Any]:
    out: dict[str, Any] = {
        "book_id": str(row["book_id"]),
        "title_snapshot": str(row["title_snapshot"] or ""),
        "author_snapshot": str(row["author_snapshot"] or ""),
        "cover_url_snapshot": str(row["cover_url_snapshot"] or ""),
        "added_at": float(row["added_at"] or 0),
    }
    if with_record:
        progress = row["r_progress"]
        if progress is None:
            out["record"] = None
        else:
            out["record"] = {
                "progress": int(progress),
                "note": str(row["r_note"] or ""),
                "created_at": float(row["r_created_at"] or 0),
                "updated_at": float(row["r_updated_at"] or 0),
            }
    return out


_SHELF_COLUMNS = (
    "b.book_id, b.title_snapshot, b.author_snapshot, b.cover_url_snapshot, b.added_at, "
    "r.progress as r_progress, r.note as r_note, r.created_at as r_created_at, "
    "r.updated_at as r_updated_at"
)

_SHELF_JOIN = (
    "from bookshelf_items b left join reading_records r "
    "on r.user_id = b.user_id and r.book_id = b.book_id "
)


def _shelf_where(uid: str, book_id: str = "") -> tuple[str, tuple]:
    if book_id:
        return "where b.user_id=? and b.book_id=? ", (uid, book_id)
    return "where b.user_id=? ", (uid,)


def shelf_list(uid: str, offset: int, limit: int) -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            f"select {_SHELF_COLUMNS} {_SHELF_JOIN}"
            "where b.user_id=? "
            "order by b.added_at desc, cast(b.book_id as integer) desc "
            "limit ? offset ?",
            (uid, limit, offset),
        ).fetchall()
    return [_decode(row, True) for row in rows]


def shelf_count(uid: str) -> int:
    with db.read_conn() as con:
        row = con.execute(
            "select count(*) from bookshelf_items where user_id=?", (uid,)
        ).fetchone()
    return int(row[0]) if row else 0


def shelf_get(uid: str, book_id: str) -> dict[str, Any] | None:
    where, args = _shelf_where(uid, book_id)
    with db.read_conn() as con:
        row = con.execute(
            f"select {_SHELF_COLUMNS} {_SHELF_JOIN} {where}",
            args,
        ).fetchone()
    return _decode(row, True) if row else None


def shelf_add(
    uid: str,
    book_id: str,
    title: str,
    author: str,
    added_at: float,
    cover_url: str = "",
) -> dict[str, Any]:
    """幂等加入：已存在则保留原行（含原快照与 added_at）。"""
    with db.write_tx() as con:
        con.execute(
            "insert into bookshelf_items"
            "(user_id, book_id, title_snapshot, author_snapshot, cover_url_snapshot, added_at) "
            "values(?,?,?,?,?,?) "
            "on conflict(user_id, book_id) do nothing",
            (uid, book_id, title, author, cover_url, added_at),
        )
    got = shelf_get(uid, book_id)
    assert got is not None
    return got


def shelf_remove(uid: str, book_id: str) -> bool:
    with db.write_tx() as con:
        cur = con.execute(
            "delete from bookshelf_items where user_id=? and book_id=?",
            (uid, book_id),
        )
        return cur.rowcount > 0


def shelf_ids_of(uid: str, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    placeholders = ",".join("?" * len(ids))
    with db.read_conn() as con:
        rows = con.execute(
            f"select book_id from bookshelf_items where user_id=? "
            f"and book_id in ({placeholders})",
            (uid, *ids),
        ).fetchall()
    return {str(row[0]) for row in rows}


def shelf_snapshots(uid: str, ids: list[str]) -> dict[str, dict[str, str]]:
    if not ids:
        return {}
    placeholders = ",".join("?" * len(ids))
    with db.read_conn() as con:
        rows = con.execute(
            "select book_id, title_snapshot, author_snapshot from bookshelf_items "
            f"where user_id=? and book_id in ({placeholders})",
            (uid, *ids),
        ).fetchall()
    return {
        str(row["book_id"]): {
            "title": str(row["title_snapshot"] or ""),
            "author": str(row["author_snapshot"] or ""),
        }
        for row in rows
    }


# ── 阅读记录（与书架独立生命周期）────────────────────────────────────

_RECORD_COLUMNS = "book_id, progress, note, created_at, updated_at"


def _decode_record(row: Any) -> dict[str, Any]:
    return {
        "book_id": str(row["book_id"]),
        "progress": int(row["progress"] or 0),
        "note": str(row["note"] or ""),
        "created_at": float(row["created_at"] or 0),
        "updated_at": float(row["updated_at"] or 0),
    }


def records_list(uid: str, offset: int, limit: int) -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            f"select {_RECORD_COLUMNS} from reading_records where user_id=? "
            "order by updated_at desc, cast(book_id as integer) desc "
            "limit ? offset ?",
            (uid, limit, offset),
        ).fetchall()
    return [_decode_record(row) for row in rows]


def records_all(uid: str, limit: int = 2000) -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            f"select {_RECORD_COLUMNS} from reading_records where user_id=? "
            "order by updated_at desc, cast(book_id as integer) desc limit ?",
            (uid, limit),
        ).fetchall()
    return [_decode_record(row) for row in rows]


def records_count(uid: str) -> int:
    with db.read_conn() as con:
        row = con.execute(
            "select count(*) from reading_records where user_id=?", (uid,)
        ).fetchone()
    return int(row[0]) if row else 0


def record_get(uid: str, book_id: str) -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute(
            f"select {_RECORD_COLUMNS} from reading_records "
            "where user_id=? and book_id=?",
            (uid, book_id),
        ).fetchone()
    return _decode_record(row) if row else None


def record_upsert(
    uid: str, book_id: str, progress: int, note: str, now: float
) -> dict[str, Any]:
    with db.write_tx() as con:
        con.execute(
            "insert into reading_records"
            "(user_id, book_id, progress, note, created_at, updated_at) "
            "values(?,?,?,?,?,?) "
            "on conflict(user_id, book_id) do update set "
            "progress=excluded.progress, note=excluded.note, "
            "updated_at=excluded.updated_at",
            (uid, book_id, progress, note, now, now),
        )
    got = record_get(uid, book_id)
    assert got is not None
    return got


def record_delete(uid: str, book_id: str) -> bool:
    with db.write_tx() as con:
        cur = con.execute(
            "delete from reading_records where user_id=? and book_id=?",
            (uid, book_id),
        )
        return cur.rowcount > 0
