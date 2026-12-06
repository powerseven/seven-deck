"""收藏、批注、Calibre 会话与播放器门面服务（decisions/0070/0087）。"""

from __future__ import annotations

import logging
import time

from .. import annotations as _anns
from .. import bookmarks as _bm
from .. import summaries as _sums
from .. import users as _users
from .. import vault as _vault
from ..adapters import calibre as cal
from ..core.config import settings

log = logging.getLogger(__name__)

_cal_sess_cache: dict[str, tuple[float, bool, str]] = {}


async def calibre_who(request) -> tuple[bool, str]:
    """(Calibre 会话有效?, 用户名)。60 秒缓存，成功才解析用户名。"""
    token = request.cookies.get("session") or ""
    if not token:
        return False, ""
    now = time.time()
    hit = _cal_sess_cache.get(token)
    if hit and now - hit[0] < 60:
        return hit[1], hit[2]
    ok = False
    username = ""
    try:
        ok = await cal.check_session(settings, token)
        if ok:
            username = await cal.session_username(settings, token)
    except Exception as exc:  # noqa: BLE001 - 校验不了就当没登录
        log.warning("calibre session check failed: %s", type(exc).__name__)
        ok = False
    if len(_cal_sess_cache) > 200:
        _cal_sess_cache.clear()
    _cal_sess_cache[token] = (now, ok, username)
    return ok, username


async def calibre_ok(request) -> bool:
    return (await calibre_who(request))[0]


def bookmark_view(uid: str) -> list[dict]:
    """收藏列表 + 每条摘要（缓存里现成的；没有就空着）。"""
    out = []
    for item in _bm.list_for(uid):
        row = dict(item)
        hit = _sums.cached(item.get("url") or "")
        row["summary"] = (hit or {}).get("summary") or ""
        row["summary_source"] = (hit or {}).get("source") or ""
        out.append(row)
    return out


def bookmarks_list(uid: str) -> list[dict]:
    return _bm.list_for(uid)


def bookmark_add(uid: str, name: str, url: str, desc: str) -> dict:
    return _bm.add(uid, name, url, desc)


def bookmark_update(uid: str, bid: str, **fields) -> dict:
    return _bm.update(uid, bid, **fields)


def bookmark_delete(uid: str, bid: str) -> bool:
    return _bm.delete(uid, bid)


def annotations_list(uid: str, book_id: str) -> list[dict]:
    return _anns.list_for(uid, book_id)


def annotations_replace(uid: str, book_id: str, items: list[dict]) -> list[dict]:
    return _anns.replace(uid, book_id, items)


async def annotation_user(request, user: dict | None = None) -> tuple[str | None, str]:
    """批注身份：先过 Calibre 会话门，再解析 deck 用户。

    `user` 由 API 层用 `current_user()` 解析后注入：Cookie 优先、个人 Bearer
    兜底。服务层拿不到请求级鉴权实现，但保留纯 Cookie 的兼容路径。
    """
    ok, username = await calibre_who(request)
    if not ok:
        return None, "need-calibre-login"
    if user is None:
        user = _users.from_request(dict(request.cookies))
    if user is not None:
        return str(user.get("id") or ""), ""
    if username:
        uid = _vault.find_user_by_svc_username("calibre", username)
        if not uid:
            found = _users.find_user(username)
            uid = str(found.get("id") or "") if found else None
        if uid:
            return uid, ""
    return None, "need-user-identity"


BookmarkError = _bm.BookmarkError
AnnotationError = _anns.AnnotationError
