"""收藏（decisions/0074）。

只存 deck 本地 `.data/favorites.json`，按用户 id 分开。**不写 Emby**：
0039 定下的「播放不改上游状态」同样适用于收藏，避免两边对不上。
写入是「绝对值」——同一个条目重复收藏结果一样。
"""

from __future__ import annotations

from .repository import library as lib_repo

_FIELDS = ("ref", "title", "sub", "image")


def listing(uid: str) -> list[dict]:
    return lib_repo.favorites_listing(uid)


def has(uid: str, ref: str) -> bool:
    return lib_repo.favorite_has(uid, ref)


def set(uid: str, item: dict, on: bool) -> dict:
    """收藏/取消收藏。on 是绝对值，重复调用结果一致。"""
    row = {k: str(item.get(k) or "") for k in _FIELDS}
    count = lib_repo.favorite_set(uid, row, bool(on))
    return {"ok": True, "on": on, "count": count}
