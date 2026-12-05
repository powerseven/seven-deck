"""MCP 的 stdio 入口：`uv run python -m seven_deck.mcp_server`。

HTTP 入口不在这个进程里单独监听，而是挂在 BFF 的 `/mcp` 上（见 decisions/0006）。
本模块只用于让本地客户端（Claude Desktop / OpenCode 等）以子进程方式拉起。
"""

from __future__ import annotations

import sys

from . import db
from .mcp_tools import build_mcp_server


def main() -> None:
    report = db.initialize()
    # stdout 是 MCP 协议；路径只写 stderr，方便确认三个写者同库。
    print(f"state db: {db.db_path().resolve()} (v{report.get('version')})", file=sys.stderr)
    build_mcp_server().run("stdio")


if __name__ == "__main__":
    main()
