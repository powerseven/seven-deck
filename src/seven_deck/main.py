from __future__ import annotations

import asyncio
import time

import uvicorn
from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .adapters.abs import AbsAdapter
from .adapters.calibre import CalibreAdapter
from .adapters.emby import EmbyAdapter
from .adapters.qbittorrent import QBittorrentAdapter
from .brief import build_brief, display
from .config import ROOT, settings
from .models import AdapterResult, ResumeItem
from .probe import probe_health
from .registry import health_targets, load_services

ADAPTERS = (EmbyAdapter, AbsAdapter, CalibreAdapter, QBittorrentAdapter)

app = FastAPI(title="Seven's Deck", version="0.1.0", docs_url=None, redoc_url=None)

_state: dict[str, object] = {"ts": 0.0, "payload": None}
_lock = asyncio.Lock()


async def _collect() -> list[AdapterResult]:
    instances = [cls(settings) for cls in ADAPTERS]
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


async def build_payload() -> dict:
    results = await _collect()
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


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True, "version": app.version}


@app.get("/api/health/services")
async def service_health() -> dict:
    """健康点单独一个接口，避免内网不可达的服务拖慢首屏（见 decisions/0001 风险项）。"""
    try:
        result = await probe_health(settings, health_targets())
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "up": {}}
    return {"ok": True, "up": result}


@app.get("/api/deck")
async def deck(force: int = Query(0, ge=0, le=1)) -> JSONResponse:
    now = time.time()
    async with _lock:
        fresh = _state["payload"] is not None and (now - float(_state["ts"]) < settings.cache_ttl)
        if fresh and not force:
            payload = dict(_state["payload"])  # type: ignore[arg-type]
            payload["meta"] = {**payload["meta"], "cached": True}
            return JSONResponse(payload)

        payload = await build_payload()
        _state["ts"] = time.time()
        _state["payload"] = payload
        return JSONResponse(payload)


web_dir = ROOT / "web"
if web_dir.exists():
    app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")


def run() -> None:
    uvicorn.run(app, host="0.0.0.0", port=settings.port, log_level="info")


if __name__ == "__main__":
    run()
