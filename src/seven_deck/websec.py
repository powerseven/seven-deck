"""FastAPI 层的两道窄中间件：CSRF 同源校验与请求体上限（decisions/0084）。

不引新依赖，也不改路由；只对「Cookie 认证 + 非安全方法」和「非媒体请求体」
生效。Bearer 路径（脚本/MCP/发布令牌）跳过 CSRF，因为浏览器不会自动附带它。
"""

from __future__ import annotations

from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from . import netutil, users

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
#: 发布/页面接口的上限放宽到 3 MiB：`pages.MAX_BYTES` 是 2 MiB，留 JSON/表单开销。
_BODY_LIMITS: tuple[tuple[str, int], ...] = (
    ("/api/publish", 3 * 1024 * 1024),
    ("/api/pages", 3 * 1024 * 1024),
)
_DEFAULT_BODY_LIMIT = 1024 * 1024
#: 媒体/上游自己管理的路径不设 deck 层上限（ABS 音频与自己的上传）。
_NO_LIMIT_PREFIXES = (
    "/audiobookshelf",
    "/socket.io",
    "/videos/",
    "/audio/",
    "/Items/",
    "/web/",
)


class CsrfMiddleware:
    """Cookie + 非安全方法统一校 Origin / Sec-Fetch-Site；缺头 fail-closed。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    @staticmethod
    def _writable_cookie(scope: Scope) -> bool:
        cookies = Request(scope).cookies
        claims = users.read_session_claims(cookies.get(users.COOKIE_NAME, ""))
        if claims and not claims.legacy and claims.aud == "session":
            user = users.find_user_by_id(claims.uid)
            if user and claims.epoch == users.session_epoch(user):
                return True
        # `deck_saved` 只在明确接受它的切人接口算凭据；别把普通接口的 401 变 403。
        if scope.get("path") == "/api/switch" and users.parse_saved(
            cookies.get(users.SAVED_COOKIE, "")
        ):
            return True
        return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            method = str(scope.get("method") or "GET").upper()
            path = scope.get("path", "")
            bearer = any(
                key == b"authorization"
                and value.decode("latin-1").strip().lower().startswith("bearer ")
                for key, value in scope.get("headers") or []
            )
            if (
                method not in _SAFE_METHODS
                and path != "/api/login"
                and not bearer
                and self._writable_cookie(scope)
                and not netutil.origin_ok(scope)
            ):
                resp = JSONResponse(
                    {"error": "csrf_rejected", "hint": "跨源请求被拒绝"},
                    status_code=403,
                )
                await resp(scope, receive, send)
                return
        await self.app(scope, receive, send)


def body_limit_for(path: str) -> int | None:
    """路径 → 上限字节数；None 表示不设 deck 层上限。"""
    if any(path == p.rstrip("/") or path.startswith(p) for p in _NO_LIMIT_PREFIXES):
        return None
    for prefix, limit in _BODY_LIMITS:
        if path == prefix or path.startswith(prefix + "/"):
            return limit
    return _DEFAULT_BODY_LIMIT


class BodyLimitMiddleware:
    """限制非媒体请求体：超限 413，且不把 body 交给路由。

    先看 `Content-Length`；没有/不超限时在中间件里按流读到上限以内再回放。
    这样即使路由用 `except Exception` 包住 `request.body()`，chunked 超限也不会
    被它吞成 400——413 在进入路由之前就已经决定。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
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
