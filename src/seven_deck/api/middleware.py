"""HTTP 边界上的 API 专用门禁（decisions/0077/0087）。"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .deps import current_user, denied_user, music_emby_uid


class MusicGateMiddleware:
    """`/api/music/*` 必须有 Emby 身份；`/context` 例外，用于说明还没绑。"""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path", ""))
            if path.startswith("/api/music/") and path != "/api/music/context":
                user = current_user(Request(scope, receive))
                if user is None:
                    resp = denied_user()
                elif not music_emby_uid(user):
                    resp = JSONResponse(
                        {"ok": False, "error": "emby_not_bound",
                         "hint": "请先用 Emby 账号登录后再听"},
                        status_code=403,
                    )
                else:
                    resp = None
                if resp is not None:
                    await resp(scope, receive, send)
                    return
        await self.app(scope, receive, send)
