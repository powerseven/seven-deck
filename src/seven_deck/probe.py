from __future__ import annotations

import asyncio
import time

from .config import Settings
from .adapters.base import make_client
from .repository import state as state_repo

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
    ids = list(targets.keys())
    if not ids:
        return {}
    cached = state_repo.probe_get_all()
    if all(
        key in cached and now - cached[key][1] < PROBE_TTL for key in ids
    ):
        return {key: cached[key][0] for key in ids}

    async with make_client(st) as client:
        results = await asyncio.gather(*(_probe(client, targets[i]) for i in ids))

    data = dict(zip(ids, results))
    state_repo.probe_put_many(data, checked_at=now)
    return data
