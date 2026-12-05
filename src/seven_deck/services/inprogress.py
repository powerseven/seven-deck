"""「正在进行」服务（decisions/0045/0085/0087）。"""

from __future__ import annotations

from .. import inprogress as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
