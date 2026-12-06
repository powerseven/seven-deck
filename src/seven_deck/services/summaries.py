"""网页摘要服务（decisions/0087）。"""

from __future__ import annotations

from .. import summaries as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
