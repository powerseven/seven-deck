"""首页业务规则：服务可见性、简报计数、快照/在途/问答/通知（decisions/0087）。"""

from __future__ import annotations

import logging
import re

from .. import inprogress as _inprogress
from .. import users as _users
from .. import watcher as _watcher
from ..ask import ask as _ask, confirm as _confirm
from ..registry import load_services
from ..snapshot import get_snapshot as _get_snapshot

log = logging.getLogger(__name__)

ADMIN_ONLY = {
    "qbittorrent", "moviepilot", "mp", "lucky", "dockge", "abs", "calibre",
    "stirling", "syncthing", "vaultwarden", "mihomo", "iyuu", "threadfin",
    "filestation", "photos", "drive", "filebox", "plex", "readest", "nba",
    "dsh", "weknora", "hermes", "memos",
}


def load_all_services():
    return load_services()


def visible_services(svcs, user):
    """按用户的 visibility 裁服务清单；None 表示不过滤（admin 默认）。"""
    user = user or {}
    vis = _users.visibility_of(user)
    allow = vis.get("services", "__missing__")

    if allow is None:
        return svcs
    if not isinstance(allow, list):
        if user.get("role") == "admin":
            return svcs
        return [s for s in svcs if getattr(s, "id", "") not in ADMIN_ONLY]

    def _sid(x):
        return x.get("id", "") if isinstance(x, dict) else getattr(x, "id", "")

    allowed = set(allow)
    out = [s for s in svcs if _sid(s) in allowed]
    if user.get("role") != "admin":
        out = [s for s in out if _sid(s) not in ADMIN_ONLY]
    return out


def apply_now_to_brief(payload: dict, now_rows: list) -> dict:
    """让简报的「N 个内容停在半途」与 now 列表同源，返回新的 payload。"""
    payload = dict(payload)
    n_now = len(now_rows)
    brief = dict(payload.get("brief") or {})
    lead = str(brief.get("lead") or "")
    if n_now:
        lead = (
            re.sub(r"^\d+ 个内容停在半途。?", f"{n_now} 个内容停在半途。", lead)
            if re.match(r"^\d+ 个内容停在半途", lead)
            else f"{n_now} 个内容停在半途。" + lead
        )
    else:
        lead = re.sub(r"^\d+ 个内容停在半途。?", "", lead)
        lead = "你还没有停在半途的内容。" + lead
    brief["lead"] = lead
    brief["in_progress"] = n_now
    payload["brief"] = brief
    payload["now"] = now_rows
    return payload


def get_snapshot(force: bool = False, binding=None):
    return _get_snapshot(force=force, binding=binding)


async def now_items_cached(**kwargs):
    return await _inprogress.now_items_cached(**kwargs)


async def library_items(lane: str, offset: int, limit: int):
    return await _inprogress.library_items(lane, offset=offset, limit=limit)


def invalidate_now() -> None:
    _inprogress.invalidate_now()


async def ask(text: str, **kwargs):
    return await _ask(text, **kwargs)


async def confirm(token: str, **kwargs):
    return await _confirm(token, **kwargs)


def watcher_events() -> list:
    return _watcher.events()


def watcher_unread(who: str) -> int:
    return _watcher.unread(who)


def watcher_enabled() -> bool:
    return _watcher.enabled()


def watcher_mark_read(who: str) -> None:
    _watcher.mark_read(who)
