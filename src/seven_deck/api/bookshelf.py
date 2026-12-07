"""个人书架与阅读记录路由（decisions/0097）。"""

from __future__ import annotations

from .deps import *

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}


def _body(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(payload, status_code=status, headers=_NO_STORE)


def _error(exc: Exception) -> JSONResponse:
    if isinstance(exc, bookshelf_svc.BadRequest):
        return _body({"error": "bad_request", "hint": str(exc)}, 400)
    if isinstance(exc, bookshelf_svc.NotFound):
        return _body({"error": "not_found", "hint": str(exc)}, 404)
    return _body({"error": "upstream_failed", "hint": str(exc)}, 502)


@router.get("/api/bookshelf", response_model=BookshelfListResponse)
async def api_bookshelf_list(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        data = await bookshelf_svc.shelf_items(
            user["id"],
            request.query_params.get("offset", 0),
            request.query_params.get("limit"),
        )
    except bookshelf_svc.BadRequest as exc:
        return _error(exc)
    return _body({"ok": True, **data})


@router.post("/api/bookshelf", response_model=BookshelfItemResponse)
async def api_bookshelf_add(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, BookshelfAdd)
    try:
        item = await bookshelf_svc.shelf_add(user["id"], body.book_id)
    except (bookshelf_svc.BadRequest, bookshelf_svc.NotFound, bookshelf_svc.Upstream) as exc:
        return _error(exc)
    audit_svc.record(
        "bookshelf.add", {"book_id": item["book_id"]}, {"ok": True}, user=user["name"]
    )
    return _body({"ok": True, "item": item})


@router.get("/api/bookshelf/candidates", response_model=CandidateListResponse)
async def api_bookshelf_candidates(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        data = await bookshelf_svc.candidates(
            user["id"],
            request.query_params.get("q", ""),
            request.query_params.get("offset", 0),
            request.query_params.get("limit"),
        )
    except (bookshelf_svc.BadRequest, bookshelf_svc.Upstream) as exc:
        return _error(exc)
    return _body({"ok": True, **data})


@router.delete("/api/bookshelf/{book_id}", response_model=OkResponse)
async def api_bookshelf_delete(book_id: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        removed = bookshelf_svc.shelf_remove(user["id"], book_id)
    except bookshelf_svc.BadRequest as exc:
        return _error(exc)
    if not removed:
        return _body({"error": "not_found", "hint": "书架里没有这本书"}, 404)
    audit_svc.record(
        "bookshelf.remove", {"book_id": book_id}, {"ok": True}, user=user["name"]
    )
    return _body({"ok": True})


@router.get("/api/reading-records", response_model=ReadingRecordListResponse)
async def api_records_list(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        data = await bookshelf_svc.records(
            user["id"],
            request.query_params.get("offset", 0),
            request.query_params.get("limit"),
            request.query_params.get("sort", "updated"),
        )
    except bookshelf_svc.BadRequest as exc:
        return _error(exc)
    return _body({"ok": True, **data})


@router.get("/api/reading-records/{book_id}", response_model=ReadingRecordResponse)
async def api_record_get(book_id: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        record = await bookshelf_svc.record_get(user["id"], book_id)
    except bookshelf_svc.BadRequest as exc:
        return _error(exc)
    if record is None:
        return _body({"error": "not_found", "hint": "还没有这本书的阅读记录"}, 404)
    return _body({"ok": True, "record": record})


@router.put("/api/reading-records/{book_id}", response_model=ReadingRecordResponse)
async def api_record_put(book_id: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, ReadingRecordUpsert)
    try:
        record = await bookshelf_svc.record_save(
            user["id"], book_id, body.progress, body.note
        )
    except bookshelf_svc.BadRequest as exc:
        return _error(exc)
    # 备注正文不进审计/日志（个人数据最小化）。
    audit_svc.record(
        "reading.record.save", {"book_id": record["book_id"]}, {"ok": True},
        user=user["name"],
    )
    return _body({"ok": True, "record": record})


@router.delete("/api/reading-records/{book_id}", response_model=OkResponse)
async def api_record_delete(book_id: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        removed = bookshelf_svc.record_delete(user["id"], book_id)
    except bookshelf_svc.BadRequest as exc:
        return _error(exc)
    if not removed:
        return _body({"error": "not_found", "hint": "还没有这本书的阅读记录"}, 404)
    audit_svc.record(
        "reading.record.delete", {"book_id": book_id}, {"ok": True}, user=user["name"]
    )
    return _body({"ok": True})
