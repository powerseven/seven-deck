"""收藏服务（decisions/0070/0087）。"""

from __future__ import annotations

from .. import bookmarks as _impl

BookmarkError = _impl.BookmarkError


def __getattr__(name: str):
    return getattr(_impl, name)
