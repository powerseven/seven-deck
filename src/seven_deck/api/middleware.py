"""HTTP 边界上的 API 专用门禁（decisions/0077/0087）。"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from .deps import current_user, denied_user, music_effective_uid


class MusicGateMiddleware:
    """`/api/music/*` 必须能定位到一个 Emby 视角。

    本人绑定优先；没绑但 Emby 已配好且有家庭默认 uid 时放行到家庭库
    （decisions/0088）。两样都没有返回 403，页面据此显示绑定表单，
    不能出现「gate 隐藏 + 接口 403 + 空库」（评审 P1-1）。
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path", ""))
            if path.startswith("/api/music/") and path != "/api/music/context":
                user = current_user(Request(scope, receive))
                if user is None:
                    resp = denied_user()
                elif not music_effective_uid(user):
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
