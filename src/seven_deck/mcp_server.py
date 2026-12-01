"""MCP 的 stdio 入口：`uv run python -m seven_deck.mcp_server`。

HTTP 入口不在这个进程里单独监听，而是挂在 BFF 的 `/mcp` 上（见 decisions/0006）。
本模块只用于让本地客户端（Claude Desktop / OpenCode 等）以子进程方式拉起。
"""

from __future__ import annotations

from .mcp_tools import build_mcp_server


def main() -> None:
    build_mcp_server().run("stdio")


if __name__ == "__main__":
    main()
