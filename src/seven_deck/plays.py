"""页内播放器的「最近在听」（decisions/0043）。

播放器自己的历史，deck 本地日志（`.data/plays.log`，一行一条 JSON），
**不发外部服务、不改 Emby/ABS 的任何状态**——0039 的「播放不写外部
状态」在这里依然成立：这只是 deck 把「这台设备上什么时间放过什么」
记下来给自己看。

与 audit.py（写操作的留痕）分开：那本记的是「改动」，这本记的是
「听过」。两条线别搅在一起。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from .audit import data_dir

MAX_ROWS = 200  # 只留最近这么多条，太长就整体重写收口
DEDUP_WINDOW = 60.0  # 同一条目 60 秒内重复「开播」不算新记录


def _path() -> Path:
    return data_dir() / "plays.log"


def _rows() -> list[dict[str, object]]:
    p = _path()
    if not p.exists():
        return []
    out: list[dict[str, object]] = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
            if isinstance(row, dict):
                out.append(row)
        except ValueError:
            continue  # 坏行跳过，别让一行垃圾拖垮整个历史
    return out


def tail(limit: int = 20) -> list[dict[str, object]]:
    """最近在听（旧的在前，新的在后），最多 limit 条。"""
    rows = _rows()[-max(1, min(limit, 100)):]
    return list(reversed(rows))  # 页面要最新的在上面


def record(row: dict[str, object]) -> bool:
    """记一次「开播」。同一条目 60 秒内连播不算重复（切队列刷出来的）。"""
    fields = {k: row.get(k, "") for k in ("src", "ref", "ep")}
    rows = _rows()
    now = time.time()
    if rows:
        last = rows[-1]
        try:
            same = all(str(last.get(k, "")) == str(v) for k, v in fields.items())
            fresh = (now - float(last.get("t") or 0)) < DEDUP_WINDOW
            if same and fresh:
                return False
        except (TypeError, ValueError):
            pass
    entry = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "t": now,
        **{k: str(v)[:200] for k, v in row.items() if k in ("src", "ref", "ep", "title", "sub")},
    }
    rows.append(entry)
    p = _path()
    p.write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows[-MAX_ROWS:]),
        encoding="utf-8",
    )
    return True
