from __future__ import annotations

import asyncio
from typing import Any

from .adapters.abs import AbsAdapter
from .adapters.calibre import CalibreAdapter
from .adapters.emby import EmbyAdapter
from .config import settings
from .models import SearchHit

# 只有这三个库能搜。qBittorrent 没有内容检索的意义，不进搜索。
SEARCHABLE: dict[str, type] = {
    "emby": EmbyAdapter,
    "abs": AbsAdapter,
    "calibre": CalibreAdapter,
}


async def search_all(query: str, limit: int = 10, source: str | None = None) -> dict[str, Any]:
    """跨库搜索。任一库失败只影响该库，其余照常返回（AGENTS.md 硬规则 3）。"""
    query = (query or "").strip()
    if not query:
        return {"ok": True, "query": query, "count": 0, "hits": [], "errors": [], "note": "关键词为空"}

    if source:
        if source not in SEARCHABLE:
            return {
                "ok": False,
                "query": query,
                "count": 0,
                "hits": [],
                "errors": [{"source": source, "error": f"未知来源，可选：{', '.join(SEARCHABLE)}"}],
            }
        names = [source]
    else:
        names = list(SEARCHABLE)

    adapters = {name: SEARCHABLE[name](settings) for name in names}
    raw = await asyncio.gather(
        *(adapters[name].search(query, limit) for name in names), return_exceptions=True
    )

    hits: list[SearchHit] = []
    errors: list[dict[str, str]] = []
    for name, item in zip(names, raw):
        if isinstance(item, Exception):
            errors.append({"source": name, "error": f"{type(item).__name__}: {item}"})
            continue
        hits.extend(item)

    return {
        "ok": True,
        "query": query,
        "count": len(hits),
        "limit_per_source": limit,
        "hits": [h.to_dict() for h in hits],
        "errors": errors,
    }
