"""管理员账号操作服务（decisions/0087）：API 不直接碰 repository/adapters。"""

from __future__ import annotations

import logging

from ..adapters.abs import AbsAdapter
from ..adapters.emby import EmbyAdapter
from ..core.config import settings
from ..repository import users as _user_repo
from .. import users as _users

log = logging.getLogger(__name__)


def find_uid(uid: str):
    return _users.find_user_by_id(uid) or _users.find_user(uid)


def find_by_id_or_name(uid: str):
    return find_uid(uid)


def set_role(uid: str, role: str):
    """last_admin 检查在同一个写事务里（repository 负责）。"""
    return _user_repo.set_role(str(uid), role)


def set_password_hash(uid: str, password_hash: str):
    return _user_repo.set_password_hash(str(uid), password_hash)


async def list_emby_users() -> list[dict]:
    try:
        return await EmbyAdapter(settings).list_server_users()
    except Exception as exc:  # noqa: BLE001 - 上游清单读不到就空表，管理页不整页报错
        log.warning("emby user list failed: %s", type(exc).__name__)
        return []


async def list_abs_users() -> list[dict]:
    try:
        return await AbsAdapter(settings).list_server_users()
    except Exception as exc:  # noqa: BLE001 - 同上
        log.warning("abs user list failed: %s", type(exc).__name__)
        return []


def list_users() -> list[dict]:
    return _users.list_users()
