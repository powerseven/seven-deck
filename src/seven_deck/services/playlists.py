"""音乐歌单服务（decisions/0075/0087）。"""

from __future__ import annotations

from .. import music_playlists as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
