from __future__ import annotations

import secrets
from typing import Any

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

MCP_PATH = "/mcp"


class McpHttpMiddleware:
    """把 `/mcp` 交给 MCP 的 Streamable HTTP app，其余请求原样放行。

    不用 `app.mount` 有两个原因：
    1. 挂载点会按前缀改写 path，MCP app 内部路由是 `/mcp`，需要额外对齐；
    2. `/mcp` 与 `/mcp/` 在部分客户端里写法不一致，这里统一成同一个路径。

    身份校验用静态 Bearer token（`MCP_TOKEN`）。token 未配置时 `/mcp` 明确返回 404，
    不存在「忘了配就等于公开」的路径。
    """

    def __init__(self, app: Any, mcp_app: Any, token: str) -> None:
        self.app = app
        self.mcp_app = mcp_app
        self.token = token

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        if path.rstrip("/") != MCP_PATH:
            await self.app(scope, receive, send)
            return

        if not self.token or self.mcp_app is None:
            response = JSONResponse(
                {"error": "mcp_disabled", "hint": "配置 MCP_TOKEN 后重启服务"},
                status_code=404,
            )
            await response(scope, receive, send)
            return

        if not self._authorized(scope):
            response = JSONResponse(
                {"error": "unauthorized", "hint": "需要 Authorization: Bearer <MCP_TOKEN>"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="seven-deck"'},
            )
            await response(scope, receive, send)
            return

        # 统一到 MCP app 自己声明的路由，避免 `/mcp` 与 `/mcp/` 两种写法落到 307。
        inner = dict(scope)
        inner["path"] = MCP_PATH
        inner["raw_path"] = MCP_PATH.encode()
        await self.mcp_app(inner, receive, send)

    def _authorized(self, scope: dict) -> bool:
        header = Headers(scope=scope).get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not value:
            return False
        return secrets.compare_digest(value.strip(), self.token)
