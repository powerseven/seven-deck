from __future__ import annotations

import asyncio
import time

import httpx

from .config import Settings
from .adapters.base import make_client
from .repository import state as state_repo

PROBE_TTL = 60.0


async def _probe_one(client, url: str) -> dict:
    """单点探测：返回 {up, status}。401/403 说明服务活着，仍算在线。"""
    try:
        resp = await asyncio.wait_for(client.get(url, timeout=4.0), timeout=4.2)
    except (asyncio.TimeoutError, httpx.TimeoutException):
        return {"up": False, "status": "timeout"}
    except Exception:  # noqa: BLE001 - 连不上/解析失败都归 down
        return {"up": False, "status": "down"}
    up = resp.status_code < 500
    return {"up": up, "status": "up" if up else "down"}


async def probe_status(st: Settings, targets: dict[str, str]) -> dict[str, dict]:
    """带状态的探测结果；保留 60s TTL 缓存。

    返回 {id: {"up": bool, "status": "up|down|timeout", "checked_at": float}}。
    旧缓存行（status='') 按 up 布尔回退，未知不会显示成在线。
    """
    now = time.time()
    ids = list(targets.keys())
    if not ids:
        return {}
    cached = state_repo.probe_get_status()
    if all(key in cached and now - cached[key]["checked_at"] < PROBE_TTL for key in ids):
        return {key: cached[key] for key in ids}

    async with make_client(st) as client:
        results = await asyncio.gather(*(_probe_one(client, targets[i]) for i in ids))

    data = {
        key: {**item, "checked_at": now}
        for key, item in zip(ids, results)
    }
    state_repo.probe_put_many(data, checked_at=now)
    return data


async def _probe(client, url: str) -> bool:
    """旧接口的单点探测；保留函数名供既有调用/测试替换。"""
    return bool((await _probe_one(client, url)).get("up"))


async def probe_health(st: Settings, targets: dict[str, str]) -> dict[str, bool]:
    """旧接口：只要在线布尔。保留原有 60s TTL 缓存语义。"""
    now = time.time()
    ids = list(targets.keys())
    if not ids:
        return {}
    cached = state_repo.probe_get_status()
    if all(key in cached and now - cached[key]["checked_at"] < PROBE_TTL for key in ids):
        return {key: bool(cached[key]["up"]) for key in ids}

    async with make_client(st) as client:
        results = await asyncio.gather(*(_probe(client, targets[i]) for i in ids))

    data = dict(zip(ids, results))
    state_repo.probe_put_many(data, checked_at=now)
    return data
