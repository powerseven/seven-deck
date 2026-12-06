"""后台维护循环：每日备份与下载目录清理（decisions/0084/0085/0087）。"""

from __future__ import annotations

import asyncio
import logging

from .. import downloads

log = logging.getLogger(__name__)


async def daily_backup_loop() -> None:
    """每天 UTC 一份 `.backup`；同名不重复，保留 14 份。"""
    from .. import backup as backup_mod

    while True:
        try:
            backup_mod.daily_backup()
        except Exception as exc:  # noqa: BLE001 - 备份失败不能挡住整站
            log.warning("daily backup failed: %s", exc)
        await asyncio.sleep(3600)


async def download_cleanup_loop() -> None:
    """启动跑一次，之后每 24 小时清一次过期下载。"""
    while True:
        try:
            await asyncio.to_thread(downloads.cleanup)
        except Exception as exc:  # noqa: BLE001 - 清理失败不能拖垮整站
            log.warning("dl.cleanup failed: %s", type(exc).__name__)
        await asyncio.sleep(24 * 3600)
