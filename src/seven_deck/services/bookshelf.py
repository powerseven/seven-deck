"""个人书架与阅读记录服务（decisions/0097）。

边界：

- 书目元数据只经 `CalibreAdapter` 的**只读**查询拿；不建全库镜像、不写回
  Calibre 容器、不触发扫描。
- 书架与阅读记录只落 deck SQLite；阅读记录与书架是独立生命周期。
- 所有函数都要求显式 `uid`，不提供跨用户读取。
- 公网链接只用显式 `book_public_origin`；没有就下发空串，绝不把内网地址
  送进浏览器。
"""

from __future__ import annotations

import re
import time
from typing import Any

from ..adapters.calibre import BookSourceUnavailable, CalibreAdapter, CalibreBook
from ..core.config import settings
from ..repository import bookshelf as repo
from .net import looks_internal

MAX_BOOK_ID_LEN = 12
MAX_NOTE = 2000
MAX_QUERY = 200
MAX_OFFSET = 1_000_000
BOOK_ID_RE = re.compile(r"^[1-9]\d{0,11}$")

SHELF_DEFAULT_LIMIT = 50
SHELF_MAX_LIMIT = 100
CANDIDATES_DEFAULT_LIMIT = 20
CANDIDATES_MAX_LIMIT = 50
RECORD_TITLE_SORT_LIMIT = 2000


class BadRequest(ValueError):
    """参数不合法（书号/进度/备注/分页）。"""


class NotFound(LookupError):
    """书不在库、记录不存在、或不属于当前用户（统一 404，不泄露存在性）。"""


class Upstream(RuntimeError):
    """家庭书库不可读。"""


def book_id_of(raw: Any) -> str:
    value = str(raw or "").strip()
    if not BOOK_ID_RE.fullmatch(value):
        raise BadRequest("书号必须是纯数字（非 0 开头，最多 12 位）")
    return value


def progress_of(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise BadRequest("进度必须是 0–100 的整数")
    if raw < 0 or raw > 100:
        raise BadRequest("进度必须在 0–100 之间")
    return raw


def note_of(raw: Any) -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise BadRequest("备注必须是文本")
    # SQLite/JSON 边界都不接受 NUL 或孤立代理项（U+D800–U+DFFF）；后者会在
    # 写库时抛 UnicodeEncodeError → 500。先在服务层拒绝，失败不覆盖旧记录。
    try:
        raw.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise BadRequest("备注包含无法保存的字符") from exc
    if "\x00" in raw:
        raise BadRequest("备注不能包含空字符")
    note = raw.strip()
    if len(note) > MAX_NOTE:
        raise BadRequest(f"备注最多 {MAX_NOTE} 字")
    return note


def query_of(raw: Any) -> str:
    """候选搜索词：≤200 码点，拒绝 NUL/C0（常见空白除外）与孤立代理项。"""
    query = str(raw or "").strip()
    if len(query) > MAX_QUERY:
        raise BadRequest(f"搜索词最多 {MAX_QUERY} 字")
    try:
        query.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise BadRequest("搜索词包含无法保存的字符") from exc
    for ch in query:
        code = ord(ch)
        if ch == "\x00" or code == 0x7F or (code < 0x20 and ch not in "\t\n\r"):
            raise BadRequest("搜索词不能包含控制字符")
    return query


def paging(offset: Any, limit: Any, *, default: int, maximum: int) -> tuple[int, int]:
    """分页参数只接受 ASCII 十进制整数；越界一律 400，不静默夹取、不落 SQL。

    `offset` 上限 1,000,000：个人书架/记录规模很小，同时避免 Python int 超出
    SQLite INTEGER 导致 `OverflowError` → 500（评审 P2-2）。在 `int()` 之前先按
    有效数字位数拒绝超长串，避免 Python 3.11+ 的 4300 位整数转换上限抛
    `ValueError` → 500（评审 P2-2 残余）。
    """

    def _int(value: Any, name: str, max_digits: int) -> int | None:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise BadRequest(f"{name} 不合法")
        if isinstance(value, int):
            return value
        text = str(value).strip()
        if not text.isascii() or not text.isdigit():
            raise BadRequest(f"{name} 不合法")
        # 允许前导零（`0000001`），但有效位数必须先受控，不能把 4301+ 位
        # 数字交给 int()。
        significant = text.lstrip("0") or "0"
        if len(significant) > max_digits:
            raise BadRequest(f"{name} 超出允许范围")
        return int(significant)

    off = _int(offset, "offset", len(str(MAX_OFFSET)))
    lim = _int(limit, "limit", len(str(maximum)))
    if off is None:
        off = 0
    if lim is None:
        lim = default
    if off < 0 or off > MAX_OFFSET:
        raise BadRequest(f"offset 必须在 0–{MAX_OFFSET} 之间")
    if lim < 1 or lim > maximum:
        raise BadRequest(f"limit 必须在 1–{maximum} 之间")
    return off, lim


def _adapter() -> CalibreAdapter:
    return CalibreAdapter(settings)


def _origin() -> str:
    """书链接/封面可用的公网 origin；空 = 没有显式公网配置。"""
    origin = settings.book_public_origin
    return "" if not origin or looks_internal(origin) else origin


def _read_url(book_id: str) -> str:
    origin = _origin()
    return f"{origin}/reader/read/{book_id}" if origin else ""


def _cover_url(book_id: str) -> str:
    origin = _origin()
    return f"{origin}/reader/cover/{book_id}" if origin else ""


def _title_fallback(book_id: str, snapshot: str) -> str:
    return snapshot or f"书 #{book_id}"


def _shelf_view(
    row: dict[str, Any],
    meta: CalibreBook | None,
    *,
    degraded: bool,
) -> dict[str, Any]:
    bid = str(row["book_id"])
    snapshot_title = str(row.get("title_snapshot") or "")
    snapshot_author = str(row.get("author_snapshot") or "")
    if meta is not None:
        title = meta.title or _title_fallback(bid, snapshot_title)
        author = meta.author or snapshot_author
        available: bool | None = True
        cover = _cover_url(bid) if meta.has_cover else ""
    elif degraded:
        title = _title_fallback(bid, snapshot_title)
        author = snapshot_author
        available = None
        cover = ""
    else:
        # 库可读但没有这个 id：书已从家庭书库删除，保留个人行并提供移出。
        title = _title_fallback(bid, snapshot_title)
        author = snapshot_author
        available = False
        cover = ""
    return {
        "book_id": bid,
        "title": title,
        "author": author,
        "cover_url": cover,
        "read_then": f"/reader/read/{bid}",
        "read_url": _read_url(bid),
        "available": available,
        "added_at": float(row.get("added_at") or 0),
        "record": row.get("record"),
    }


async def shelf_items(uid: str, offset: Any = 0, limit: Any = None) -> dict[str, Any]:
    off, lim = paging(
        offset, limit, default=SHELF_DEFAULT_LIMIT, maximum=SHELF_MAX_LIMIT
    )
    rows = repo.shelf_list(uid, off, lim)
    total = repo.shelf_count(uid)
    degraded = False
    details: dict[str, CalibreBook] = {}
    if rows:
        try:
            details = await _adapter().books_by_ids([r["book_id"] for r in rows])
        except BookSourceUnavailable:
            degraded = True
    items = [
        _shelf_view(row, details.get(str(row["book_id"])), degraded=degraded)
        for row in rows
    ]
    return {
        "items": items,
        "total": total,
        "offset": off,
        "limit": lim,
        "has_more": off + len(items) < total,
        "degraded": degraded,
    }


async def shelf_add(uid: str, raw_book_id: Any) -> dict[str, Any]:
    bid = book_id_of(raw_book_id)
    existing = repo.shelf_get(uid, bid)
    if existing is not None:
        # 幂等：已在书架直接回现有行。区分「库不可读」与「书已删除」，
        # 前者 available=null，后者 available=false。
        try:
            meta = await _adapter().books_by_ids([bid])
            degraded = False
        except BookSourceUnavailable:
            meta, degraded = {}, True
        return _shelf_view(existing, meta.get(bid), degraded=degraded)
    books = await _books_or_upstream([bid])
    book = books.get(bid)
    if book is None:
        raise NotFound("家庭书库里没有这本书")
    row = repo.shelf_add(
        uid, bid, book.title, book.author, time.time(), cover_url=""
    )
    return _shelf_view(row, book, degraded=False)


async def _meta_or_none(ids: list[str]) -> dict[str, CalibreBook]:
    try:
        return await _adapter().books_by_ids(ids)
    except BookSourceUnavailable:
        return {}


async def _books_or_upstream(ids: list[str]) -> dict[str, CalibreBook]:
    try:
        return await _adapter().books_by_ids(ids)
    except BookSourceUnavailable as exc:
        raise Upstream("家庭书库暂时读不到") from exc


def shelf_remove(uid: str, raw_book_id: Any) -> bool:
    bid = book_id_of(raw_book_id)
    return repo.shelf_remove(uid, bid)


async def candidates(
    uid: str, q: str = "", offset: Any = 0, limit: Any = None
) -> dict[str, Any]:
    query = query_of(q)
    off, lim = paging(
        offset, limit, default=CANDIDATES_DEFAULT_LIMIT, maximum=CANDIDATES_MAX_LIMIT
    )
    try:
        books, total = await _adapter().search_books(query, off, lim)
    except BookSourceUnavailable as exc:
        raise Upstream("家庭书库暂时读不到") from exc
    on_shelf = repo.shelf_ids_of(uid, [b.book_id for b in books])
    return {
        "items": [
            {
                "book_id": b.book_id,
                "title": b.title,
                "author": b.author,
                "cover_url": _cover_url(b.book_id) if b.has_cover else "",
                "on_shelf": b.book_id in on_shelf,
            }
            for b in books
        ],
        "total": total,
        "offset": off,
        "limit": lim,
        "has_more": off + len(books) < total,
    }


def _record_view(
    record: dict[str, Any],
    meta: CalibreBook | None,
    snapshot: dict[str, str] | None,
) -> dict[str, Any]:
    bid = str(record["book_id"])
    snap = snapshot or {}
    title = (meta.title if meta else "") or _title_fallback(bid, snap.get("title", ""))
    author = (meta.author if meta else "") or snap.get("author", "")
    cover = _cover_url(bid) if meta and meta.has_cover else ""
    return {
        "book_id": bid,
        "title": title,
        "author": author,
        "cover_url": cover,
        "progress": int(record["progress"]),
        "note": str(record["note"]),
        "created_at": float(record["created_at"]),
        "updated_at": float(record["updated_at"]),
    }


async def _enrich_records(uid: str, records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not records:
        return []
    ids = [str(r["book_id"]) for r in records]
    meta = await _meta_or_none(ids)
    snapshots = repo.shelf_snapshots(uid, ids)
    return [
        _record_view(r, meta.get(str(r["book_id"])), snapshots.get(str(r["book_id"])))
        for r in records
    ]


async def records(uid: str, offset: Any = 0, limit: Any = None, sort: str = "updated") -> dict[str, Any]:
    off, lim = paging(
        offset, limit, default=SHELF_DEFAULT_LIMIT, maximum=SHELF_MAX_LIMIT
    )
    order = str(sort or "updated")
    if order not in ("updated", "title"):
        raise BadRequest("sort 只能是 updated 或 title")
    total = repo.records_count(uid)
    if order == "title":
        # 标题排序需要实时元数据，限制在个人记录规模内，避免无界查询。
        rows = repo.records_all(uid, RECORD_TITLE_SORT_LIMIT)
        items = await _enrich_records(uid, rows)
        items.sort(key=lambda x: (str(x["title"]), int(x["book_id"])))
        page = items[off:off + lim]
    else:
        page = await _enrich_records(uid, repo.records_list(uid, off, lim))
    return {
        "items": page,
        "total": total,
        "offset": off,
        "limit": lim,
        "has_more": off + len(page) < total,
    }


async def record_get(uid: str, raw_book_id: Any) -> dict[str, Any] | None:
    bid = book_id_of(raw_book_id)
    record = repo.record_get(uid, bid)
    if record is None:
        return None
    enriched = await _enrich_records(uid, [record])
    return enriched[0]


async def record_save(
    uid: str, raw_book_id: Any, progress: Any, note: Any
) -> dict[str, Any]:
    bid = book_id_of(raw_book_id)
    value = progress_of(progress)
    text = note_of(note)
    record = repo.record_upsert(uid, bid, value, text, time.time())
    enriched = await _enrich_records(uid, [record])
    return enriched[0]


def record_delete(uid: str, raw_book_id: Any) -> bool:
    bid = book_id_of(raw_book_id)
    return repo.record_delete(uid, bid)
