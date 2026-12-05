"""repository 层：书签、收藏、批注、提醒、发布页（decisions/0084）。"""

from __future__ import annotations

import json
import time
from typing import Any

from .. import db


# ── bookmarks ───────────────────────────────────────────────────────────

def bookmarks_mine(uid: str) -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT * FROM bookmarks WHERE user_id=? ORDER BY created, id", (uid,)
        ).fetchall()
        return [_decode_bookmark(r) for r in rows]


def _decode_bookmark(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "name": str(row["name"]),
        "url": str(row["url"]),
        "desc": str(row["description"]),
        "builtin": False,
        "created": int(row["created"]),
        "updated": int(row["updated"]),
    }


def bookmark_get(uid: str, bid: str) -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute(
            "SELECT * FROM bookmarks WHERE user_id=? AND id=?", (uid, bid)
        ).fetchone()
        return _decode_bookmark(row) if row else None


def bookmark_add(uid: str, item: dict[str, Any]) -> dict[str, Any]:
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO bookmarks(user_id, id, name, url, description, builtin, created, updated) "
            "VALUES(?,?,?,?,?,0,?,?)",
            (
                uid,
                item["id"],
                item["name"],
                item["url"],
                item.get("desc") or "",
                int(item["created"]),
                int(item["updated"]),
            ),
        )
    return item


def bookmark_update(uid: str, bid: str, item: dict[str, Any]) -> None:
    with db.write_tx() as con:
        con.execute(
            "UPDATE bookmarks SET name=?, url=?, description=?, updated=? "
            "WHERE user_id=? AND id=?",
            (
                item["name"],
                item["url"],
                item.get("desc") or "",
                int(item["updated"]),
                uid,
                bid,
            ),
        )


def bookmark_update_fields(
    uid: str,
    bid: str,
    *,
    name: str | None = None,
    url: str | None = None,
    desc: str | None = None,
    updated: int | None = None,
) -> dict[str, Any] | None:
    """读当前值、改字段、写回在同一事务里（评审 P2-3）。"""
    with db.write_tx() as con:
        row = con.execute(
            "SELECT * FROM bookmarks WHERE user_id=? AND id=?", (uid, bid)
        ).fetchone()
        if row is None:
            return None
        item = _decode_bookmark(row)
        if name is not None:
            item["name"] = name
        if url is not None:
            item["url"] = url
        if desc is not None:
            item["desc"] = desc
        item["updated"] = int(updated if updated is not None else time.time())
        con.execute(
            "UPDATE bookmarks SET name=?, url=?, description=?, updated=? "
            "WHERE user_id=? AND id=?",
            (
                item["name"],
                item["url"],
                item["desc"],
                item["updated"],
                uid,
                bid,
            ),
        )
        return item


def bookmark_delete(uid: str, bid: str) -> bool:
    with db.write_tx() as con:
        return con.execute(
            "DELETE FROM bookmarks WHERE user_id=? AND id=?", (uid, bid)
        ).rowcount > 0


# ── favorites ───────────────────────────────────────────────────────────

def favorites_listing(uid: str) -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT ref, title, sub, image FROM favorites WHERE user_id=? ORDER BY position",
            (uid,),
        ).fetchall()
        return [{k: str(r[k] or "") for k in ("ref", "title", "sub", "image")} for r in rows]


def favorite_has(uid: str, ref: str) -> bool:
    with db.read_conn() as con:
        return (
            con.execute(
                "SELECT 1 FROM favorites WHERE user_id=? AND ref=?", (uid, str(ref))
            ).fetchone()
            is not None
        )


def favorite_set(uid: str, item: dict[str, Any], on: bool) -> int:
    ref = str(item.get("ref") or "")
    with db.write_tx() as con:
        con.execute("DELETE FROM favorites WHERE user_id=? AND ref=?", (uid, ref))
        if on and ref:
            con.execute(
                "UPDATE favorites SET position=position+1 WHERE user_id=?", (uid,)
            )
            con.execute(
                "INSERT INTO favorites(user_id, ref, title, sub, image, position) "
                "VALUES(?,?,?,?,?,0)",
                (
                    uid,
                    ref,
                    str(item.get("title") or ""),
                    str(item.get("sub") or ""),
                    str(item.get("image") or ""),
                ),
            )
            con.execute(
                "DELETE FROM favorites WHERE user_id=? AND ref NOT IN "
                "(SELECT ref FROM favorites WHERE user_id=? ORDER BY position LIMIT 500)",
                (uid, uid),
            )
        return int(
            con.execute("SELECT COUNT(*) FROM favorites WHERE user_id=?", (uid,)).fetchone()[0]
        )


# ── annotations ─────────────────────────────────────────────────────────

def annotations_get(uid: str, book_id: str) -> list[dict[str, Any]]:
    with db.read_conn() as con:
        row = con.execute(
            "SELECT items_json FROM annotations WHERE user_id=? AND book_id=?",
            (uid, book_id),
        ).fetchone()
        if row is None:
            return []
        try:
            items = json.loads(row["items_json"] or "[]")
        except (json.JSONDecodeError, TypeError):
            return []
        return items if isinstance(items, list) else []


def annotations_replace(uid: str, book_id: str, items: list[dict[str, Any]]) -> None:
    with db.write_tx() as con:
        if items:
            con.execute(
                "INSERT INTO annotations(user_id, book_id, items_json, updated) VALUES(?,?,?,?) "
                "ON CONFLICT(user_id, book_id) DO UPDATE SET "
                "items_json=excluded.items_json, updated=excluded.updated",
                (uid, book_id, json.dumps(items, ensure_ascii=False), time.time()),
            )
        else:
            con.execute(
                "DELETE FROM annotations WHERE user_id=? AND book_id=?", (uid, book_id)
            )


def annotations_stats(uid: str | None = None) -> dict[str, int]:
    with db.read_conn() as con:
        if uid is None:
            rows = con.execute("SELECT items_json FROM annotations").fetchall()
            books = dict(con.execute("SELECT user_id, COUNT(*) FROM annotations GROUP BY user_id").fetchall())
            return {
                "books": sum(int(v) for v in books.values()),
                "items": sum(len(_json_list(r["items_json"])) for r in rows),
            }
        rows = con.execute(
            "SELECT items_json FROM annotations WHERE user_id=?", (uid,)
        ).fetchall()
        return {
            "books": len(rows),
            "items": sum(len(_json_list(r["items_json"])) for r in rows),
        }


def _json_list(raw: Any) -> list:
    try:
        value = json.loads(raw or "[]")
    except (json.JSONDecodeError, TypeError):
        return []
    return value if isinstance(value, list) else []


# ── reminders ───────────────────────────────────────────────────────────

def _decode_reminder(row: Any) -> dict[str, Any]:
    out = {
        "id": str(row["id"]),
        "text": str(row["text"]),
        "due": str(row["due"]),
        "created": str(row["created"] or ""),
        "fired": bool(row["fired"]),
        "user": str(row["user_name"] or ""),
    }
    if row["fired_at"]:
        out["fired_at"] = str(row["fired_at"])
    return out


def reminders_all() -> list[dict[str, Any]]:
    with db.read_conn() as con:
        return [_decode_reminder(r) for r in con.execute("SELECT * FROM reminders ORDER BY created, id")]


def reminders_add(row: dict[str, Any]) -> None:
    with db.write_tx() as con:
        count = int(
            con.execute("SELECT COUNT(*) FROM reminders WHERE fired=0").fetchone()[0]
        )
        limit = int(row.get("max_pending") or 100)
        if count >= limit:
            raise ValueError(f"待触发的提醒太多了（{limit} 条），先清一清")
        con.execute(
            "INSERT INTO reminders(id, user_name, text, due, created, fired, fired_at) "
            "VALUES(?,?,?,?,?,0,'')",
            (
                row["id"],
                str(row.get("user") or ""),
                row["text"],
                row["due"],
                str(row.get("created") or ""),
            ),
        )


def reminders_mark_fired(ids: list[str], fired_at: str) -> None:
    if not ids:
        return
    with db.write_tx() as con:
        con.executemany(
            "UPDATE reminders SET fired=1, fired_at=? WHERE id=?",
            [(fired_at, str(i)) for i in ids],
        )


# ── pages ───────────────────────────────────────────────────────────────

def pages_list() -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute("SELECT * FROM pages ORDER BY created DESC").fetchall()
        return [
            {
                "slug": str(r["slug"]),
                "title": str(r["title"]),
                "public": bool(r["is_public"]),
                "created": float(r["created"] or 0),
                "bytes": int(r["bytes"] or 0),
            }
            for r in rows
        ]


def page_get(slug: str) -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute("SELECT * FROM pages WHERE slug=?", (slug,)).fetchone()
        if row is None:
            return None
        return {
            "slug": str(row["slug"]),
            "title": str(row["title"]),
            "public": bool(row["is_public"]),
            "created": float(row["created"] or 0),
            "bytes": int(row["bytes"] or 0),
        }


def page_upsert(page: dict[str, Any]) -> None:
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO pages(slug, title, is_public, created, bytes, updated) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(slug) DO UPDATE SET "
            "title=excluded.title, is_public=excluded.is_public, "
            "bytes=excluded.bytes, updated=excluded.updated",
            (
                page["slug"],
                page["title"],
                1 if page.get("public") else 0,
                float(page.get("created") or 0),
                int(page.get("bytes") or 0),
                float(page.get("updated") or 0),
            ),
        )


def page_delete(slug: str) -> bool:
    with db.write_tx() as con:
        return con.execute("DELETE FROM pages WHERE slug=?", (slug,)).rowcount > 0


def bookmarks_all_grouped() -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {}
    with db.read_conn() as con:
        for row in con.execute("SELECT * FROM bookmarks ORDER BY created, id"):
            out.setdefault(str(row["user_id"]), {})[str(row["id"])] = _decode_bookmark(row)
    return out


def bookmarks_sync(data: dict[str, Any]) -> None:
    """兼容旧 `_save`：按用户整组替换 bookmarks 表。"""
    with db.write_tx() as con:
        for uid, rows in (data or {}).items():
            if not isinstance(rows, dict):
                continue
            con.execute("DELETE FROM bookmarks WHERE user_id=?", (str(uid),))
            for item in rows.values():
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                con.execute(
                    "INSERT INTO bookmarks(user_id, id, name, url, description, builtin, created, updated) "
                    "VALUES(?,?,?,?,?,0,?,?)",
                    (
                        str(uid),
                        str(item.get("id")),
                        str(item.get("name") or ""),
                        str(item.get("url") or ""),
                        str(item.get("desc") or ""),
                        int(item.get("created") or 0),
                        int(item.get("updated") or 0),
                    ),
                )


def reminders_sync(rows: list[dict[str, Any]]) -> None:
    """兼容旧 `_save`：整表替换 reminders。"""
    with db.write_tx() as con:
        con.execute("DELETE FROM reminders")
        for row in rows:
            if not isinstance(row, dict) or not row.get("id"):
                continue
            con.execute(
                "INSERT INTO reminders(id, user_name, text, due, created, fired, fired_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    str(row["id"]),
                    str(row.get("user") or ""),
                    str(row.get("text") or ""),
                    str(row.get("due") or ""),
                    str(row.get("created") or ""),
                    1 if row.get("fired") else 0,
                    str(row.get("fired_at") or ""),
                ),
            )
