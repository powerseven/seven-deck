"""MCP HTTP 装配（decisions/0006/0087）。"""

from __future__ import annotations

from ..services.mcp import build_mcp_server


def build_mcp_app(token: str):
    """有 token 时返回 (app, session_manager)，否则 (None, None)。"""
    if not token:
        return None, None
    mcp = build_mcp_server()
    app = mcp.streamable_http_app(streamable_http_path="/mcp", host="0.0.0.0")
    return app, mcp.session_manager
