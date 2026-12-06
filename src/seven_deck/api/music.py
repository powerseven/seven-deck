"""`music` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

import logging

from .deps import *

router = APIRouter()
log = logging.getLogger(__name__)


def _upstream_error(exc: Exception) -> str:
    """Emby 抖动时给页面一句可识别的话，绝不把异常漏成 500（评审 MU4）。"""
    return f"取不到音乐库：{type(exc).__name__}"


@router.get("/music")
@router.get("/music.html")
async def music_page(request: Request) -> Response:
    """独立音乐页（decisions/0075）。

    页面本身也要过登录门：否则公网拿到 URL 就能看到空白页 + 登录框，
    虽然接口 401 挡住了数据，但「裸链接能进」本身就不该发生。
    未登录一律 307 到 deck 的登录页，并在 `next` 里带上回来地址。
    """
    if _current_user(request) is None:
        return RedirectResponse("/login.html?next=/music", status_code=307)
    resp = FileResponse(ROOT / "web" / "music.html")
    resp.headers["Cache-Control"] = "no-cache"
    return resp

@router.get("/api/music/albums", response_model=MusicAlbumListResponse)
async def api_music_albums(
    request: Request,
    limit: int = Query(120, ge=1, le=300),
    start: int = Query(0, ge=0),
    sort: str = Query("SortName"),
) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    if sort not in ("SortName", "DateCreated", "ProductionYear"):
        sort = "SortName"
    try:
        items = await music_svc.music_albums(limit, start, sort, _music_effective_uid(user))
    except Exception as exc:  # noqa: BLE001 - 上游故障只降级本块
        log.warning("music upstream failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": _upstream_error(exc), "items": [],
             "source": "emby", "filter": "albums", "retry": True}
        )
    return JSONResponse({"ok": True, "items": items})

@router.get("/api/music/artists", response_model=MusicArtistListResponse)
async def api_music_artists(
    request: Request, limit: int = Query(120, ge=1, le=300)
) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        items = await music_svc.music_artists(limit, _music_effective_uid(user))
    except Exception as exc:  # noqa: BLE001
        log.warning("music upstream failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": _upstream_error(exc), "items": [],
             "source": "emby", "filter": "artists", "retry": True}
        )
    return JSONResponse({"ok": True, "items": items})

@router.get("/api/music/albums/{album_id}", response_model=MusicAlbumResponse)
async def api_music_album(request: Request, album_id: str) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        row = await music_svc.music_album(album_id, _music_effective_uid(user))
    except Exception as exc:  # noqa: BLE001
        log.warning("music upstream failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": _upstream_error(exc), "album": {}, "retry": True}
        )
    if row is None:
        return JSONResponse({"ok": False, "error": "专辑不存在或取不到"}, status_code=404)
    return JSONResponse({"ok": True, "album": row})

@router.get("/api/music/artists/{artist_id}/albums", response_model=MusicAlbumListResponse)
async def api_music_artist_albums(request: Request, artist_id: str) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        items = await music_svc.music_artist_albums(
            artist_id, user_id=_music_effective_uid(user)
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("music upstream failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": _upstream_error(exc), "items": [],
             "source": "emby", "filter": "albums", "retry": True}
        )
    return JSONResponse({"ok": True, "items": items})

@router.get("/api/music/search", response_model=MusicSearchResponse)
async def api_music_search(
    request: Request, q: str = Query(""), limit: int = Query(24, ge=1, le=60)
) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    if not q.strip():
        return JSONResponse({"ok": True, "items": []})
    try:
        rows = await music_svc.music_search(q, limit, _music_effective_uid(user))
    except Exception as exc:  # noqa: BLE001
        log.warning("music upstream failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": _upstream_error(exc), "items": [],
             "source": "emby", "filter": "search", "retry": True}
        )
    return JSONResponse({"ok": True, "items": rows})

@router.get("/api/music/playlists", response_model=MusicPlaylistListResponse)
async def api_music_playlists(request: Request) -> JSONResponse:
    if _current_user(request) is None:
        return _denied_user()
    return JSONResponse({"ok": True, "items": playlists.scan()})

@router.get("/api/music/playlists/{name}", response_model=MusicPlaylistResponse)
async def api_music_playlist(request: Request, name: str) -> JSONResponse:
    if _current_user(request) is None:
        return _denied_user()
    path = playlists.find(name)
    if path is None:
        return JSONResponse({"ok": False, "error": "找不到这个歌单"}, status_code=404)
    files = playlists.entries(path)
    try:
        tracks = await music_svc.music_resolve_files(files)
    except Exception as exc:  # noqa: BLE001 - Emby 挂了歌单也不能 500
        log.warning("music upstream failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": _upstream_error(exc), "name": path.stem,
             "total": len(files), "missing": len(files), "tracks": [], "retry": True}
        )
    return JSONResponse(
        {
            "ok": True,
            "name": path.stem,
            "total": len(files),
            "missing": len(files) - len(tracks),
            "tracks": tracks,
        }
    )

@router.get("/api/music/favorites", response_model=MusicFavoritesResponse)
async def api_music_favorites(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    return JSONResponse({"ok": True, "items": music_svc.favorites_listing(user["id"])})

@router.post("/api/music/favorites", response_model=MusicFavoriteResponse)
async def api_music_favorite_set(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, MusicFavoriteUpdate)
    if not body.ref:
        return JSONResponse({"ok": False, "error": "缺条目"}, status_code=400)
    return JSONResponse(music_svc.favorites_set(user["id"], body.model_dump(), bool(body.on)))

@router.get("/api/music/recent", response_model=MusicItemsResponse)
async def api_music_recent(
    request: Request, limit: int = Query(50, ge=1, le=100)
) -> JSONResponse:
    """最近播放（decisions/0077）：优先用这个人 Emby 账号的跨设备记录，
    取不到再用状态库里的播放流水（0043/0084）。"""
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        rows = await music_svc.music_recent(_music_effective_uid(user), limit)
    except Exception as exc:  # noqa: BLE001
        log.warning("music upstream failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": _upstream_error(exc), "items": [],
             "source": "emby", "filter": "recent", "retry": True}
        )
    source = "emby"
    if not rows:
        rows = [r for r in music_svc.plays_tail(limit) if str(r.get("src") or "") == "emby"]
        source = "local"
    return JSONResponse({"ok": True, "items": rows, "source": source})

@router.get("/api/music/context", response_model=MusicContextResponse)
async def api_music_context(request: Request) -> JSONResponse:
    """当前 deck 用户对应的 Emby 账号（decisions/0077），页面用来显示「是谁的库」。"""
    user = _current_user(request)
    if user is None:
        return _denied_user()
    mapped = _music_emby_uid(user)
    bound = bool(mapped)
    default_used = (not bound) and bool(settings.emby_user)
    uid = _music_effective_uid(user)
    display_uid = uid or settings.emby_user
    info = None
    error = ""
    if display_uid:
        try:
            info = await music_svc.music_user(display_uid)
        except Exception as exc:  # noqa: BLE001 - 用户信息挂了不能把页面推回登录门
            log.warning("music upstream failed: %s", type(exc).__name__)
            error = _upstream_error(exc)
    return JSONResponse({
        "ok": True,
        "bound": bound,
        "default_used": default_used,
        "configured": bool(settings.emby_url and settings.emby_key and uid),
        "emby": info,
        "error": error,
        "retry": bool(error),
    })

@router.get("/api/music", response_model=MusicItemsResponse)
async def api_music(request: Request) -> JSONResponse:
    """音乐页数据（decisions/0075/0077）：用本人 Emby token 读最近播放 / 专辑。"""
    user = _current_user(request)
    if user is None:
        return _denied_user()
    flt = str(request.query_params.get("filter") or "recent")
    return JSONResponse(await music_svc.library(user, flt),
                        headers={"Cache-Control": "no-store"})
