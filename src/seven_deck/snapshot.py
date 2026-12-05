from __future__ import annotations

import asyncio
import time
from typing import Any

from .adapters.abs import AbsAdapter
from .adapters.calibre import CalibreAdapter
from .adapters.emby import EmbyAdapter
from .adapters.nba import NbaAdapter
from .adapters.qbittorrent import QBittorrentAdapter
from .brief import build_brief, display
from .config import settings
from .models import AdapterResult, ResumeItem
from .registry import load_services

ADAPTERS = (EmbyAdapter, AbsAdapter, CalibreAdapter, QBittorrentAdapter, NbaAdapter)

# 按「绑定」分开缓存：key 是绑定的指纹。全局（管理员默认）固定为 "default"。
_state: dict[str, dict[str, Any]] = {}
_lock = asyncio.Lock()


def last_success_at() -> float | None:
    """进程内最近一次成功快照的时间（epoch 秒）。从未成功 → None。

    快照不落盘（硬规则 4 的缓存是进程内 `_state`），所以这里不伪造
    `.data/brief.json` 的文件年龄。
    """
    values: list[float] = []
    for entry in _state.values():
        if not isinstance(entry, dict):
            continue
        try:
            values.append(float(entry.get("ts") or 0.0))
        except (TypeError, ValueError):
            continue
    return max(values) if values else None


def binding_key(binding: dict[str, str] | None) -> str:
    """绑定指纹：`emby:<id>|abs:<id>`；没绑定（缺省）就是 "default"。"""
    if not binding:
        return "default"
    parts = [f"{k}:{v}" for k, v in sorted(binding.items()) if v]
    return "|".join(parts) or "default"


async def collect_results(
    adapters: tuple[type, ...] = ADAPTERS, overrides: dict[str, str] | None = None
) -> list[AdapterResult]:
    """并行跑适配器。单个适配器抛异常只降级这一条，不让整页失败（AGENTS.md 硬规则 3）。

    `overrides` 传入某个人绑定的应用用户 id（如 `{"emby": "xxx"}`），
    适配器就会取**这个人**的进度，而不是管理员默认的。
    """
    instances = [cls(settings, overrides) for cls in adapters]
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


async def build_payload(
    adapters: tuple[type, ...] = ADAPTERS, binding: dict[str, str] | None = None
) -> dict:
    overrides = {k: str(v) for k, v in (binding or {}).items() if v}
    results = await collect_results(adapters, overrides)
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


async def get_snapshot(
    force: bool = False,
    adapters: tuple[type, ...] = ADAPTERS,
    binding: dict[str, str] | None = None,
) -> dict:
    """首页快照的唯一入口。HTTP 与 MCP 共用同一份缓存，避免两套算法（见 decisions/0006）。

    `binding` 传某个账号绑定的应用用户 id 时，返回**那个人**的续播与简报；
    不传（缺省）就是管理员默认。两种缓存分开，互不串味（decisions/0011）。
    """
    key = binding_key(binding)
    now = time.time()
    async with _lock:
        entry = _state.get(key)
        fresh = entry is not None and (now - float(entry["ts"]) < settings.cache_ttl)
        if fresh and not force:
            payload = dict(entry["payload"])
            payload["meta"] = {**payload["meta"], "cached": True}
            return payload

        payload = await build_payload(adapters, binding)
        _state[key] = {"ts": time.time(), "payload": payload}
        return payload
