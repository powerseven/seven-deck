"""Calibre-Web 会话服务（decisions/0014/0085/0087）。"""

from __future__ import annotations

from .. import book_session as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
