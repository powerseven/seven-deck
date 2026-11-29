"""本地歌单（decisions/0073）。

只读：扫描音乐库里现成的 `.m3u` / `.m3u8`，解析成文件路径列表，
再由 `adapters/emby.py` 的路径索引换算成可播的 Emby 条目。

为什么不做「新建歌单」：写操作要预览、可复查、有 `writes.log`（0008），
而这一期只解决「把已有歌单搬进页面」，先把读打通。
"""

from __future__ import annotations

import os
from pathlib import Path

#: 允许扫描的目录（冒号分隔，可配多个）。默认扫流行音乐库根。
_DIRS = [p for p in os.getenv("MUSIC_PLAYLIST_DIR", "/music/流行音乐").split(":") if p]
MAX_DEPTH = 2


def _iter_playlists() -> list[Path]:
    out: list[Path] = []
    for root in _DIRS:
        base = Path(root)
        if not base.is_dir():
            continue
        base_depth = len(base.parts)
        for cur, dirs, files in os.walk(base):
            depth = len(Path(cur).parts) - base_depth
            if depth >= MAX_DEPTH:
                dirs[:] = []
            dirs[:] = [d for d in dirs if not d.startswith(("@", "."))]
            for name in files:
                if name.lower().endswith((".m3u", ".m3u8")):
                    out.append(Path(cur) / name)
    return sorted(out)


def scan() -> list[dict]:
    """列出所有歌单：名字 + 相对路径 + 行数（不含注释）。"""
    rows: list[dict] = []
    for p in _iter_playlists():
        try:
            lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        count = sum(1 for x in lines if x.strip() and not x.lstrip().startswith("#"))
        rows.append({"name": p.stem, "path": str(p), "count": count})
    return rows


def find(name: str) -> Path | None:
    """按歌单名找到磁盘文件。只认扫描结果里的名字，不接受任意路径。"""
    for p in _iter_playlists():
        if p.stem == name:
            return p
    return None


def entries(path: Path) -> list[str]:
    """把 m3u 里的相对路径解析成绝对路径（保持顺序）。"""
    out: list[str] = []
    base = path.parent
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        p = Path(line)
        if not p.is_absolute():
            p = base / line
        out.append(str(p))
    return out
