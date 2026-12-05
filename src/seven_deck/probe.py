"""上游健康探测与逐服务登记（decisions/0085）。

`probe_health(st, targets)` 的签名与返回类型保持不变：`ask.py`、`mcp_tools.py`、
`main.py` 和 `tests/test_mcp.py` 的 monkeypatch 都依赖它。新增的 `probe_health_now`
用于 ready / 管理员强制刷新；探测结果同时写进内存登记，供 `/api/health/services`
展示 `last_success_at` / `last_error_code` / `latency_ms`。
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime
from typing import Any

import httpx

from .adapters.base import make_client
from .config import Settings
from .observability import redact_text

PROBE_TTL = 60.0

_cache: dict[str, Any] = {"ts": 0.0, "data": {}, "details": {}, "fingerprint": ()}
_registry: dict[str, dict[str, Any]] = {}
_last_cached = False


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _error_code(exc: Exception) -> str:
    if isinstance(exc, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(exc, httpx.ReadTimeout):
        return "read_timeout"
    if isinstance(exc, httpx.ConnectError):
        return "connect_error"
    name = type(exc).__name__
    # CamelCase -> snake_case；保留短类名，不把异常消息带出去。
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()[:40]


def _clean_error(message: str) -> str:
    # 异常消息里常带完整 URL；管理员看 target 就够了，错误信息里不再重复。
    message = re.sub(r"https?://\S+", "[url]", message or "")
    return redact_text(message)[:200]


def _register(
    service_id: str,
    target: str,
    ok: bool,
    latency_ms: int,
    error_code: str | None,
    error: str | None,
) -> None:
    entry = _registry.setdefault(service_id, {})
    checked = _now_iso()
    entry.update(
        {
            "id": service_id,
            "ok": ok,
            "latency_ms": latency_ms,
            "target": target,
            "last_error_code": error_code,
            "last_error": error,
            "checked_at": checked,
        }
    )
    if ok:
        entry["last_success_at"] = checked
        entry["last_error_code"] = None
        entry["last_error"] = None


async def _probe(client, url: str) -> bool:
    """旧内部辅助（部分调用方/测试按名字用）：只回答这一轮通没通。"""
    try:
        resp = await client.get(url, timeout=4.0)
        return resp.status_code < 500
    except Exception:  # noqa: BLE001
        return False


async def _one(
    client: httpx.AsyncClient, service_id: str, url: str, timeout: float
) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        resp = await client.get(url, timeout=timeout)
        latency = round((time.perf_counter() - started) * 1000)
        # 401/403 说明服务活着只是要身份校验；5xx 才算失败。
        if resp.status_code < 500:
            _register(service_id, url, True, latency, None, None)
            return {
                "id": service_id,
                "ok": True,
                "latency_ms": latency,
                "last_success_at": _registry[service_id].get("last_success_at"),
                "last_error": None,
                "last_error_code": None,
                "target": url,
            }
        code = f"http_{resp.status_code}"
        _register(service_id, url, False, latency, code, f"HTTP {resp.status_code}")
        return {
            "id": service_id,
            "ok": False,
            "latency_ms": latency,
            "last_success_at": _registry[service_id].get("last_success_at"),
            "last_error": f"HTTP {resp.status_code}",
            "last_error_code": code,
            "target": url,
        }
    except Exception as exc:  # noqa: BLE001 - 探测失败是正常结果，不是异常
        latency = round((time.perf_counter() - started) * 1000)
        code = _error_code(exc)
        message = _clean_error(str(exc))
        _register(service_id, url, False, latency, code, message)
        return {
            "id": service_id,
            "ok": False,
            "latency_ms": latency,
            "last_success_at": _registry[service_id].get("last_success_at"),
            "last_error": message,
            "last_error_code": code,
            "target": url,
        }


def _fingerprint(targets: dict[str, str]) -> tuple:
    return tuple(sorted((str(k), str(v)) for k, v in targets.items()))


async def _run_probes(
    st: Settings, targets: dict[str, str], timeout: float
) -> tuple[dict[str, bool], dict[str, dict[str, Any]]]:
    ids = list(targets)
    if not ids:
        return {}, {}
    async with make_client(st) as client:
        rows = await asyncio.gather(
            *(_one(client, sid, targets[sid], timeout) for sid in ids)
        )
    data = {row["id"]: bool(row["ok"]) for row in rows}
    details = {row["id"]: row for row in rows}
    return data, details


async def probe_one(
    st: Settings, service_id: str, url: str, timeout: float = 2.0
) -> dict[str, Any]:
    """探测单个上游并写登记（测试/管理员刷新复用）。"""
    async with make_client(st) as client:
        return await _one(client, service_id, url, timeout)


async def probe_health(st: Settings, targets: dict[str, str]) -> dict[str, bool]:
    """页面/MCP 的常规探测，保留 60 秒缓存与 4 秒超时（旧签名不变）。"""
    global _last_cached
    now = time.time()
    fp = _fingerprint(targets)
    if (
        now - float(_cache["ts"]) < PROBE_TTL
        and _cache["data"]
        and _cache["fingerprint"] == fp
    ):
        _last_cached = True
        return dict(_cache["data"])  # type: ignore[arg-type]

    data, details = await _run_probes(st, targets, timeout=4.0)
    _cache.update(
        {"ts": time.time(), "data": data, "details": details, "fingerprint": fp}
    )
    _last_cached = False
    return data


async def probe_health_now(st: Settings, targets: dict[str, str]) -> dict[str, bool]:
    """绕过缓存强制探测（ready / 管理员 ?refresh=1），2 秒、不重试。

    只更新逐服务登记，**不写 `_cache`**：ready 每次只探 `abs` 等子集，若把
    指纹改成子集，页面下一次 `probe_health(全部)` 会把 60 秒缓存判为失效，
    一边放大上游请求，一边让 services 频繁冷探测。
    """
    global _last_cached
    data, details = await _run_probes(st, targets, timeout=2.0)
    _last_cached = False
    return data


def details() -> dict[str, dict[str, Any]]:
    """最近一次登记（每个服务保留自己的 last_success_at）。"""
    return {sid: dict(row) for sid, row in _registry.items()}


def cached_details() -> dict[str, dict[str, Any]]:
    """逐服务最近登记快照。

    直接从 `_registry` 取而不是复用某一轮的 details 快照：ready 与 services
    可能并发，按服务取最新值既不会丢字段，也不会被另一条探测路径覆盖成子集。
    """
    return {sid: dict(row) for sid, row in _registry.items()}


def cache_age() -> float:
    return max(0.0, time.time() - float(_cache["ts"]))


def last_cached() -> bool:
    return bool(_last_cached)


def reset_state() -> None:
    global _last_cached
    _cache.update({"ts": 0.0, "data": {}, "details": {}, "fingerprint": ()})
    _registry.clear()
    _last_cached = False
