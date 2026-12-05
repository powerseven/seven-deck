from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from . import db
from .repository import activity as act_repo


def data_dir(*, create: bool = True) -> Path:
    """数据目录。委托 `db.data_dir()`：绝对路径 + 0700，和 DB/备份同源。

    `pages/` 等磁盘旁路状态都用这个入口，避免相对 `DECK_DATA_DIR` 在
    cwd 变化时与 DB/备份分叉（评审 P2-2）。
    """
    return db.data_dir(create=create)


def record(
    tool: str,
    params: dict[str, Any],
    result: dict[str, Any],
    user: str = "",
    chain: str = "",
    step: int = 0,
) -> str:
    """把一次写操作记到状态库 `audit` 表（decisions/0084）。

    写操作必须留痕：谁（哪个工具）、改了什么、改完是什么样子。
    多用户后再加上「页面上的哪个人」发起的（decisions/0011）。
    """
    ts = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        act_repo.audit_record(
            ts=ts,
            tool=tool,
            params=params,
            result=result,
            user=user if user else "",
            chain=chain if chain else "",
            step=int(step or 0),
        )
    except (db.DatabaseError, sqlite3.Error) as exc:
        # 外部写已经成功并复查过；审计落库失败只能记日志，不能把请求
        # 变成可重试的 503，否则调用方重试会造成重复写（评审 P2-6）。
        logging.getLogger("seven_deck.audit").warning(
            "audit record failed (tool=%s): %s", tool, type(exc).__name__
        )
    return str(db.db_path())


def tail(limit: int = 20) -> list[dict[str, Any]]:
    """读最近几条写记录（旧→新）。走 `audit(ts DESC,id DESC)` 索引。"""
    return act_repo.audit_tail(limit)


def page(limit: int = 20, before_id: int | None = None) -> list[dict[str, Any]]:
    """按 id 分页（内部/测试用），不重复不遗漏。"""
    return act_repo.audit_page(limit, before_id)
