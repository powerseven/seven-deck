"""`media` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

from .deps import *

router = APIRouter()


@router.get("/api/bookmarks", response_model=BookmarkListResponse)
async def api_bookmarks_get(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    return JSONResponse({"ok": True, "bookmarks": _bm_view(user["id"])})

@router.post("/api/bookmarks", response_model=BookmarkResponse)
async def api_bookmarks_post(request: Request) -> JSONResponse:
    """加一条自己的收藏。名字与网址必填，网址只收 http(s)。"""
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, BookmarkCreate)
    try:
        item = bookmarks_svc.add(user["id"], body.name, body.url, body.desc)
    except bookmarks_svc.BookmarkError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)

    audit_svc.record("bookmark.add", {"name": item["name"], "url": item["url"]}, {"ok": True}, user=user["name"])
    return JSONResponse({"ok": True, "bookmark": item})

@router.patch("/api/bookmarks/{bid}", response_model=BookmarkResponse)
async def api_bookmarks_patch(bid: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, BookmarkUpdate)
    try:
        item = bookmarks_svc.update(
            user["id"], bid,
            name=body.name,
            url=body.url,
            desc=body.desc,
        )
    except bookmarks_svc.BookmarkError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)

    audit_svc.record("bookmark.edit", {"id": bid, "name": item["name"], "url": item["url"]}, {"ok": True}, user=user["name"])
    return JSONResponse({"ok": True, "bookmark": item})

@router.delete("/api/bookmarks/{bid}", response_model=OkResponse)
async def api_bookmarks_delete(bid: str, request: Request) -> JSONResponse:
    """删掉自己的一条收藏（内置默认删不掉）。"""
    user = _current_user(request)
    if user is None:
        return _denied_user()
    removed = bookmarks_svc.delete(user["id"], bid)
    if not removed:
        return JSONResponse({"error": "not_found", "hint": "没有这条收藏"}, status_code=404)

    audit_svc.record("bookmark.delete", {"id": bid}, {"ok": True}, user=user["name"])
    return JSONResponse({"ok": True})

@router.get("/api/annotations/{book_id}", response_model=AnnotationsResponse)
async def api_annotations_get(book_id: str, request: Request) -> JSONResponse:
    uid, err = await _annotation_user(request, _current_user(request))
    if not uid:
        return JSONResponse({"ok": False, "error": err or "need-user-identity"}, status_code=401)
    try:
        items = annotations_svc.list_for(uid, book_id)
    except annotations_svc.AnnotationError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "items": items})

@router.put("/api/annotations/{book_id}", response_model=AnnotationSaveResponse)
async def api_annotations_put(book_id: str, request: Request) -> JSONResponse:
    """整本覆盖（前端发当前全集），重复执行结果一样。"""
    if not await _calibre_ok(request):
        return JSONResponse({"ok": False, "error": "need-calibre-login"}, status_code=401)
    # Calibre-Web 的 `session` 也是 Cookie 凭据：非安全方法必须过同源校验，
    # 不能只靠 SameSite（decisions/0085 G6）。Bearer 路径本来就不走这里。
    if not net_svc.origin_ok(request.scope):
        return JSONResponse({"ok": False, "error": "csrf_rejected"}, status_code=403)
    uid, err = await _annotation_user(request, _current_user(request))
    if not uid:
        return JSONResponse({"ok": False, "error": err or "need-user-identity"}, status_code=401)
    body = await read_model(request, AnnotationsReplace)
    items = [item.model_dump() for item in body.items]
    try:
        saved = annotations_svc.replace(uid, book_id, items)
    except annotations_svc.AnnotationError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "count": len(saved)})

@router.get("/api/player/history", response_model=PlayerHistoryResponse)
async def api_player_history(request: Request) -> JSONResponse:
    """最近在听（decisions/0043）：deck 本地只读清单。"""
    if _current_user(request) is None:
        return _denied_user()
    return JSONResponse(
        {"ok": True, "items": plays_svc.tail(int(request.query_params.get("limit") or 20))}
    )

@router.post("/api/player/history", response_model=PlayerHistorySaveResponse)
async def api_player_history_post(request: Request) -> JSONResponse:
    """页面上报「开播」。登录门在路由上；同条 60 秒内重复上报会自动省掉。"""
    if _current_user(request) is None:
        return _denied_user()
    body = await read_model(request, PlayerHistoryCreate)
    row = plays_svc.record(
        {
            "src": body.src or "",
            "ref": body.ref or "",
            "ep": body.ep or "",
            "title": body.title or "",
            "sub": body.sub or "",
        }
    )
    if body.ref:
        deck_svc.invalidate_now()
        return JSONResponse({"ok": True, "recorded": bool(row)})
    return JSONResponse({"ok": False, "error": "缺条目"}, status_code=400)

@router.post("/api/player/position", response_model=PlayerSpotSaveResponse)
async def api_player_position(request: Request) -> JSONResponse:
    """播放位置进 deck 续播账（decisions/0044）：只记本地，不碰外部。"""
    if _current_user(request) is None:
        return _denied_user()
    body = await read_model(request, PlayerPositionUpdate)
    result = await player_svc.spot_save(body.model_dump())
    deck_svc.invalidate_now()
    return JSONResponse(result)

@router.get("/api/player/resume", response_model=PlayerResumeResponse)
async def api_player_resume(request: Request) -> JSONResponse:
    """页面进来问一次：最后播到哪，能不能接上（decisions/0044）。"""
    if _current_user(request) is None:
        return _denied_user()
    return JSONResponse(await player_svc.resume_top())

@router.get("/api/player/{source}/{ref}/lyrics", response_model=PlayerLyricsResponse)
async def api_player_lyrics(source: str, ref: str, request: Request) -> JSONResponse:
    """歌词（decisions/0042）：Emby 音源内嵌 LRC。没有就回空行。"""
    if _current_user(request) is None:
        return _denied_user()
    return JSONResponse(await player_svc.lyrics(source, ref, _current_user(request)))

@router.get("/api/player/{source}/{ref}", response_model=PlayerResolveResponse)
async def api_player_resolve(source: str, ref: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    return JSONResponse(
        await player_svc.resolve(
            source, ref, request.query_params.get("episode", ""), user
        )
    )

@router.get("/api/player/{source}/{ref}/{index}")
async def api_player_audio(
    source: str, ref: str, index: int, request: Request
) -> Response:
    """音频字节流：浏览器带 deck cookie 来，上游令牌只活在服务端。"""
    user = _current_user(request)
    if user is None:
        return _denied_user()
    return await player_svc.stream(
        source, ref, int(index), request.headers.get("range", ""), user
    )

@router.post("/api/player/{source}/{ref}/progress", response_model=PlayerProgressResponse)
async def api_player_progress(source: str, ref: str, request: Request) -> JSONResponse:
    """播放进度上报；写不回也要说话，别让页面白等。"""
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, PlayerProgressUpdate)
    result = await player_svc.save(
        source,
        ref,
        body.position or 0.0,
        body.duration or 0.0,
        body.episode or "",
    )
    deck_svc.invalidate_now()
    return JSONResponse(result)

@router.get("/api/my-password/{svc}", response_model=MyPasswordResponse)
async def api_my_password(svc: str, request: Request) -> JSONResponse:
    """「复制密码」只给本人。管理员的 role 也拿不到别人的——按本人 uid 取。"""
    user = _current_user(request)
    if user is None:
        return _denied_user()
    cred = vault_svc.get_credential(user["id"], svc)
    if not cred or not cred.get("password"):
        return JSONResponse({"error": "not_bound", "hint": "这个应用还没给你建号"},
                            status_code=404)
    return JSONResponse({"ok": True, "svc": svc, "username": cred.get("username"),
                         "password": cred.get("password")},
                        headers={"Cache-Control": "no-store"})
