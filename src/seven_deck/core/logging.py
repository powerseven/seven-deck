"""统一日志配置（decisions/0087）。

只做一次 `basicConfig`；测试/容器已有的 logging 配置优先，不覆盖 handler。
"""

from __future__ import annotations

import logging

_CONFIGURED = False


def configure(level: int = logging.INFO) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    _CONFIGURED = True
