"""最近播放服务（decisions/0043/0087）。"""

from __future__ import annotations

from .. import plays as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
