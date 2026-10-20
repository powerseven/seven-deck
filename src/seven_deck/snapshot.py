from __future__ import annotations

import asyncio
import time
from typing import Any

from .adapters.abs import AbsAdapter
from .adapters.calibre import CalibreAdapter
from .adapters.emby import EmbyAdapter
from .adapters.qbittorrent import QBittorrentAdapter
from .brief import build_brief, display
from .config import settings
from .models import AdapterResult, ResumeItem
from .registry import load_services

ADAPTERS = (EmbyAdapter, AbsAdapter, CalibreAdapter, QBittorrentAdapter)

_state: dict[str, Any] = {"ts": 0.0, "payload": None}
_lock = asyncio.Lock()


async def collect_results(adapters: tuple[type, ...] = ADAPTERS) -> list[AdapterResult]:
    """并行跑适配器。单个适配器抛异常只降级这一条，不让整页失败（AGENTS.md 不变量 3）。"""
    instances = [cls(settings) for cls in adapters]
    raw = await asyncio.gather(*(a.run() for a in instances), return_exceptions=True)
    results: list[AdapterResult] = []
    for adapter, item in zip(instances, raw):
        if isinstance(item, Exception):
            results.append(
                AdapterResult(name=adapter.name, ok=False, error=f"{type(item).__name__}: {item}")
            )
        else:
            results.append(item)
    return results


def pick_latest(results: list[AdapterResult]) -> list[ResumeItem]:
    """每类只取最近一条（decisions/0003 修订版）。

    类别 = (服务, 媒体类型)。各服务的列表本身已按最近时间倒序，
    所以「第一个」就是最近的那条，不需要二次排序。
    """
    emby = next((r for r in results if r.name == "emby"), None)
    abs_ = next((r for r in results if r.name == "abs"), None)
    emby_items = emby.items if emby else []
    abs_items = abs_.items if abs_ else []

    groups: list[list[ResumeItem]] = [
        [i for i in emby_items if i.kind == "video"],
        [i for i in emby_items if i.kind == "audio"],
        [i for i in abs_items if i.kind == "audio"],
    ]
    return [g[0] for g in groups if g]


async def build_payload(adapters: tuple[type, ...] = ADAPTERS) -> dict:
    results = await collect_results(adapters)
    resumes = pick_latest(results)
    in_progress = sum(r.in_progress for r in results)
    services = load_services()

    return {
        "brief": build_brief(results, resumes, in_progress),
        "resume": [r.to_dict() for r in resumes],
        "services": [s.to_dict() for s in services],
        "meta": {
            "sources": [
                {"name": display(r.name), "ok": r.ok, "items": len(r.items), "error": r.error}
                for r in results
            ],
            "cached": False,
        },
    }


async def get_snapshot(force: bool = False, adapters: tuple[type, ...] = ADAPTERS) -> dict:
    """首页快照的唯一入口。HTTP 与 MCP 共用同一份缓存，避免两套口径（见 decisions/0006）。"""
    now = time.time()
    async with _lock:
        fresh = _state["payload"] is not None and (now - float(_state["ts"]) < settings.cache_ttl)
        if fresh and not force:
            payload = dict(_state["payload"])
            payload["meta"] = {**payload["meta"], "cached": True}
            return payload

        payload = await build_payload(adapters)
        _state["ts"] = time.time()
        _state["payload"] = payload
        return payload
