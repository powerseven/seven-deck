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
        # 家庭令牌只走 /mcp/family；即使有人把 MCP_TOKEN 配成同值也不认。
        if value.strip().startswith("fmcp_"):
            return False
        return secrets.compare_digest(value.strip(), self.token)


FAMILY_MCP_PATH = "/mcp/family"


class FamilyMcpHttpMiddleware:
    """把 `/mcp/family` 交给家庭 MCP app，其余请求原样放行。

    与管理员 `/mcp` 互相独立：

    - 未启用 / 没有 app → 404（不存在「忘了配就等于匿名」）；
    - 只认 `Authorization: Bearer fmcp_...`，每个请求查一次库；
    - 撤销后下一次请求立即 401；
    - 不接受 query string token；
    - 管理员 `/mcp` 显式拒绝 `fmcp_` 前缀。
    """

    def __init__(self, app: Any, mcp_app: Any, enabled: bool) -> None:
        self.app = app
        self.mcp_app = mcp_app
        self.enabled = bool(enabled)

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path.rstrip("/") != FAMILY_MCP_PATH:
            await self.app(scope, receive, send)
            return
        if not self.enabled or self.mcp_app is None:
            response = JSONResponse(
                {"ok": False, "scope": "family", "error": "family_mcp_disabled"},
                status_code=404,
            )
            await response(scope, receive, send)
            return
        if not self._authorized(scope):
            response = JSONResponse(
                {
                    "ok": False,
                    "scope": "family",
                    "error": {"code": "unauthorized",
                              "message": "需要 Authorization: Bearer fmcp_..."},
                },
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="seven-deck-family"'},
            )
            await response(scope, receive, send)
            return
        inner = dict(scope)
        inner["path"] = FAMILY_MCP_PATH
        inner["raw_path"] = FAMILY_MCP_PATH.encode()
        await self.mcp_app(inner, receive, send)

    def _authorized(self, scope: dict) -> bool:
        from .services import family_tokens

        header = Headers(scope=scope).get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            return False
        # 显式只接受 fmcp_ 命名空间；管理员 MCP_TOKEN 一律不认。
        return family_tokens.resolve(value.strip()) is not None
