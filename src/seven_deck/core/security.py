"""安全边界：CSP/HSTS、请求 ID、CSRF、请求体上限（decisions/0055/0085/0087）。

从 `main.py` 与历史 `websec.py` 原样移植；只做了分层搬迁，不改变判定顺序。
"""

from __future__ import annotations

import re
import secrets

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: 全站内容安全策略（decisions/0055）。
_CSP = (
    "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; "
    "form-action 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; media-src 'self' blob:; font-src 'self' data:; "
    "connect-src 'self' ws: wss:"
)
_HSTS = "max-age=2592000; includeSubDomains"
_CSP_INDEX = _CSP.replace("script-src 'self' 'unsafe-inline'", "script-src 'self'")

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_NO_SEC_HEADERS = ("/audiobookshelf",)
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_BODY_LIMITS: tuple[tuple[str, int], ...] = (
    ("/api/publish", 3 * 1024 * 1024),
    ("/api/pages", 3 * 1024 * 1024),
)
_DEFAULT_BODY_LIMIT = 1024 * 1024
_NO_LIMIT_PREFIXES = (
    "/audiobookshelf",
    "/socket.io",
    "/videos/",
    "/audio/",
    "/Items/",
    "/web/",
)


from typing import Callable

Predicate = Callable[[object], bool]


def _header_safe(name: str) -> str:
    return "".join(
        ch for ch in (name or "") if ch.isascii() and (ch.isalnum() or ch in "_-.")
    )


def _is_https_scope(scope) -> bool:
    """纯协议判断：scheme 或 X-Forwarded-Proto；信任边界由装配层决定。"""
    if isinstance(scope, dict) and scope.get("scheme") in ("https", "wss"):
        return True
    pairs = scope if isinstance(scope, list) else (scope.get("headers") if isinstance(scope, dict) else None)
    for key, value in pairs or []:
        if key in (b"x-forwarded-proto", "x-forwarded-proto"):
            raw = value.decode("latin-1") if isinstance(value, bytes) else str(value)
            return raw.split(",")[0].strip().lower() == "https"
    return False


def _is_https(scope_or_headers) -> bool:
    """兼容旧调用：只做纯协议判断，不再依赖 netutil/settings。"""
    return _is_https_scope(scope_or_headers)


def request_id_of(scope: Scope) -> str:
    state = scope.get("state") or {}
    return str(state.get("request_id") or "")


class RequestIdMiddleware:
    """最外层：生成/回显 request id；ABS 反代路径保持无 deck 头。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or str(scope.get("path", "")).startswith(_NO_SEC_HEADERS):
            await self.app(scope, receive, send)
            return
        incoming = ""
        for key, value in scope.get("headers", []):
            if key.lower() == b"x-request-id":
                incoming = value.decode("latin-1")
                break
        request_id = incoming if _REQUEST_ID_RE.fullmatch(incoming) else secrets.token_hex(16)
        scope.setdefault("state", {})["request_id"] = request_id

        async def _send(message: Message) -> None:
            if message.get("type") == "http.response.start":
                h = MutableHeaders(scope=message)
                h.setdefault("X-Request-Id", request_id)
            await send(message)

        await self.app(scope, receive, _send)


class SecurityHeadersMiddleware:
    """CSP/HSTS/nosniff/X-Frame-Options；不覆盖路由自己设过的头。"""

    def __init__(self, app: ASGIApp, https_of: Predicate | None = None) -> None:
        self.app = app
        self.https_of = https_of or _is_https_scope

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        if scope.get("type") != "http" or path.startswith(_NO_SEC_HEADERS):
            await self.app(scope, receive, send)
            return
        https = self.https_of(scope)

        async def _send(message: Message) -> None:
            if message.get("type") == "http.response.start":
                h = MutableHeaders(scope=message)
                h.setdefault(
                    "Content-Security-Policy",
                    _CSP_INDEX if path in ("/", "/index.html") else _CSP,
                )
                rid = request_id_of(scope)
                if rid:
                    h.setdefault("X-Request-Id", rid)
                h.setdefault("X-Content-Type-Options", "nosniff")
                h.setdefault("X-Frame-Options", "DENY")
                h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                h.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
                if https:
                    h.setdefault("Strict-Transport-Security", _HSTS)
            await send(message)

        await self.app(scope, receive, _send)


class NoCacheHtmlMiddleware:
    """HTML / JS / CSS 不缓存：代码随版本走，别让浏览器拿旧文件。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = str(scope.get("path", ""))
        if scope.get("type") == "http" and (
            path in ("/", "/index.html", "/login.html", "/music")
            or path.startswith(("/js/", "/css/"))
        ):
            async def _send(message: Message) -> None:
                if message.get("type") == "http.response.start":
                    headers = MutableHeaders(scope=message)
                    headers["Cache-Control"] = "no-cache"
                await send(message)

            await self.app(scope, receive, _send)
        else:
            await self.app(scope, receive, send)


class CsrfMiddleware:
    """Cookie + 非安全方法统一校 Origin / Sec-Fetch-Site；缺头 fail-closed。

    会话/同源判定由装配层注入，core 不 import users/netutil。
    """

    def __init__(
        self,
        app: ASGIApp,
        writable_cookie: Predicate | None = None,
        origin_ok: Predicate | None = None,
    ) -> None:
        self.app = app
        self.writable_cookie = writable_cookie or (lambda scope: False)
        self.origin_ok = origin_ok or (lambda scope: False)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            method = str(scope.get("method") or "GET").upper()
            path = str(scope.get("path", ""))
            bearer = any(
                key == b"authorization"
                and value.decode("latin-1").strip().lower().startswith("bearer ")
                for key, value in scope.get("headers") or []
            )
            # 批注 PUT 的 CSRF 在复合依赖里按 Calibre → CSRF → 用户身份排序，
            # 全局中间件不能抢先返回 403（decisions/0087 §5.9）。
            annotation_put = method == "PUT" and path.startswith("/api/annotations/")
            if (
                method not in _SAFE_METHODS
                and path != "/api/login"
                and not bearer
                and not annotation_put
                and self.writable_cookie(scope)
                and not self.origin_ok(scope)
            ):
                resp = JSONResponse(
                    {"error": "csrf_rejected", "hint": "跨源请求被拒绝"},
                    status_code=403,
                )
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def body_limit_for(path: str) -> int | None:
    if any(path == p.rstrip("/") or path.startswith(p) for p in _NO_LIMIT_PREFIXES):
        return None
    for prefix, limit in _BODY_LIMITS:
        if path == prefix or path.startswith(prefix + "/"):
            return limit
    return _DEFAULT_BODY_LIMIT


class BodyLimitMiddleware:
    """限制非媒体请求体：超限 413，且不把 body 交给路由。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = str(scope.get("path", ""))
        limit = body_limit_for(path)
        if limit is None:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        raw_length = headers.get("content-length")
        if raw_length:
            try:
                if int(raw_length) > limit:
                    await self._too_large(scope, receive, send)
                    return
            except ValueError:
                pass

        chunks: list[bytes] = []
        total = 0
        while True:
            message = await receive()
            if message.get("type") == "http.disconnect":
                await self._replay(scope, [message], send)
                return
            body = message.get("body", b"") or b""
            total += len(body)
            if total > limit:
                await self._too_large(scope, receive, send)
                return
            chunks.append(body)
            if not message.get("more_body"):
                break

        buffered = b"".join(chunks)
        replayed = False

        async def _receive() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": buffered, "more_body": False}
            return await receive()

        await self.app(scope, _receive, send)

    async def _replay(self, scope: Scope, pending: list[Message], send: Send) -> None:
        queue = list(pending)

        async def _receive() -> Message:
            if queue:
                return queue.pop(0)
            return {"type": "http.disconnect"}

        await self.app(scope, _receive, send)

    @staticmethod
    async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
        resp = JSONResponse({"error": "payload_too_large"}, status_code=413)
        await resp(scope, receive, send)
