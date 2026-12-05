"""审计日志服务（decisions/0084/0087）：写 SQLite，不写 writes.log。"""

from __future__ import annotations

from .. import audit as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
