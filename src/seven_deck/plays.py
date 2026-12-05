"""页内播放器的「最近在听」（decisions/0043）。

播放器自己的历史，deck 本地日志（`.data/plays.log`，一行一条 JSON），
**不发外部服务、不改 Emby/ABS 的任何状态**——0039 的「播放不写外部
状态」在这里依然成立：这只是 deck 把「这台设备上什么时间放过什么」
记下来给自己看。

与 audit.py（写操作的留痕）分开：那本记的是「改动」，这本记的是
「听过」。两条线别搅在一起。
"""

from __future__ import annotations

import time

from .audit import data_dir as data_dir  # 兼容旧测试 monkeypatch；真实存储在 SQLite
from .repository import activity as act_repo

MAX_ROWS = 200
DEDUP_WINDOW = 60.0


def _rows() -> list[dict[str, object]]:
    """兼容旧调用：旧→新。"""
    return list(reversed(act_repo.plays_tail(MAX_ROWS)))


def tail(limit: int = 20) -> list[dict[str, object]]:
    """最近在听（最新的在前），最多 limit 条。"""
    return act_repo.plays_tail(limit)  # type: ignore[return-value]


def record(row: dict[str, object]) -> bool:
    """记一次「开播」。同一条目 60 秒内连播不算重复（切队列刷出来的）。"""
    fields = {k: row.get(k, "") for k in ("src", "ref", "ep")}
    entry = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "t": time.time(),
        **{k: str(v)[:200] for k, v in row.items() if k in ("src", "ref", "ep", "title", "sub")},
    }
    return act_repo.plays_record(entry)
