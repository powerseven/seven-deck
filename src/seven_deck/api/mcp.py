"""MCP HTTP 装配（decisions/0006/0087/0098）。"""

from __future__ import annotations

from ..services.mcp import build_mcp_server


def build_mcp_app(token: str):
    """有 token 时返回 (app, session_manager)，否则 (None, None)。"""
    if not token:
        return None, None
    mcp = build_mcp_server()
    app = mcp.streamable_http_app(streamable_http_path="/mcp", host="0.0.0.0")
    return app, mcp.session_manager


def build_family_mcp_app():
    """家庭 MCP 独立实例；开关由调用方控制，未启用时不构造。"""
    from ..mcp_family import build_family_mcp_server

    mcp = build_family_mcp_server()
    app = mcp.streamable_http_app(streamable_http_path="/mcp/family", host="0.0.0.0")
    return app, mcp.session_manager
