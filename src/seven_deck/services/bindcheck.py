"""应用绑定有效性检查服务（decisions/0087）。"""

from __future__ import annotations

from .. import bindcheck as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
