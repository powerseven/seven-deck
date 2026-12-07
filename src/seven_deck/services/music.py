"""音乐业务服务（decisions/0075/0077/0087）。

API 只调用这里；底层仍然复用 Emby 适配器与旧歌单/收藏模块。
"""

from __future__ import annotations

import logging

import httpx

from .. import favorites as _favorites
from .. import music_playlists as _playlists
from .. import plays as _plays
from ..adapters import emby as _emby
from ..core.config import settings
from . import accounts, http

log = logging.getLogger(__name__)


def __getattr__(name: str):
    return getattr(_emby, name)


def music_emby_uid(user: dict) -> str:
    """返回绑定到当前 deck 用户的 Emby 上游身份；没绑返回空串。

    旧管理员下拉清空映射后，凭据行还在，但 `verify_state=mismatch`——此时
    **不能**再回退 `token_user_id` 继续按旧身份取数（评审 P3-2），否则页面
    显示「需重绑」而音乐仍用旧账号。凭据坏了同样当作没绑。
    """
    bound = str((accounts.binding_of(user) or {}).get("emby") or "")
    if bound:
        return bound
    try:
        uid = str(user.get("id") or "")
        cred = accounts.get_credential(uid, "emby") or {}
        # 旧下拉清远程 id 时凭据行保留、verify_state=mismatch：不能再用
        # token_user_id 冒充仍有效的映射（评审 P3-2）。
        if accounts.verify_state_of(uid, "emby") == "mismatch":
            return ""
        return str(cred.get("token_user_id") or "")
    except Exception as exc:  # noqa: BLE001 - 凭据坏了就当作没绑
        log.warning("music emby uid lookup failed: %s", type(exc).__name__)
        return ""


def music_effective_uid(user: dict) -> str:
    """音乐数据面实际使用的 Emby 视角：本人映射 → 家庭默认库。

    只有 Emby 取数地址、API key 与家庭默认 uid 都配齐时才回退家庭库；
    否则返回空串，门禁按「未绑定」处理，页面显示绑定表单而不是空库
    （评审 P1-1）。`default_used` 由调用方按 `music_emby_uid()` 是否为空判断。
    """
    mapped = music_emby_uid(user)
    if mapped:
        return mapped
    st = settings
    if st.emby_url and st.emby_key and st.emby_user:
        return st.emby_user
    return ""


def playlists_scan():
    return _playlists.scan()


def playlist_find(name: str):
    return _playlists.find(name)


def playlist_entries(path):
    return _playlists.entries(path)


def favorites_listing(uid: str):
    return _favorites.listing(uid)


def favorites_set(uid: str, item: dict, on: bool):
    return _favorites.set(uid, item, on)


def plays_tail(limit: int):
    return _plays.tail(limit)


async def recent(uid: str, limit: int) -> tuple[list[dict], str]:
    rows = await _emby.music_recent(uid, limit)
    if rows:
        return rows, "emby"
    return [r for r in _plays.tail(limit) if str(r.get("src") or "") == "emby"], "local"


async def library(user: dict, filter_name: str) -> dict:
    """音乐页聚合：本人 Emby token 读最近播放 / 专辑。

    2026-12（decisions/0091）：uid 统一走 `music_emby_uid()`（remote_id →
    token_user_id），与其它音乐接口同源；未绑定回退家庭默认库时显式标注
    `default_used`，页面不再把别人的库冒充成自己的。
    """
    st = settings
    mapped = music_emby_uid(user)
    default_used = (not mapped) and bool(st.emby_user)
    uid = mapped or st.emby_user
    configured = bool(st.emby_url and st.emby_key and uid)
    if not configured:
        return {
            "ok": False, "error": "Emby 未配置",
            "default_used": default_used, "source": "emby", "retry": False,
        }
    is_album = filter_name == "albums"
    params = {
        "api_key": st.emby_key,
        "Recursive": "true",
        "IncludeItemTypes": "MusicAlbum" if is_album else "Audio",
        "Limit": "48",
        "SortBy": "DateCreated" if is_album else "DatePlayed",
        "SortOrder": "Descending",
        "Fields": "Album,Artists,RunTimeTicks,ImageTags,AlbumArtist",
    }
    url = "%s/Users/%s/Items" % (st.emby_url.rstrip("/"), uid)
    try:
        async with http.make_client(settings, timeout=httpx.Timeout(8.0, connect=2.0),
                                    follow_redirects=False) as client:
            r = await client.get(url, params=params, headers={"X-Emby-Token": st.emby_key})
            data = r.json() if r.status_code == 200 else {}
    except Exception as exc:  # noqa: BLE001 - 页面要一句话，不要 500
        log.warning("music library fetch failed: %s", type(exc).__name__)
        return {
            "ok": False, "error": "取不到音乐库：%s" % type(exc).__name__,
            "default_used": default_used, "source": "emby", "retry": True,
        }
    base = st.emby_url.rstrip("/")
    rows = []
    for it in (data.get("Items") or []):
        iid = str(it.get("Id") or "")
        if not iid:
            continue
        if is_album:
            rows.append({
                "id": iid,
                "title": it.get("Name") or "未命名专辑",
                "sub": it.get("AlbumArtist") or (it.get("Artists") or [""])[0] or "",
                "dur": 0,
                "is_album": True,
                "image_url": "%s/Items/%s/Images/Primary?maxHeight=240" % (base, iid),
            })
        else:
            rows.append({
                "id": iid,
                "title": it.get("Name") or "未命名",
                "sub": " · ".join(x for x in [it.get("Album"), (it.get("Artists") or [""])[0]] if x),
                "dur": round((it.get("RunTimeTicks") or 0) / 10_000_000.0, 1),
                "is_album": False,
                "image_url": "%s/Items/%s/Images/Primary?maxHeight=240" % (base, iid),
            })
    return {
        "ok": True, "filter": filter_name,
        "total": data.get("TotalRecordCount") or len(rows),
        "items": rows, "default_used": default_used, "source": "emby",
    }
