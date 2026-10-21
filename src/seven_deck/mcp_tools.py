from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .config import settings
from .probe import probe_health
from .registry import health_targets, load_services
from .search import search_all
from .snapshot import get_snapshot

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

INSTRUCTIONS = """\
Seven's Deck 是 NAS 的驾驶舱。这里的工具只读，不会改动任何服务状态。

数据来自四个适配器（Emby / Audiobookshelf / Calibre-Web / qBittorrent），
任一服务不可用时对应部分会降级，并在 degraded / sources 里说明原因，不会让整次调用失败。

使用建议：
- 想知道「现在有什么要紧事」→ get_brief
- 想知道「上次看到哪、点哪里继续」→ list_resume
- 想知道「库里有没有某本书/某部电影」→ search_library
- 想知道「NAS 上有什么服务、地址是什么」→ list_services
- 想知道「谁在线」→ check_health
- 需要一次拿全量 → get_deck
"""


def _failure(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def build_mcp_server() -> MCPServer:
    """构造只读 MCP 服务。HTTP 与 stdio 两种入口共用这一份工具定义。"""
    server: MCPServer = MCPServer(
        name="seven-deck",
        title="Seven's Deck",
        version="0.2.0",
        instructions=INSTRUCTIONS,
    )

    @server.tool(
        name="get_brief",
        title="今日简报",
        description=(
            "读取首页的今日简报快照：一句 lead、在线数据源数、最多 5 条带证据的信号，"
            "以及降级的服务。简报由规则生成，每个数字都来自对应服务的原始响应。"
        ),
        annotations=READ_ONLY,
    )
    async def get_brief(force_refresh: bool = False) -> dict[str, Any]:
        try:
            payload = await get_snapshot(force=force_refresh)
        except Exception as exc:  # noqa: BLE001 - 工具层永远返回结构化结果
            return _failure(exc)
        brief = dict(payload["brief"])
        brief["cached"] = payload["meta"]["cached"]
        return {"ok": True, **brief}

    @server.tool(
        name="list_resume",
        title="继续观看 / 收听",
        description=(
            "列出每个「服务 × 媒体类型」最近一条续播卡（最多 3 条），"
            "含标题、进度、位置与可直达条目的 deep_link。"
            "progress 为 null 表示该服务不提供秒级进度（例如 Emby 音频），不要当成 0%。"
        ),
        annotations=READ_ONLY,
    )
    async def list_resume(force_refresh: bool = False) -> dict[str, Any]:
        try:
            payload = await get_snapshot(force=force_refresh)
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)
        items = payload["resume"]
        return {"ok": True, "count": len(items), "items": items}

    @server.tool(
        name="list_services",
        title="服务目录",
        description=(
            "列出 services.yaml 里的服务卡片：名称、用途、分组、公网地址。"
            "可按 group 过滤（如「媒体」「下载」「AI」「工具」「系统」「外网」）。"
            "不探测在线状态；需要状态请用 check_health。"
        ),
        annotations=READ_ONLY,
    )
    async def list_services(group: str | None = None) -> dict[str, Any]:
        try:
            cards = [c.to_dict() for c in load_services()]
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)
        if group:
            cards = [c for c in cards if c["group"] == group]
        groups = sorted({c["group"] for c in cards})
        return {"ok": True, "count": len(cards), "groups": groups, "services": cards}

    @server.tool(
        name="check_health",
        title="服务在线状态",
        description=(
            "实时探测各内部服务的健康端点（60 秒缓存）。"
            "401/403 也算在线，因为服务活着只是需要身份校验；只有连接失败或 5xx 才算离线。"
            "外网收藏不参与探测。"
        ),
        annotations=READ_ONLY,
    )
    async def check_health() -> dict[str, Any]:
        try:
            targets = health_targets()
            up = await probe_health(settings, targets)
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)
        names = {c.id: c.name for c in load_services()}
        online = sum(1 for value in up.values() if value)
        return {
            "ok": True,
            "summary": f"{online} / {len(up)} 在线" if up else "未配置可探测的服务",
            "up": {names.get(sid, sid): value for sid, value in up.items()},
        }

    @server.tool(
        name="search_library",
        title="跨库搜索",
        description=(
            "按关键词搜 Emby（影视/剧集/音乐）、Audiobookshelf（有声书/播客）、"
            "Calibre-Web（电子书）三个库，返回统一格式的条目与直达链接。"
            "limit 是**每个库**的条数上限；某个库查不到或挂了会在 errors 里说明，不影响其他库。"
            "注意：Calibre 的链接需要该站点已登录（未登录会跳登录页），其余两个库的链接可直接打开。"
        ),
        annotations=READ_ONLY,
    )
    async def search_library(
        query: str, limit: int = 10, source: str | None = None
    ) -> dict[str, Any]:
        try:
            return await search_all(query, limit=limit, source=source)
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)

    @server.tool(
        name="get_deck",
        title="完整快照",
        description=(
            "一次返回 /api/deck 的完整快照：brief、resume、services、meta。"
            "meta.sources 里有每个数据源是否成功、条数和错误；meta.cached 表示是否命中快照缓存。"
        ),
        annotations=READ_ONLY,
    )
    async def get_deck(force_refresh: bool = False) -> dict[str, Any]:
        try:
            payload = await get_snapshot(force=force_refresh)
        except Exception as exc:  # noqa: BLE001
            return _failure(exc)
        return {"ok": True, **payload}

    return server
