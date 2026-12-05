"""下载目录的过期清理（decisions/0085）。

只处理目录**顶层**普通文件：不递归、不跟随符号链接、不删目录、不碰其他路径。
`DECK_DL_TTL_DAYS <= 0` 视为停用（运维回滚口）；目录不存在直接跳过。
删除只记数量/相对名，不记文件内容。
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from . import audit

log = logging.getLogger(__name__)


def default_dir() -> Path:
    from .config import ROOT, settings

    raw = (settings.dl_dir or "").strip()
    return Path(raw) if raw else ROOT / "infra/web-front/static/deliver"


def cleanup(directory: Path | str | None = None, ttl_days: int | None = None, now: float | None = None) -> list[str]:
    """删除超过 TTL 的顶层普通文件，返回被删的相对名（排序后）。幂等。"""
    from .config import settings

    days = settings.dl_ttl_days if ttl_days is None else int(ttl_days)
    if days <= 0:
        return []
    root = Path(directory) if directory is not None else default_dir()
    if not root.is_dir():
        return []
    stamp = time.time() if now is None else float(now)
    cutoff = days * 86400
    removed: list[str] = []
    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError as exc:  # noqa: BLE001 - 目录读不了不能拖垮启动
        log.warning("dl.cleanup: 目录不可读（跳过）：%s", type(exc).__name__)
        return []
    for path in entries:
        try:
            if path.is_symlink() or not path.is_file():
                continue
            if stamp - path.stat().st_mtime <= cutoff:
                continue
            path.unlink()
            removed.append(path.name)
        except OSError as exc:  # noqa: BLE001 - 单个文件失败不影响其他
            log.warning("dl.cleanup: 删除失败 %s: %s", path.name[:80], type(exc).__name__)
    if removed:
        audit.record(
            "dl.cleanup",
            {"names": [n[:120] for n in removed[:50]]},
            {"ok": True, "removed": len(removed)},
        )
    return removed
