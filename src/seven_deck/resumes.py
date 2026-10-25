"""页内播放器的「续播账」（decisions/0044）。

plays.log（0043）记的是「什么时间放过什么」——流水；这本记的是
「每个条目最后播到哪」——快照。刷新页面 / 下次再来，页面凭这本
把最后那条接上（浏览器规矩开播必须点一下，deck 只准备好不抢播）。

**不写外部**：Emby 音乐/dispositions、ABS 的进度都照旧（0039 硬约束）；
这是 deck 自己给自己看的账，`.data/resume.json`，每个 (src,ref,ep)
一条，超过 200 条挤掉最旧的。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .audit import data_dir

MAX_ITEMS = 200
_KEYS = ("src", "ref", "ep")


def _path() -> Path:
    return data_dir() / "resume.json"


def _items() -> list[dict[str, object]]:
    p = _path()
    if not p.exists():
        return []
    try:
        rows = json.loads(p.read_text(encoding="utf-8"))
        return [r for r in rows if isinstance(r, dict)]
    except (ValueError, OSError):
        return []


def _write(items: list[dict[str, object]]) -> None:
    _path().write_text(
        json.dumps(items[:MAX_ITEMS], ensure_ascii=False, indent=1), encoding="utf-8"
    )


def _iv(row: dict[str, object]) -> tuple[str, str, str]:
    return tuple(str(row.get(k, "")) for k in _KEYS)  # type: ignore[return-value]


def _rows() -> list[dict[str, object]]:
    return _items()


def upsert(
    src: str, ref: str, ep: str, position: float,
    duration: float = 0.0, title: str = "", sub: str = "", done: bool = False,
) -> dict[str, object]:
    """把一个条目的最后位置写进快照。播完（done）记 0，免得下次还主张「续播一首播完的歌」。"""
    items = _items()
    now = time.time()
    entry = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "t": now,
        "src": str(src)[:20], "ref": str(ref)[:64], "ep": str(ep)[:64],
        "pos": 0 if done else round(float(position), 1),
        "dur": round(float(duration or 0), 1),
    }
    for i, old in enumerate(items):
        if _iv(old) == _iv(entry):
            if not title:
                title = str(old.get("title") or "")
            if not sub:
                sub = str(old.get("sub") or "")
            items.pop(i)
            break
    entry["title"] = str(title)[:200]
    entry["sub"] = str(sub)[:200]
    items.insert(0, entry)
    _write(items)
    return entry


def get(src: str, ref: str, ep: str = "") -> dict[str, object]:
    for row in _items():
        if _iv(row) == (str(src), str(ref), str(ep)):
            return row
    return {}


def top() -> dict[str, object]:
    """最近动过、还有没播完的位置；没有就空。"""
    for row in _items():
        try:
            if float(row.get("pos") or 0) > 0:
                return row
        except (TypeError, ValueError):
            continue
    return {}
