"""数据层服务入口：只 re-export core/db，供 services 使用（decisions/0087）。"""

from __future__ import annotations

from ..core.db import *  # noqa: F401,F403
