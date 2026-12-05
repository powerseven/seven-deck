"""巡检通知服务（decisions/0026/0087）。"""

from __future__ import annotations

from .. import watcher as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
