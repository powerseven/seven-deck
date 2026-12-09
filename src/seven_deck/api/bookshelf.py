"""个人书架 / 阅读记录 HTTP 边界（decisions/0099）。

鉴权只从 deck 会话取 uid；请求体/查询参数里的 user_id 一律忽略。业务与
SQL 在 services/repository，本文件只做参数解析和错误映射。
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse

from ..schemas.bookshelf import (
    BookShelfAddRequest,
    BookShelfCandidatesResponse,
    BookShelfItemResponse,
    BookShelfListResponse,
    BookShelfPatchRequest,
    BookShelfRemoveResponse,
)
from ..services import bookshelf as shelf_svc
from .deps import *  # noqa: F403 - 沿用现有 router 的依赖导出

router = APIRouter()

_WRITE_FIELDS = ("status", "progress_percent", "progress_text", "note")


def _error(exc: shelf_svc.BookShelfError) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": exc.code, "hint": exc.message},
        status_code=exc.status,
    )


def _query_int(request: Request, name: str, default: int) -> int:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return default
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise shelf_svc.BookShelfError(
            "bad_request", f"{name} 必须是整数", field=name
        ) from exc


@router.get("/api/bookshelf", response_model=BookShelfListResponse)
async def api_bookshelf_list(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    # 显式 `?status=` 是传了非法值，不是「没传」：交给服务层按 400 处理，
    # 不能静默当成未过滤（评审 P3-2）。
    status = request.query_params.get("status")
    try:
        return JSONResponse(shelf_svc.list_shelf(user["id"], status))
    except shelf_svc.BookShelfError as exc:
        return _error(exc)


@router.get("/api/bookshelf/candidates", response_model=BookShelfCandidatesResponse)
async def api_bookshelf_candidates(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        return JSONResponse(
            shelf_svc.candidates(
                user["id"],
                request.query_params.get("q") or "",
                _query_int(request, "offset", 0),
                _query_int(request, "limit", shelf_svc.DEFAULT_LIMIT),
            )
        )
    except shelf_svc.BookShelfError as exc:
        return _error(exc)


@router.get("/api/bookshelf/{catalog_id}", response_model=BookShelfItemResponse)
async def api_bookshelf_get(catalog_id: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        return JSONResponse(shelf_svc.get_book(user["id"], catalog_id))
    except shelf_svc.BookShelfError as exc:
        return _error(exc)


@router.post("/api/bookshelf", response_model=BookShelfItemResponse)
async def api_bookshelf_add(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, BookShelfAddRequest)
    if "status" in body.model_fields_set and body.status is None:
        return JSONResponse(
            {"ok": False, "error": "bad_request", "hint": "status 不能为空"},
            status_code=400,
        )
    fields = {
        name: getattr(body, name)
        for name in _WRITE_FIELDS
        if name in body.model_fields_set
    }
    try:
        return JSONResponse(
            shelf_svc.add_book(
                user["id"],
                body.catalog_id,
                actor=str(user.get("name") or ""),
                **fields,
            )
        )
    except shelf_svc.BookShelfError as exc:
        return _error(exc)


@router.patch("/api/bookshelf/{catalog_id}", response_model=BookShelfItemResponse)
async def api_bookshelf_patch(catalog_id: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, BookShelfPatchRequest)
    fields = {
        name: getattr(body, name)
        for name in _WRITE_FIELDS
        if name in body.model_fields_set
    }
    try:
        return JSONResponse(
            shelf_svc.patch_book(
                user["id"],
                catalog_id,
                actor=str(user.get("name") or ""),
                **fields,
            )
        )
    except shelf_svc.BookShelfError as exc:
        return _error(exc)


@router.delete("/api/bookshelf/{catalog_id}", response_model=BookShelfRemoveResponse)
async def api_bookshelf_remove(catalog_id: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        return JSONResponse(
            shelf_svc.remove_book(
                user["id"], catalog_id, actor=str(user.get("name") or "")
            )
        )
    except shelf_svc.BookShelfError as exc:
        return _error(exc)
