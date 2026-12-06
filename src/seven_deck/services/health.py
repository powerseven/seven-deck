"""健康检查数据面（decisions/0087）。"""

from __future__ import annotations

from .. import db as _db
from ..registry import health_targets, load_services
from ..probe import probe_health, probe_status
from ..core.config import settings


DatabaseError = _db.DatabaseError
StorageUnavailable = _db.StorageUnavailable
StorageBusy = _db.StorageBusy


def verify():
    return _db.verify()


def initialize():
    return _db.initialize()


def db_path():
    return _db.db_path()


def db_verify():
    return _db.verify()


def db_initialize():
    return _db.initialize()


def db_available() -> bool:
    return _db.db_path().exists()


async def probe():
    return await probe_health(settings, health_targets())


async def probe_detail():
    """结构化探测（up/down/timeout + checked_at），保留 60s 缓存。"""
    return await probe_status(settings, health_targets())


__all__ = [
    "DatabaseError", "db_available", "db_initialize", "db_verify",
    "health_targets", "load_services", "probe", "probe_detail", "probe_health",
    "probe_status",
]
