"""一站式登录应用清单（decisions/0017/0085/0087）。"""

from __future__ import annotations

from .. import sso as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
