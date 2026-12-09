"""个人书架与阅读记录（decisions/0099）。

边界：

- 家庭书库元数据只从 `catalog_items` 读；个人状态只写本站 SQLite。
- 不 import Calibre/ABS 适配器，不持有上游写客户端，不回写 Calibre。
- 所有公开函数第一个参数是 `user_id`；HTTP 层从 deck 会话取，不接受客户端传。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Any

from .. import audit, db, vault
from ..config import settings
from ..repository import media_catalog as repo
from . import catalog as catalog_svc
from . import media_catalog as media_catalog_svc
from .net import looks_internal

log = logging.getLogger(__name__)

DEFAULT_LIMIT = 12
MAX_LIMIT = 24
MAX_PROGRESS_TEXT = 120
MAX_NOTE = 2000
MAX_QUERY = 100
_CATALOG_ID_RE = re.compile(r"^calibre:book:[A-Za-z0-9._-]{1,200}$")
_READER_SPEC = next(s for s in catalog_svc.REQUIRED if s.key == "reader")
_UNSET = object()


class BookShelfError(ValueError):
    """可安全返回给页面的业务错误（不含 SQL/上游原文/堆栈）。"""

    def __init__(
        self, code: str, message: str, *, field: str = "", status: int = 400
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.status = status


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _require_user(user_id: str) -> str:
    uid = str(user_id or "").strip()
    if not uid:
        raise BookShelfError("unauthorized", "缺少当前身份", status=401)
    return uid


def _valid_catalog_id(catalog_id: str) -> str:
    value = str(catalog_id or "")
    if not _CATALOG_ID_RE.fullmatch(value):
        raise BookShelfError(
            "bad_request",
            "catalog_id 必须是 calibre:book:<id>",
            field="catalog_id",
        )
    return value


def _validate_status(status: str, *, field: str = "status") -> str:
    value = str(status or "")
    if value not in repo.SHELF_STATUSES:
        raise BookShelfError(
            "bad_request",
            "status 只能是 wishlist/in_progress/finished",
            field=field,
        )
    return value


def _validate_progress(value: Any, *, allow_none: bool = True) -> int | None:
    if value is None:
        if allow_none:
            return None
        raise BookShelfError("bad_request", "progress_percent 不能为空", field="progress_percent")
    if isinstance(value, bool) or not isinstance(value, int):
        raise BookShelfError(
            "bad_request", "progress_percent 必须是 0–100 的整数", field="progress_percent"
        )
    if not 0 <= value <= 100:
        raise BookShelfError(
            "bad_request", "progress_percent 必须在 0–100", field="progress_percent"
        )
    return value


def _validate_text(value: Any, *, field: str, maximum: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise BookShelfError("bad_request", f"{field} 必须是文本", field=field)
    if len(value) > maximum:
        raise BookShelfError(
            "bad_request", f"{field} 不能超过 {maximum} 字", field=field
        )
    return value


def _cover(url: Any) -> str:
    value = str(url or "").strip()
    if not value or looks_internal(value):
        return ""
    return value


def _reader_ready(user_id: str) -> tuple[bool, bool]:
    """(configured, bound)。只读配置与本地凭据库，不访问网络。"""
    configured = bool(settings.reader_url and catalog_svc.public_url(_READER_SPEC))
    try:
        bound = bool(vault.has(user_id, "calibre"))
    except Exception as exc:  # noqa: BLE001 - 凭据库读失败只降级提示
        log.warning("bookshelf vault read failed: %s", type(exc).__name__)
        bound = False
    return configured, bound


def _reader_view(item: dict[str, Any], *, configured: bool, bound: bool) -> dict[str, Any]:
    if str(item.get("status") or "") != "active":
        return {
            "reader_then": "",
            "reader_deep_link": False,
            "reader_ready": False,
            "reader_hint": "这本书已下架/暂不可读",
        }
    if not configured:
        return {
            "reader_then": "/reader/",
            "reader_deep_link": False,
            "reader_ready": False,
            "reader_hint": "阅读器地址未配置（READER_URL/READER_PUBLIC_URL）",
        }
    if not bound:
        return {
            "reader_then": "/reader/",
            "reader_deep_link": False,
            "reader_ready": False,
            "reader_hint": "还没绑定书库账号，先到账号中心绑定 Calibre",
        }
    source_id = str(item.get("source_item_id") or "")
    deep = bool(settings.reader_book_deeplink) and source_id.isdigit()
    return {
        "reader_then": f"/reader/read/{source_id}" if deep else "/reader/",
        "reader_deep_link": deep,
        "reader_ready": True,
        "reader_hint": "",
    }


def _view(
    item: dict[str, Any],
    *,
    author: str,
    configured: bool,
    bound: bool,
) -> dict[str, Any]:
    return {
        "catalog_id": str(item["catalog_id"]),
        "title": str(item["title"]),
        "author": author,
        "cover_url": _cover(item.get("cover_url")),
        "year": item.get("year") if isinstance(item.get("year"), int) else None,
        "status": str(item["shelf_status"]),
        "progress_percent": item.get("progress_percent"),
        "progress_text": str(item.get("progress_text") or ""),
        "note": str(item.get("shelf_note") or ""),
        "added_at": str(item.get("added_at") or ""),
        "updated_at": str(item.get("shelf_updated") or ""),
        "last_read_at": str(item.get("last_read_at") or "") or None,
        "availability": str(item.get("status") or "missing"),
        **_reader_view(item, configured=configured, bound=bound),
    }


def _authors(con, items: list[dict[str, Any]]) -> dict[str, str]:
    return repo.authors_for(con, [str(i["catalog_id"]) for i in items])


def list_shelf(user_id: str, status: str | None = None) -> dict[str, Any]:
    uid = _require_user(user_id)
    if status is not None:
        status = _validate_status(status)
    configured, bound = _reader_ready(uid)
    with db.read_conn() as con:
        items = repo.shelf_list_books(con, uid, status)
        authors = _authors(con, items)
        out = [
            _view(
                item,
                author=authors.get(str(item["catalog_id"]), ""),
                configured=configured,
                bound=bound,
            )
            for item in items
        ]
    return {"ok": True, "count": len(out), "items": out}


def get_book(user_id: str, catalog_id: str) -> dict[str, Any]:
    uid = _require_user(user_id)
    cid = _valid_catalog_id(catalog_id)
    configured, bound = _reader_ready(uid)
    with db.read_conn() as con:
        item = repo.shelf_get_any(con, uid, cid)
        if (
            item is None
            or str(item.get("shelf_status") or "") == "none"
            or str(item.get("source") or "") != "calibre"
            or str(item.get("kind") or "") != "book"
        ):
            raise BookShelfError("not_found", "这本书不在你的书架里", status=404)
        authors = _authors(con, [item])
    return {
        "ok": True,
        "item": _view(
            item,
            author=authors.get(cid, ""),
            configured=configured,
            bound=bound,
        ),
    }


def add_book(
    user_id: str,
    catalog_id: str,
    *,
    status: str | None = None,
    progress_percent: Any = None,
    progress_text: Any = None,
    note: Any = None,
    actor: str = "",
) -> dict[str, Any]:
    uid = _require_user(user_id)
    cid = _valid_catalog_id(catalog_id)
    initial_status = _validate_status(status) if status is not None else "wishlist"
    initial_progress = _validate_progress(progress_percent)
    initial_text = _validate_text(progress_text, field="progress_text", maximum=MAX_PROGRESS_TEXT)
    initial_note = _validate_text(note, field="note", maximum=MAX_NOTE)
    now = _now()
    configured, bound = _reader_ready(uid)
    with db.write_tx() as con:
        item = repo.get_item(con, cid)
        if item is None or str(item.get("status")) != "active":
            raise BookShelfError("not_found", "没有这本书，或它已下架", status=404)
        if item.get("source") != "calibre" or item.get("kind") != "book":
            raise BookShelfError(
                "bad_request", "个人书架只接受 Calibre 的书", field="catalog_id"
            )
        current = repo.shelf_get(con, uid, cid)
        if current is not None and str(current["status"]) != "none":
            row = repo.shelf_get_any(con, uid, cid)
            if row is None:  # pragma: no cover - 刚读到必然还在
                raise BookShelfError("failed", "书架读取失败", status=503)
            authors = _authors(con, [row])
            return {
                "ok": True,
                "item": _view(
                    row,
                    author=authors.get(cid, ""),
                    configured=configured,
                    bound=bound,
                ),
            }
        if note is None and (current is None or str(current["status"]) == "none"):
            # shelf.note 是个人备注的唯一事实源：重新加入时先保留它；只有
            # shelf.note 为空才合并 legacy `catalog_user_notes`，避免较旧的
            # MCP 备注覆盖用户后来在书架里写的新备注（评审 P2-1）。
            shelf_note = ""
            if current is not None:
                shelf_note = _validate_text(
                    current.get("note") or "", field="note", maximum=MAX_NOTE
                )
            if shelf_note:
                initial_note = shelf_note
            else:
                legacy = repo.note_get(con, uid, cid)
                legacy_note = legacy["note"] if legacy is not None else ""
                if legacy_note:
                    initial_note = _validate_text(
                        legacy_note, field="note", maximum=MAX_NOTE
                    )
        has_progress = (
            initial_progress is not None
            or bool(initial_text)
            or initial_status in ("in_progress", "finished")
        )
        repo.shelf_upsert_reading(
            con,
            uid,
            cid,
            status=initial_status,
            progress_percent=initial_progress,
            progress_text=initial_text,
            note=initial_note,
            added_at=now,
            updated_at=now,
            last_read_at=now if has_progress else "",
        )
        row = repo.shelf_get_any(con, uid, cid)
        if row is None:  # pragma: no cover - 刚写入必然存在
            raise BookShelfError("failed", "书架写入后读不回来", status=503)
        authors = _authors(con, [row])
    audit.record(
        "bookshelf.add",
        {
            "catalog_id": cid,
            "status": initial_status,
            "progress_percent": initial_progress,
            "note_len": len(initial_note),
        },
        {"ok": True},
        user=actor or uid,
    )
    return {
        "ok": True,
        "item": _view(
            row,
            author=authors.get(cid, ""),
            configured=configured,
            bound=bound,
        ),
    }


def patch_book(
    user_id: str,
    catalog_id: str,
    *,
    status: Any = _UNSET,
    progress_percent: Any = _UNSET,
    progress_text: Any = _UNSET,
    note: Any = _UNSET,
    actor: str = "",
) -> dict[str, Any]:
    uid = _require_user(user_id)
    cid = _valid_catalog_id(catalog_id)

    target: dict[str, Any] = {}
    if status is not _UNSET:
        if status is None:
            raise BookShelfError("bad_request", "status 不能为空", field="status")
        target["status"] = _validate_status(str(status))
    if progress_percent is not _UNSET:
        target["progress_percent"] = _validate_progress(progress_percent)
    if progress_text is not _UNSET:
        target["progress_text"] = _validate_text(
            progress_text, field="progress_text", maximum=MAX_PROGRESS_TEXT
        )
    if note is not _UNSET:
        target["note"] = _validate_text(note, field="note", maximum=MAX_NOTE)

    now = _now()
    configured, bound = _reader_ready(uid)
    with db.write_tx() as con:
        item = repo.shelf_get_any(con, uid, cid)
        if (
            item is None
            or str(item.get("shelf_status") or "") == "none"
            or str(item.get("source") or "") != "calibre"
            or str(item.get("kind") or "") != "book"
        ):
            raise BookShelfError("not_found", "这本书不在你的书架里", status=404)
        changes: dict[str, Any] = {}
        for field, value in target.items():
            if field == "status":
                current = item.get("shelf_status")
            elif field == "note":
                current = item.get("shelf_note")
            else:
                current = item.get(field)
            if current != value:
                changes[field] = value
        if changes:
            touches_read = bool({"status", "progress_percent", "progress_text"} & set(changes))
            last_read = now if touches_read else str(item.get("last_read_at") or "")
            repo.shelf_patch_reading(con, uid, cid, changes, now, last_read)
            item = repo.shelf_get_any(con, uid, cid)
            if item is None:  # pragma: no cover
                raise BookShelfError("failed", "书架更新后读不回来", status=503)
        authors = _authors(con, [item])
        out = _view(
            item,
            author=authors.get(cid, ""),
            configured=configured,
            bound=bound,
        )
    if changes:
        audit.record(
            "bookshelf.update",
            {
                "catalog_id": cid,
                "fields": sorted(changes),
                "status": out["status"],
                "progress_percent": out["progress_percent"],
                "note_len": len(out["note"]),
            },
            {"ok": True},
            user=actor or uid,
        )
    return {"ok": True, "item": out}


def remove_book(user_id: str, catalog_id: str, *, actor: str = "") -> dict[str, Any]:
    uid = _require_user(user_id)
    cid = _valid_catalog_id(catalog_id)
    forbidden = False
    with db.write_tx() as con:
        own = repo.shelf_get(con, uid, cid)
        if own is not None:
            removed = repo.shelf_delete_reading(con, uid, cid)
        else:
            forbidden = repo.shelf_other_active_exists(con, uid, cid)
            removed = False
            if forbidden:
                raise BookShelfError("forbidden", "这本书不属于你", status=403)
    audit.record(
        "bookshelf.remove", {"catalog_id": cid}, {"ok": True, "removed": removed},
        user=actor or uid,
    )
    return {"ok": True, "removed": removed}


def candidates(
    user_id: str, q: str = "", offset: int = 0, limit: int = DEFAULT_LIMIT
) -> dict[str, Any]:
    uid = _require_user(user_id)
    query = str(q or "")
    if len(query) > MAX_QUERY:
        raise BookShelfError("bad_request", "q 不能超过 100 字", field="q")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise BookShelfError("bad_request", "offset 必须是非负整数", field="offset")
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
        or not 1 <= limit <= MAX_LIMIT
    ):
        raise BookShelfError("bad_request", "limit 必须在 1..24", field="limit")
    with db.read_conn() as con:
        rows, total = repo.shelf_candidates(con, uid, query, offset, limit)
        authors = _authors(con, rows)
        items = [
            {
                "catalog_id": str(row["catalog_id"]),
                "title": str(row["title"]),
                "author": authors.get(str(row["catalog_id"]), ""),
                "cover_url": _cover(row.get("cover_url")),
                "year": row.get("year") if isinstance(row.get("year"), int) else None,
                "in_shelf": bool(row.get("in_shelf")),
            }
            for row in rows
        ]
    freshness, hint = media_catalog_svc.catalog_freshness("calibre")
    if not hint and query and not items:
        hint = "没有匹配的书，换个关键词"
    return {
        "ok": True,
        "items": items,
        "count": len(items),
        "total": total,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(items) < total,
        "freshness": freshness,
        "hint": hint,
    }
