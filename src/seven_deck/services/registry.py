"""服务清单与健康目标（decisions/0001/0087）。"""

from __future__ import annotations

from .. import registry as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
