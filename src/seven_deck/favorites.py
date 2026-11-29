"""收藏（decisions/0074）。

只存 deck 本地 `.data/favorites.json`，按用户 id 分开。**不写 Emby**：
0039 定下的「播放不改上游状态」同样适用于收藏，避免两边对不上。
写入是「绝对值」——同一个条目重复收藏结果一样。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .audit import data_dir

_FIELDS = ("ref", "title", "sub", "image")


def _path() -> Path:
    return data_dir() / "favorites.json"


def _load() -> dict[str, list[dict]]:
    p = _path()
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(data: dict[str, list[dict]]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def listing(uid: str) -> list[dict]:
    return list(_load().get(uid, []))


def has(uid: str, ref: str) -> bool:
    return any(str(x.get("ref")) == str(ref) for x in listing(uid))


def set(uid: str, item: dict, on: bool) -> dict:
    """收藏/取消收藏。on 是绝对值，重复调用结果一致。"""
    data = _load()
    rows = [x for x in data.get(uid, []) if str(x.get("ref")) != str(item.get("ref"))]
    if on:
        row = {k: str(item.get(k) or "") for k in _FIELDS}
        if row["ref"]:
            rows.insert(0, row)
    data[uid] = rows[:500]
    _save(data)
    return {"ok": True, "on": on, "count": len(data[uid])}
