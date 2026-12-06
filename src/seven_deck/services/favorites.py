"""音乐收藏服务（decisions/0077/0087）。"""

from __future__ import annotations

from .. import favorites as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
