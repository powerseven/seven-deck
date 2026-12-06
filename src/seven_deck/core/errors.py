"""统一错误信封与异常处理（decisions/0087）。

固定错误码是闭合枚举；旧 handler 的 `{"error": "..."}` / `{"ok": false, "error": "..."}`
由 `ErrorEnvelopeMiddleware` 在 HTTP 边界统一翻译，业务 handler 不需要逐处改写。
"""

from __future__ import annotations

import json
import logging
from enum import Enum

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .security import request_id_of

log = logging.getLogger(__name__)


class ErrorCode(str, Enum):
    BAD_REQUEST = "bad_request"
    VALIDATION_ERROR = "validation_error"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    METHOD_NOT_ALLOWED = "method_not_allowed"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    RATE_LIMITED = "rate_limited"
    CSRF_REJECTED = "csrf_rejected"
    WRONG_HOST = "wrong_host"
    AUTH_FAILED = "auth_failed"
    NOT_BOUND = "not_bound"
    NOT_CONFIGURED = "not_configured"
    NOT_SAVED = "not_saved"
    NEED_CALIBRE_LOGIN = "need_calibre_login"
    NEED_USER_IDENTITY = "need_user_identity"
    EMBY_NOT_BOUND = "emby_not_bound"
    MCP_DISABLED = "mcp_disabled"
    ASK_DISABLED = "ask_disabled"
    AGENT_OFF = "agent_off"
    UNKNOWN_AGENT = "unknown_agent"
    EMPTY = "empty"
    BAD_URL = "bad_url"
    SUMMARY_FAILED = "summary_failed"
    UPSTREAM_FAILED = "upstream_failed"
    STORAGE_BUSY = "storage_busy"
    STORAGE_UNAVAILABLE = "storage_unavailable"
    FAILED = "failed"
    INTERNAL_ERROR = "internal_error"


_DEFAULT_CODE = {
    400: ErrorCode.BAD_REQUEST,
    401: ErrorCode.UNAUTHORIZED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    415: ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.RATE_LIMITED,
    502: ErrorCode.UPSTREAM_FAILED,
    503: ErrorCode.STORAGE_UNAVAILABLE,
    500: ErrorCode.INTERNAL_ERROR,
}

_DEFAULT_MESSAGE = {
    ErrorCode.BAD_REQUEST: "请求不正确",
    ErrorCode.VALIDATION_ERROR: "请求参数类型不正确",
    ErrorCode.UNAUTHORIZED: "先登录（/login）",
    ErrorCode.FORBIDDEN: "没有权限",
    ErrorCode.NOT_FOUND: "没有找到",
    ErrorCode.METHOD_NOT_ALLOWED: "请求方法不允许",
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: "不支持的 Content-Type",
    ErrorCode.PAYLOAD_TOO_LARGE: "请求体过大",
    ErrorCode.RATE_LIMITED: "尝试太频繁，请稍后再试",
    ErrorCode.CSRF_REJECTED: "跨源请求被拒绝",
    ErrorCode.WRONG_HOST: "请在 deck 主入口登录",
    ErrorCode.AUTH_FAILED: "账号或密码不正确",
    ErrorCode.NOT_BOUND: "这个应用还没给你建号",
    ErrorCode.NOT_CONFIGURED: "服务还没配置公网地址",
    ErrorCode.NOT_SAVED: "这个人还没在这台设备上登录过",
    ErrorCode.NEED_CALIBRE_LOGIN: "需要 Calibre-Web 登录",
    ErrorCode.NEED_USER_IDENTITY: "需要 deck 用户身份",
    ErrorCode.EMBY_NOT_BOUND: "请先用 Emby 账号登录后再听",
    ErrorCode.MCP_DISABLED: "MCP HTTP 未启用",
    ErrorCode.ASK_DISABLED: "问答未启用",
    ErrorCode.AGENT_OFF: "对话网关未启用",
    ErrorCode.UNKNOWN_AGENT: "没有这个 agent",
    ErrorCode.EMPTY: "内容不能为空",
    ErrorCode.BAD_URL: "网址不合法",
    ErrorCode.SUMMARY_FAILED: "摘要生成失败",
    ErrorCode.UPSTREAM_FAILED: "应用暂时联系不上",
    ErrorCode.STORAGE_BUSY: "存储忙，请稍后重试",
    ErrorCode.STORAGE_UNAVAILABLE: "存储暂时不可用",
    ErrorCode.FAILED: "操作失败",
    ErrorCode.INTERNAL_ERROR: "服务器内部错误",
}

_ALIASES = {
    "need-calibre-login": ErrorCode.NEED_CALIBRE_LOGIN,
    "need-user-identity": ErrorCode.NEED_USER_IDENTITY,
    "forbidden": ErrorCode.FORBIDDEN,
    "unauthorized": ErrorCode.UNAUTHORIZED,
    "not_found": ErrorCode.NOT_FOUND,
    "bad_request": ErrorCode.BAD_REQUEST,
    "validation_error": ErrorCode.VALIDATION_ERROR,
    "payload_too_large": ErrorCode.PAYLOAD_TOO_LARGE,
    "rate_limited": ErrorCode.RATE_LIMITED,
    "csrf_rejected": ErrorCode.CSRF_REJECTED,
    "wrong_host": ErrorCode.WRONG_HOST,
    "auth_failed": ErrorCode.AUTH_FAILED,
    "not_bound": ErrorCode.NOT_BOUND,
    "not_configured": ErrorCode.NOT_CONFIGURED,
    "not_saved": ErrorCode.NOT_SAVED,
    "emby_not_bound": ErrorCode.EMBY_NOT_BOUND,
    "ask_disabled": ErrorCode.ASK_DISABLED,
    "agent_off": ErrorCode.AGENT_OFF,
    "unknown_agent": ErrorCode.UNKNOWN_AGENT,
    "empty": ErrorCode.EMPTY,
    "bad_url": ErrorCode.BAD_URL,
    "summary_failed": ErrorCode.SUMMARY_FAILED,
    "upstream_failed": ErrorCode.UPSTREAM_FAILED,
    "storage_busy": ErrorCode.STORAGE_BUSY,
    "storage_unavailable": ErrorCode.STORAGE_UNAVAILABLE,
    "failed": ErrorCode.FAILED,
}


class ApiError(Exception):
    def __init__(
        self,
        status_code: int,
        code: str | ErrorCode,
        message: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message or str(code))
        self.status_code = status_code
        self.code = code.value if isinstance(code, ErrorCode) else code
        self.message = message
        self.headers = headers or {}


def _code_for(status: int, raw: str | None = None) -> ErrorCode:
    if raw:
        hit = _ALIASES.get(raw)
        if hit is not None:
            return hit
        try:
            return ErrorCode(raw)
        except ValueError:
            pass
    return _DEFAULT_CODE.get(status, ErrorCode.INTERNAL_ERROR)


def _message_for(code: ErrorCode, raw: str | None, hint: str | None) -> str:
    if hint:
        return hint
    if raw and raw not in _ALIASES and not raw.isascii():
        return raw
    return _DEFAULT_MESSAGE.get(code, "请求失败")


def error_body(code: str | ErrorCode, message: str, request_id: str) -> dict:
    value = code.value if isinstance(code, ErrorCode) else code
    return {
        "ok": False,
        "error": {"code": value, "message": message},
        "request_id": request_id,
    }


def error_json(
    status_code: int,
    code: str | ErrorCode,
    message: str = "",
    *,
    request_id: str = "",
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    value = code.value if isinstance(code, ErrorCode) else code
    msg = message or _DEFAULT_MESSAGE.get(_code_for(status_code, value), "请求失败")
    return JSONResponse(
        error_body(value, msg, request_id),
        status_code=status_code,
        headers=headers or {},
    )


#: 协议例外：nginx auth_request 只认状态码，401 不写 body（R5.3）。
_NO_ENVELOPE = {"/api/dl-auth"}


def _is_api(scope: Scope) -> bool:
    path = str(scope.get("path", ""))
    if path in _NO_ENVELOPE:
        return False
    return path == "/api" or path.startswith("/api/") or path == "/mcp" or path.startswith("/mcp/")


def _envelope_from_body(data: object, status: int, request_id: str) -> dict | None:
    if not isinstance(data, dict):
        return None
    err = data.get("error")
    hint = data.get("hint") if isinstance(data.get("hint"), str) else None
    raw = err if isinstance(err, str) else None
    if isinstance(err, dict):
        code = str(err.get("code") or "")
        msg = str(err.get("message") or "")
        return error_body(code or _code_for(status).value, msg or "请求失败", request_id)
    if "steps" in data and status == 401:
        return None
    if raw is None:
        detail = data.get("detail")
        if isinstance(detail, str):
            raw = detail
        elif data.get("ok") is False:
            db = data.get("db")
            if isinstance(db, dict) and db.get("error"):
                name = str(db.get("error"))
                code = (
                    ErrorCode.STORAGE_BUSY
                    if "Busy" in name
                    else ErrorCode.STORAGE_UNAVAILABLE
                    if "Unavailable" in name
                    else ErrorCode.INTERNAL_ERROR
                )
                return error_body(code, _DEFAULT_MESSAGE[code], request_id)
    code = _code_for(status, raw)
    return error_body(code, _message_for(code, raw, hint), request_id)


class ErrorEnvelopeMiddleware:
    """只缓冲 `/api`、`/mcp` 的 JSON 错误响应；2xx/文件/SSE/HTML 原样透传。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or not _is_api(scope):
            await self.app(scope, receive, send)
            return
        request_id = request_id_of(scope)
        buffering = False
        status = 200
        headers: list[tuple[bytes, bytes]] = []
        chunks: list[bytes] = []

        async def _send(message: Message) -> None:
            nonlocal buffering, status, headers
            if message.get("type") == "http.response.start":
                status = int(message.get("status", 200))
                if status >= 400:
                    buffering = True
                    headers = list(message.get("headers") or [])
                    return
                await send(message)
                return
            if message.get("type") == "http.response.body":
                if buffering:
                    chunks.append(message.get("body", b"") or b"")
                    return
                await send(message)
                return
            await send(message)

        await self.app(scope, receive, _send)
        if not buffering:
            return

        raw = b"".join(chunks)
        data: object = None
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict) and "jsonrpc" in data:
            body = raw
        elif isinstance(data, dict) and isinstance(data.get("error"), dict) and data.get("request_id"):
            body = raw
        else:
            envelope = _envelope_from_body(data, status, request_id)
            if envelope is None and data is None and raw:
                text = raw.decode("utf-8", "replace").strip()
                if text:
                    code = _code_for(status)
                    # 静态 404/405 的 "Not Found" 是框架文案，不能当成用户提示。
                    message = (
                        _DEFAULT_MESSAGE[code]
                        if status in (404, 405) and text.isascii()
                        else text[:300]
                    )
                    envelope = error_body(code, message or _DEFAULT_MESSAGE[code], request_id)
            body = (
                json.dumps(envelope, ensure_ascii=False).encode("utf-8")
                if envelope is not None
                else raw
            )
        new_headers = [
            (k, v)
            for k, v in headers
            if k.lower() not in (b"content-length", b"content-type")
        ]
        new_headers.append((b"content-type", b"application/json; charset=utf-8"))
        new_headers.append((b"content-length", str(len(body)).encode("latin-1")))
        await send({"type": "http.response.start", "status": status, "headers": new_headers})
        await send({"type": "http.response.body", "body": body, "more_body": False})


def _validation_response(exc: RequestValidationError, request_id: str) -> JSONResponse:
    errors = exc.errors()
    first = errors[0] if errors else {}
    kind = str(first.get("type") or "")
    loc = tuple(first.get("loc") or ())
    if kind == "json_invalid":
        return error_json(400, ErrorCode.BAD_REQUEST, "JSON 解析失败", request_id=request_id)
    if loc == ("body",) and kind in ("model_attributes_type", "dict_type"):
        return error_json(400, ErrorCode.BAD_REQUEST, "请求体必须是 JSON 对象", request_id=request_id)
    return error_json(422, ErrorCode.VALIDATION_ERROR, "请求参数类型不正确", request_id=request_id)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return error_json(
            exc.status_code,
            exc.code,
            exc.message,
            request_id=request_id_of(request.scope),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _validation_response(exc, request_id_of(request.scope))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if not _is_api(request.scope):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)
        code = _code_for(exc.status_code)
        message = exc.detail if isinstance(exc.detail, str) and not exc.detail.isascii() else ""
        return error_json(
            exc.status_code,
            code,
            message,
            request_id=request_id_of(request.scope),
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error path=%s type=%s", request.url.path, type(exc).__name__)
        if not _is_api(request.scope):
            return JSONResponse({"detail": "Internal Server Error"}, status_code=500)
        return error_json(
            500,
            ErrorCode.INTERNAL_ERROR,
            request_id=request_id_of(request.scope),
        )
