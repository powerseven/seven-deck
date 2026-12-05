"""深度健康检查（decisions/0085）。

`/api/health` 只回答“进程还活着吗”；这里的函数服务 `/api/health/ready`：
本机检查各自独立、任何一项失败只记 degraded，整体 HTTP 永远 200。
公开响应只给状态与脱敏后的短细节，不给探测地址、凭据或异常消息。
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import threading
import time
import uuid
import weakref
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from . import probe as probe_mod
from . import snapshot, vault
from .audit import data_dir
from .config import Settings
from .observability import redact_text
from .registry import health_targets

#: ready 是公开端点：结果做 2–5 秒 single-flight 缓存。缓存只保存已经算完的
#: 响应（永远 HTTP 200 的 body），不缓存异常；锁按事件循环分开，避免 TestClient/
#: uvicorn 多个循环共用一把 Lock 时出现 loop-bound 错误。
_READY_CACHE_LOCK = threading.Lock()
_READY_CACHE: dict[str, Any] | None = None
_READY_CACHE_AT = 0.0
_READY_CACHE_KEY: tuple[Any, ...] | None = None
_READY_LOCKS: "weakref.WeakKeyDictionary[Any, asyncio.Lock]" = weakref.WeakKeyDictionary()


def _ready_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _READY_CACHE_LOCK:
        lock = _READY_LOCKS.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            _READY_LOCKS[loop] = lock
        return lock


def _ready_ttl(st: Settings) -> int:
    try:
        return max(0, int(getattr(st, "ready_cache_seconds", 3) or 0))
    except (TypeError, ValueError):
        return 3


def _ready_cache_key(st: Settings) -> tuple[Any, ...]:
    """配置/上游目标变化时不得复用旧结果；生产配置静态，测试可改 settings。"""
    try:
        targets = tuple(sorted(health_targets().items()))
    except Exception:  # noqa: BLE001 - 目标读不到也要能返回 ready
        targets = ()
    return (
        tuple(_ready_ids(st)),
        targets,
        os.getenv("DECK_DATA_DIR", ""),
        str(getattr(st, "disk_path", "") or ""),
        int(getattr(st, "disk_free_percent", 10) or 0),
        int(getattr(st, "snapshot_max_age_seconds", 86400) or 0),
        str(getattr(st, "backup_status_file", "") or ""),
        int(getattr(st, "backup_max_age_hours", 36) or 0),
        int(getattr(st, "ready_check_timeout_seconds", 2) or 0),
    )


def _cache_get(key: tuple[Any, ...], ttl: int) -> dict[str, Any] | None:
    with _READY_CACHE_LOCK:
        if _READY_CACHE is None or _READY_CACHE_KEY != key:
            return None
        if time.monotonic() - _READY_CACHE_AT >= ttl:
            return None
        return _READY_CACHE


def _cache_set(key: tuple[Any, ...], data: dict[str, Any]) -> None:
    global _READY_CACHE, _READY_CACHE_AT, _READY_CACHE_KEY
    with _READY_CACHE_LOCK:
        _READY_CACHE = data
        _READY_CACHE_AT = time.monotonic()
        _READY_CACHE_KEY = key


def reset_readiness_cache() -> None:
    """测试隔离用；生产没有调用点。"""
    global _READY_CACHE, _READY_CACHE_AT, _READY_CACHE_KEY
    with _READY_CACHE_LOCK:
        _READY_CACHE = None
        _READY_CACHE_AT = 0.0
        _READY_CACHE_KEY = None


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _detail(exc: Exception) -> str:
    return type(exc).__name__


def check_db(path: Path | None = None) -> dict[str, Any]:
    """JSON 状态存储的可写探针：写 → fsync → 读回 → 原子改名 → 删除。"""
    started = time.perf_counter()
    tmp: Path | None = None
    renamed: Path | None = None
    try:
        base = Path(path) if path is not None else data_dir()
        token = uuid.uuid4().hex
        tmp = base / f".health-{token}.json"
        renamed = base / f".health-{token}.done.json"
        base.mkdir(parents=True, exist_ok=True)
        with tmp.open("w", encoding="utf-8") as handle:
            json.dump({"ok": True, "ts": time.time()}, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        if json.loads(tmp.read_text(encoding="utf-8")).get("ok") is not True:
            raise RuntimeError("json store read-back mismatch")
        os.replace(tmp, renamed)
        renamed.unlink()
        return {
            "status": "ok",
            "kind": "json_store",
            "latency_ms": round((time.perf_counter() - started) * 1000),
        }
    except Exception as exc:  # noqa: BLE001 - 单项失败不能拖垮整个 ready
        return {
            "status": "degraded",
            "kind": "json_store",
            "latency_ms": round((time.perf_counter() - started) * 1000),
            "detail": _detail(exc),
        }
    finally:
        for leftover in (tmp, renamed):
            if leftover is None:
                continue
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass


def check_data_dir(path: Path | None = None) -> dict[str, Any]:
    try:
        base = Path(path) if path is not None else data_dir()
        base.mkdir(parents=True, exist_ok=True)
        if not base.is_dir():
            raise NotADirectoryError(str(base))
        if not os.access(base, os.W_OK):
            raise PermissionError(str(base))
        usage = shutil.disk_usage(base)
        free_percent = round(usage.free / usage.total * 100, 2) if usage.total else 0.0
        return {
            "status": "ok",
            "free_bytes": int(usage.free),
            "total_bytes": int(usage.total),
            "free_percent": free_percent,
        }
    except Exception as exc:  # noqa: BLE001
        return {"status": "degraded", "detail": _detail(exc)}


def check_vault_key() -> dict[str, Any]:
    try:
        result = vault.probe_key()
        if not isinstance(result, dict):
            return {"status": "degraded", "detail": "invalid_probe_result"}
        status = result.get("status")
        if status not in {"ok", "degraded", "unknown"}:
            return {"status": "degraded", "detail": "invalid_probe_status"}
        return {
            "status": status,
            "detail": str(result.get("detail") or "")[:120],
        }
    except Exception as exc:  # noqa: BLE001
        return {"status": "degraded", "detail": _detail(exc)}


def check_disk(st: Settings) -> dict[str, Any]:
    try:
        raw_value = getattr(st, "disk_path", "")
        raw = str(raw_value).strip() if raw_value else ""
        path = Path(raw) if raw else data_dir()
        usage = shutil.disk_usage(path)
        raw_percent = usage.free / usage.total * 100 if usage.total else 0.0
        free_percent = round(raw_percent, 2)
        threshold = float(getattr(st, "disk_free_percent", 10))
        status = "degraded" if raw_percent < threshold else "ok"
        out: dict[str, Any] = {
            "status": status,
            "free_bytes": int(usage.free),
            "total_bytes": int(usage.total),
            "free_percent": free_percent,
            "threshold_percent": threshold,
        }
        if status == "degraded":
            out["detail"] = "below_free_percent_threshold"
        return out
    except Exception as exc:  # noqa: BLE001
        return {"status": "degraded", "detail": _detail(exc)}


def check_snapshot(st: Settings) -> dict[str, Any]:
    try:
        last = snapshot.last_success_at()
        max_age = int(getattr(st, "snapshot_max_age_seconds", 86400))
        if last is None:
            return {
                "status": "unknown",
                "age_seconds": None,
                "max_age_seconds": max_age,
                "detail": "no_successful_snapshot",
            }
        age = max(0, int(time.time() - float(last)))
        status = "degraded" if age > max_age else "ok"
        return {
            "status": status,
            "age_seconds": age,
            "max_age_seconds": max_age,
        }
    except Exception as exc:  # noqa: BLE001
        return {"status": "degraded", "detail": _detail(exc)}


def backup_status_path(st: Settings) -> Path:
    raw_value = getattr(st, "backup_status_file", "")
    raw = str(raw_value).strip() if raw_value else ""
    if not raw:
        return data_dir() / "backup_status.json"
    path = Path(raw)
    if not path.is_absolute():
        path = data_dir() / path
    return path


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed


def read_backup_status(st: Settings) -> dict[str, Any]:
    """读取外部备份任务写的状态文件。返回给 ready 与 watcher 共用。"""
    max_age_hours = int(getattr(st, "backup_max_age_hours", 36))
    path = backup_status_path(st)
    if not path.exists():
        return {
            "status": "unknown",
            "last_run_at": None,
            "age_hours": None,
            "max_age_hours": max_age_hours,
            "error": None,
            "detail": "status_file_missing",
        }
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "status": "degraded",
            "last_run_at": None,
            "age_hours": None,
            "max_age_hours": max_age_hours,
            "error": None,
            "detail": "invalid_status_file",
            "exception": _detail(exc),
        }
    if not isinstance(raw, dict) or not isinstance(raw.get("ok"), bool):
        return {
            "status": "degraded",
            "last_run_at": None,
            "age_hours": None,
            "max_age_hours": max_age_hours,
            "error": None,
            "detail": "invalid_status_file",
        }
    last = _parse_iso(raw.get("last_run_at"))
    if last is None:
        return {
            "status": "degraded",
            "last_run_at": None,
            "age_hours": None,
            "max_age_hours": max_age_hours,
            "error": None,
            "detail": "invalid_status_file",
        }
    age_hours = max(0.0, (datetime.now().astimezone() - last).total_seconds() / 3600.0)
    error = raw.get("error")
    error = redact_text(error)[:200] if isinstance(error, str) and error else None
    if not raw["ok"]:
        status, detail = "degraded", "backup_failed"
    elif age_hours > max_age_hours:
        status, detail = "degraded", "backup_stale"
    else:
        status, detail = "ok", "ok"
    return {
        "status": status,
        "last_run_at": last.isoformat(timespec="seconds"),
        "age_hours": round(age_hours, 2),
        "max_age_hours": max_age_hours,
        "error": error,
        "detail": detail,
    }


def check_backup(st: Settings) -> dict[str, Any]:
    try:
        data = read_backup_status(st)
        # 公开 ready 不返回 error 原文（只给短状态）；error 仅供 watcher/管理员。
        return {
            key: value
            for key, value in data.items()
            if key in {"status", "last_run_at", "age_hours", "max_age_hours", "detail"}
        }
    except Exception as exc:  # noqa: BLE001
        return {"status": "degraded", "detail": _detail(exc)}


def _ready_ids(st: Settings) -> list[str]:
    raw = getattr(st, "ready_upstreams", ("abs",)) or ("abs",)
    if isinstance(raw, str):
        items = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in raw if str(part).strip()]
    return items or ["abs"]


async def _check_upstreams(st: Settings) -> dict[str, dict[str, Any]]:
    configured: dict[str, str] = {}
    targets = health_targets()
    ids = _ready_ids(st)
    for sid in ids:
        url = targets.get(sid)
        if url:
            configured[sid] = url
    upstream: dict[str, dict[str, Any]] = {
        sid: {
            "status": "unknown",
            "ok": None,
            "last_success_at": None,
            "last_error": None,
            "last_error_code": None,
            "latency_ms": None,
            "detail": "not_configured",
        }
        for sid in ids
        if sid not in configured
    }
    if not configured:
        return upstream

    try:
        # ready 绕过 60 秒缓存，保证“停掉 ABS 后立即反映”；2 秒、不重试。
        up = await probe_mod.probe_health_now(st, configured)
        details = probe_mod.cached_details()
    except Exception as exc:  # noqa: BLE001 - 上游探测炸了也只降级
        for sid in configured:
            upstream[sid] = {
                "status": "degraded",
                "ok": False,
                "last_success_at": None,
                "last_error": "probe_failed",
                "last_error_code": "probe_failed",
                "latency_ms": None,
                "detail": _detail(exc),
            }
        return upstream

    for sid in configured:
        row = details.get(sid) or {}
        ok = bool(up.get(sid))
        upstream[sid] = {
            "status": "ok" if ok else "degraded",
            "ok": ok,
            "last_success_at": row.get("last_success_at"),
            # 公开 ready 的 last_error 固定用短代码，可读消息只在管理员接口出现。
            "last_error": None if ok else row.get("last_error_code"),
            "last_error_code": row.get("last_error_code"),
            "latency_ms": row.get("latency_ms"),
        }
    return upstream


async def _check_with_timeout(
    fn: Callable[[], dict[str, Any]], timeout: float
) -> dict[str, Any]:
    """单个本机检查加硬超时。超时只降级这一项，其余检查继续。"""
    try:
        return await asyncio.wait_for(asyncio.to_thread(fn), timeout=timeout)
    except TimeoutError:
        # 线程无法强杀；请求不再等它，等挂载点恢复后线程自然结束。
        return {"status": "degraded", "detail": "timeout"}
    except Exception as exc:  # noqa: BLE001 - 单项失败不能拖垮整个 ready
        return {"status": "degraded", "detail": _detail(exc)}


async def _collect_local_checks(st: Settings) -> dict[str, dict[str, Any]]:
    """本机检查放线程池：fsync/磁盘/vault 读都不阻塞事件循环。

    每个检查都有独立超时；`.data` 所在挂载点卡住时 ready 仍会在有限时间内返回。
    """
    specs: tuple[tuple[str, Callable[[], dict[str, Any]]], ...] = (
        ("db", lambda: check_db()),
        ("data_dir", lambda: check_data_dir()),
        ("vault_key", check_vault_key),
        ("disk", lambda: check_disk(st)),
        ("snapshot", lambda: check_snapshot(st)),
        ("backup", lambda: check_backup(st)),
    )
    try:
        timeout = max(1.0, float(getattr(st, "ready_check_timeout_seconds", 2) or 2))
    except (TypeError, ValueError):
        timeout = 2.0
    try:
        results = await asyncio.gather(
            *(_check_with_timeout(fn, timeout) for _, fn in specs),
            return_exceptions=True,
        )
    except Exception as exc:  # noqa: BLE001 - 线程池自身故障也只降级
        return {name: {"status": "degraded", "detail": _detail(exc)} for name, _ in specs}

    checks: dict[str, dict[str, Any]] = {}
    for (name, _), result in zip(specs, results):
        if isinstance(result, Exception):
            checks[name] = {"status": "degraded", "detail": _detail(result)}
        elif isinstance(result, dict):
            checks[name] = result
        else:
            checks[name] = {"status": "degraded", "detail": "invalid_check_result"}
    return checks


async def _run_readiness(st: Settings) -> dict[str, Any]:
    """真正执行检查；不读缓存、不写缓存。"""
    checks = await _collect_local_checks(st)

    try:
        upstreams = await _check_upstreams(st)
    except Exception as exc:  # noqa: BLE001 - 兜底，仍然返回 200
        upstreams = {
            sid: {
                "status": "degraded",
                "ok": False,
                "detail": _detail(exc),
            }
            for sid in _ready_ids(st)
        }
    checks["upstreams"] = upstreams

    degraded: list[str] = [
        name
        for name in ("db", "data_dir", "vault_key", "disk", "snapshot", "backup")
        if checks.get(name, {}).get("status") == "degraded"
    ]
    degraded.extend(
        sid for sid, row in upstreams.items() if row.get("status") == "degraded"
    )
    return {
        "status": "degraded" if degraded else "ok",
        "checked_at": now_iso(),
        "degraded": degraded,
        "checks": checks,
    }


async def readiness(st: Settings, *, refresh: bool = False) -> dict[str, Any]:
    """跑全部 readiness 检查。本函数不抛异常，且调用方始终返回 HTTP 200。

    默认结果缓存 `READY_CACHE_SECONDS`（3 秒）并做 single-flight：同一时刻的
    并发请求只跑一轮检查。`refresh=True` 跳过缓存（测试/人工诊断用），不暴露给
    公开路由，避免匿名请求绕过缓存放大探测。
    """
    ttl = _ready_ttl(st)
    if ttl <= 0:
        return await _run_readiness(st)

    key = _ready_cache_key(st)
    if not refresh:
        cached = _cache_get(key, ttl)
        if cached is not None:
            return cached

    async with _ready_lock():
        if not refresh:
            cached = _cache_get(key, ttl)
            if cached is not None:
                return cached
        data = await _run_readiness(st)
        _cache_set(key, data)
        return data
