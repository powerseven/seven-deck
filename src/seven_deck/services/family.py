"""家庭账号开通服务（decisions/0087）。"""

from __future__ import annotations

from .. import family as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
