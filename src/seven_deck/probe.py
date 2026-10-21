from __future__ import annotations

import asyncio
import time

from .config import Settings
from .adapters.base import make_client

_cache: dict[str, object] = {"ts": 0.0, "data": {}}
PROBE_TTL = 60.0


async def _probe(client, url: str) -> bool:
    try:
        resp = await client.get(url, timeout=4.0)
        # 401/403 说明服务活着只是要身份校验，仍算在线
        return resp.status_code < 500
    except Exception:
        return False


async def probe_health(st: Settings, targets: dict[str, str]) -> dict[str, bool]:
    now = time.time()
    if now - float(_cache["ts"]) < PROBE_TTL and _cache["data"]:
        return dict(_cache["data"])  # type: ignore[arg-type]

    async with make_client(st) as client:
        ids = list(targets.keys())
        results = await asyncio.gather(*(_probe(client, targets[i]) for i in ids))

    data = dict(zip(ids, results))
    _cache["ts"] = now
    _cache["data"] = data
    return data
