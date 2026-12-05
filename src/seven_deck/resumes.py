"""页内播放器的「续播账」（decisions/0044）。

plays.log（0043）记的是「什么时间放过什么」——流水；这本记的是
「每个条目最后播到哪」——快照。刷新页面 / 下次再来，页面凭这本
把最后那条接上（浏览器规矩开播必须点一下，deck 只准备好不抢播）。

**不写外部**：Emby 音乐/dispositions、ABS 的进度都照旧（0039 硬约束）；
这是 deck 自己给自己看的账，`.data/resume.json`，每个 (src,ref,ep)
一条，超过 200 条挤掉最旧的。
"""

from __future__ import annotations

import time

from .audit import data_dir as data_dir  # 兼容旧测试 monkeypatch；真实存储在 SQLite
from .repository import activity as act_repo

MAX_ITEMS = 200
_KEYS = ("src", "ref", "ep")


def _items() -> list[dict[str, object]]:
    return [dict(r) for r in act_repo.snapshots_all()]


def _iv(row: dict[str, object]) -> tuple[str, str, str]:
    return tuple(str(row.get(k, "")) for k in _KEYS)  # type: ignore[return-value]


def _rows() -> list[dict[str, object]]:
    """给 inprogress 等模块读快照（旧的在前，最近动过的靠后）。"""
    return _items()


def upsert(
    src: str, ref: str, ep: str, position: float,
    duration: float = 0.0, title: str = "", sub: str = "", done: bool = False,
) -> dict[str, object]:
    """把一个条目的最后位置写进快照。播完（done）记 0，免得下次还主张「续播一首播完的歌」。"""
    now = time.time()
    entry = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "t": now,
        "src": str(src)[:20], "ref": str(ref)[:64], "ep": str(ep)[:64],
        "pos": 0 if done else round(float(position), 1),
        "dur": round(float(duration or 0), 1),
        "title": str(title)[:200],
        "sub": str(sub)[:200],
    }
    # 标题/副标题为空时由 repository 在同一事务里沿用旧值（评审 P2-3）。
    return dict(act_repo.snapshot_upsert(entry))


def get(src: str, ref: str, ep: str = "") -> dict[str, object]:
    return act_repo.snapshot_get(src, ref, ep) or {}


def top() -> dict[str, object]:
    """最近动过、还有没播完的位置；没有就空。"""
    for row in _items():
        try:
            if float(row.get("pos") or 0) > 0:
                return row
        except (TypeError, ValueError):
            continue
    return {}
