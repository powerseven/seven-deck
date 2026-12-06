"""`auth` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

import logging

from .deps import *

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/me/settings", response_model=MeResponse)
async def api_me_settings(request: Request) -> JSONResponse:
    u = _current_user(request)
    if u is None:
        return _denied_user()
    return JSONResponse({
        "ok": True,
        "user": {"id": u.get("id"), "name": u.get("name"), "role": u.get("role") or "member"},
        "visibility": accounts.visibility_of(u),
        "my_links": accounts.my_links_of(u),
        "modules": accounts.MODULES,
    }, headers={"Cache-Control": "no-store"})

@router.put("/api/me/modules", response_model=UserResponse)
async def api_me_modules(request: Request) -> JSONResponse:
    u = _current_user(request)
    if u is None:
        return _denied_user()
    body = await read_model(request, ModuleUpdate)
    mods = body.modules
    if not isinstance(mods, list):
        return JSONResponse({"ok": False, "error": "modules 必须是数组"}, status_code=400)
    got = accounts.set_modules(u.get("id") or "", mods)
    if got is None:
        return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.put("/api/me/ext", response_model=UserResponse)
async def api_me_ext(request: Request) -> JSONResponse:
    """用户自助勾选「默认外链」10 条（2026-11-05）。只认 ext-* 前缀的 id。"""
    u = _current_user(request)
    if u is None:
        return _denied_user()
    body = await read_model(request, ExtUpdate)
    exts = body.ext
    if exts is not None and not isinstance(exts, list):
        return JSONResponse({"ok": False, "error": "ext 必须是数组或 null"}, status_code=400)
    if isinstance(exts, list):
        exts = [str(x) for x in exts if str(x).startswith("ext-")][:50]
    vis = accounts.visibility_of(u)
    vis["ext"] = exts
    got = accounts.set_visibility(u.get("id") or "", vis)
    if got is None:
        return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.post("/api/me/links", response_model=UserResponse)
async def api_me_link_add(request: Request) -> JSONResponse:
    u = _current_user(request)
    if u is None:
        return _denied_user()
    body = await read_model(request, LinkCreate)
    name = (body.name or "").strip()
    url = (body.url or "").strip()
    if not name or not url:
        return JSONResponse({"ok": False, "error": "name 和 url 都要填"}, status_code=400)
    if not (url.startswith("http://") or url.startswith("https://")):
        return JSONResponse({"ok": False, "error": "url 必须以 http:// 或 https:// 开头"}, status_code=400)
    got = accounts.add_my_link(u.get("id") or "", name[:40], url[:500])
    if got is None:
        return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.put("/api/me/links/{lid}", response_model=UserResponse)
async def api_me_link_update(lid: str, request: Request) -> JSONResponse:
    u = _current_user(request)
    if u is None:
        return _denied_user()
    body = await read_model(request, LinkUpdate)
    name = body.name
    url = body.url
    if url is not None and not (url.startswith("http://") or url.startswith("https://")):
        return JSONResponse({"ok": False, "error": "url 必须以 http 开头"}, status_code=400)
    got = accounts.update_my_link(u.get("id") or "", lid, name, url)
    if got is None:
        return JSONResponse({"ok": False, "error": "没这条链接"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.delete("/api/me/links/{lid}", response_model=OkResponse)
async def api_me_link_delete(lid: str, request: Request) -> JSONResponse:
    u = _current_user(request)
    if u is None:
        return _denied_user()
    got = accounts.delete_my_link(u.get("id") or "", lid)
    if got is None:
        return JSONResponse({"ok": False, "error": "没这条链接"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.get("/api/me/bindings", response_model=BindingListResponse)
async def api_me_bindings(request: Request) -> JSONResponse:
    u = _current_user(request)
    if u is None:
        return _denied_user()
    return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")},
                        headers={"Cache-Control": "no-store"})

@router.get("/api/me/bindings/check", response_model=BindingListResponse)
async def api_me_bindings_check(request: Request, svc: str = Query("")) -> JSONResponse:
    """用已存凭据**真实登录**一次，标出失效项（2026-11-05）。

    2026-12（decisions/0088）：可选 `?svc=` 只验一项；不传则对全部绑定项
    并发验证。别名 `reader`/`krea` 解析到 `calibre`，响应仍用展示 key。
    """
    u = _current_user(request)
    if u is None:
        return _denied_user()
    uid = u.get("id") or ""
    wanted = ""
    if svc:
        try:
            wanted = catalog_svc.resolve(svc)
        except ValueError:
            return JSONResponse({"ok": False, "error": "bad_request", "hint": "不认识的服务"},
                                status_code=400)

    states = await bindcheck_svc.verify_many(uid, [wanted] if wanted else None)
    rows = _bindings_snapshot(uid)
    result = []
    for r in rows:
        if wanted and r["binding_key"] != wanted:
            continue
        if not r["bound"]:
            r["valid"] = None          # 未绑定，不判有效/失效
        else:
            state = states.get(r["key"])
            if state is not None:
                # 验证刚写过库，重新读取状态；直接按 state 派生避免同事务缓存问题。
                status = {
                    "ok": "bound",
                    "auth_failed": "stale",
                    "mismatch": "stale",
                    "unreachable": "service_offline",
                    "unconfigured": "unconfigured",
                }.get(state, r["status"])
                r["status"] = status
                r["valid"] = catalog_svc.valid_of(status)
            else:
                r["valid"] = catalog_svc.valid_of(r["status"])
        result.append(r)
    return JSONResponse({"ok": True, "bindings": result}, headers={"Cache-Control": "no-store"})

@router.post("/api/me/bindings/{svc}", response_model=BindingListResponse)
async def api_me_bind(svc: str, request: Request) -> JSONResponse:
    u = _current_user(request)
    if u is None:
        return _denied_user()
    try:
        binding_key = catalog_svc.resolve(svc)
    except ValueError:
        return JSONResponse({"ok": False, "error": "bad_request", "hint": "不认识的服务"},
                            status_code=400)
    body = await read_model(request, BindingCreate)
    username = (body.username or "").strip()
    password = body.password
    if not username or not password:
        return JSONResponse({"ok": False, "error": "账号和密码都要填"}, status_code=400)
    try:
        await _bind_user_svc(u.get("id") or "", binding_key, username, password, source="self")
    except Exception as exc:  # noqa: BLE001
        log.warning("bind user failed: %s", type(exc).__name__)
        audit_svc.record(
            "binding.bind",
            {"service": binding_key, "requested": svc, "username": username},
            {"ok": False, "error": accounts.bind_error(exc)[1].get("error", "")},
            user=u.get("name") or "",
        )
        return _bind_error(exc)
    audit_svc.record(
        "binding.bind",
        {"service": binding_key, "requested": svc, "username": username, "source": "self"},
        {"ok": True},
        user=u.get("name") or "",
    )
    return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")})

@router.delete("/api/me/bindings/{svc}", response_model=BindingListResponse)
async def api_me_unbind(svc: str, request: Request) -> JSONResponse:
    u = _current_user(request)
    if u is None:
        return _denied_user()
    try:
        binding_key = catalog_svc.resolve(svc)
    except ValueError:
        return JSONResponse({"ok": False, "error": "bad_request", "hint": "不认识的服务"},
                            status_code=400)
    removed = vault_svc.clear(u.get("id") or "", binding_key)
    audit_svc.record(
        "binding.unbind",
        {"service": binding_key, "requested": svc},
        {"ok": bool(removed)},
        user=u.get("name") or "",
    )
    return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")})

@router.get("/api/ensure-book-session")
async def ensure_book_session(request: Request) -> Response:
    u = _current_user(request)
    if u is None:
        return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)

    raw_cookie = request.headers.get("x-orig-cookie") or request.headers.get("cookie", "")
    want = (u.get("name") or "").strip()
    have = book_svc._cw_session_of(raw_cookie)
    cur = book_svc._who_is(raw_cookie) if have else ""

    if cur and cur.lower() == want.lower():
        return Response(status_code=204)          # 已经是对的，放行

    cred = vault_svc.get_credential(u.get("id") or "", "calibre") or {}
    uname = (cred.get("username") or "").strip()
    upass = cred.get("password") or ""
    if not uname or not upass:
        return JSONResponse({"ok": False, "error": "未绑定书库账号，请先在「账号中心」里绑定 Calibre-Web"}, status_code=403)

    new_sess = book_svc._cw_login(uname, upass)
    if not new_sess:
        return JSONResponse({"ok": False, "error": "书库账号登录失败，请检查绑定密码"}, status_code=502)

    resp = Response(status_code=204)
    resp.set_cookie("session", new_sess, domain=".tinyseven.cc", path="/", httponly=True, samesite="lax")
    resp.headers["X-Deck-Session-Fixed"] = "1"
    return resp

@router.get("/api/bootstrap-status", response_model=BootstrapStatusResponse)
async def bootstrap_status() -> dict:
    """账号库是不是空的。空 = 第一次启用，登录页显示「创建管理员」。"""
    return {"has_users": accounts.count_users() > 0}

@router.post("/api/login", response_model=MeResponse)
async def api_login(request: Request) -> JSONResponse:
    body = await read_model(request, LoginRequest)
    name = body.name.strip()
    password = body.password

    # 防御性 fail-closed：Cookie 拆分后，可写会话只允许在 deck 主入口签发。
    # 当前 nginx 本来没把 /api/login 暴露到 book/ting/pod；这条防的是将来配错。
    if settings.cookie_split and not net_svc.is_deck_host(request):
        return JSONResponse(
            {"error": "wrong_host", "hint": "请在 deck 主入口登录"}, status_code=403
        )

    ip = net_svc.client_ip(request.scope)
    key = login_limit_svc.login_key(name, ip)
    allowed, retry_after = login_limit_svc.limiter.check(key)
    if not allowed:
        # 被限流时不验密码、不建首账号，也不区分用户是否存在。
        audit_svc.record(
            "auth.login.blocked",
            {"ip": ip, "name": name[:64]},
            {"ok": False, "reason": "rate_limit", "retry_after": retry_after},
        )
        return JSONResponse(
            {"error": "rate_limited", "retry_after": retry_after},
            status_code=429,
            headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
        )

    if accounts.count_users() == 0:
        # 第一次启用：创建的人自动成为管理员（密码下限按管理员 10 位）
        try:
            user = accounts.add_user(name, password, role="admin")
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        login_limit_svc.limiter.reset(key)
    else:
        user = accounts.check_login(name, password)
        if user is None:
            login_limit_svc.limiter.consume(key)
            return JSONResponse(
                {"error": "unauthorized", "hint": "姓名或密码不对"}, status_code=401
            )
        login_limit_svc.limiter.reset(key)

    session = accounts.make_session(user["id"], accounts.session_epoch(user))
    sso_cookie = accounts.make_sso_session(user["id"], accounts.session_epoch(user), settings.sso_ttl)
    saved = accounts.parse_saved(request.cookies.get(accounts.SAVED_COOKIE, ""))
    saved = [v for v in saved if accounts.session_uid(v) != user["id"]] + [session]

    resp = JSONResponse({"ok": True, "user": accounts.public_view(user)})
    # 两枚 Cookie 的 domain/secure/生命周期统一收敛到 helper（decisions/0085）：
    # deck_session host-only，deck_sso 父域短命只读；`secure` 跟着协议走。
    accounts.issue_session_cookies(resp, request, session, sso_cookie)
    # 这台设备记住这个人，之后「谁在用」可以直接切（decisions/0031）。
    # deck_saved 保持 host-only（不放 Domain），只存 v2 aud=session。
    resp.set_cookie(
        accounts.SAVED_COOKIE,
        ",".join(saved),
        max_age=accounts.SESSION_TTL,
        httponly=True,
        secure=net_svc.is_https(request.scope),
        samesite="lax",
        path="/",
    )
    return resp

@router.post("/api/logout", response_model=OkResponse)
async def api_logout(request: Request) -> JSONResponse:
    """退出当前这个人的登录态；设备上记住的其他人还在（decisions/0031）。"""
    current = request.cookies.get(accounts.COOKIE_NAME, "")
    uid = accounts.session_uid(current)
    saved = [v for v in accounts.parse_saved(request.cookies.get(accounts.SAVED_COOKIE, "")) if accounts.session_uid(v) != uid]
    resp = JSONResponse({"ok": True})
    # 2026-11-05: 登出必须真登出。历史上有两份同名 session（host-only 遗留 + 父域），
    # 只删一种，另一份还在 -> 中间件看到「有 CW 会话、没 deck 会话」就自动代登。
    for _dom in (None, net_svc.sso_cookie_domain(request)):
        resp.delete_cookie(accounts.COOKIE_NAME, path="/", domain=_dom)
        resp.delete_cookie(accounts.SSO_COOKIE, path="/", domain=_dom)
        resp.delete_cookie("session", path="/", domain=_dom)
    for _n in ("reader_sid", "ts_abs", "ts_user"):
        resp.delete_cookie(_n, path="/")
    # 60 秒内跳过 SSO 自动登录，否则删完 cookie 的同一链里就被拉回去
    resp.set_cookie("deck_logged_out", "1", max_age=60, path="/",
                    httponly=True, samesite="lax", secure=net_svc.is_https(request.scope))
    if saved:
        resp.set_cookie(
            accounts.SAVED_COOKIE, ",".join(saved),
            max_age=accounts.SESSION_TTL, httponly=True, secure=net_svc.is_https(request.scope),
            samesite="lax", path="/",
        )
    else:
        resp.delete_cookie(accounts.SAVED_COOKIE, path="/")
    return resp

@router.post("/api/logout/all", response_model=OkResponse)
async def api_logout_all(request: Request) -> JSONResponse:
    """这台设备上所有人一起退出。"""
    resp = JSONResponse({"ok": True})
    for _dom in (None, net_svc.sso_cookie_domain(request)):
        resp.delete_cookie(accounts.COOKIE_NAME, path="/", domain=_dom)
        resp.delete_cookie(accounts.SSO_COOKIE, path="/", domain=_dom)
        resp.delete_cookie("session", path="/", domain=_dom)
    resp.delete_cookie(accounts.SAVED_COOKIE, path="/")
    for _n in ("reader_sid", "ts_abs", "ts_user"):
        resp.delete_cookie(_n, path="/")
    resp.set_cookie("deck_logged_out", "1", max_age=60, path="/",
                    httponly=True, samesite="lax", secure=net_svc.is_https(request.scope))
    return resp

@router.get("/api/sessions", response_model=SessionsResponse)
async def api_sessions(request: Request) -> JSONResponse:
    """这台设备上登录过的人（「谁在用」列表，decisions/0031）。

    不需要当前登录态：退出后还要能选人。凭据就是 httponly 的 deck_saved，
    设备上已经存着这些会话——列出名字不增加新的访问能力。
    """
    active = accounts.session_uid(request.cookies.get(accounts.COOKIE_NAME, ""))
    rows = []
    for value in accounts.parse_saved(request.cookies.get(accounts.SAVED_COOKIE, "")):
        user = accounts.find_user_by_id(accounts.session_uid(value))
        if not user:
            continue
        view = accounts.public_view(user)
        view["active"] = accounts.session_uid(value) == active
        rows.append(view)
    return JSONResponse({"sessions": rows})

@router.post("/api/switch", response_model=UserResponse)
async def api_switch(request: Request) -> JSONResponse:
    """切到这台设备上登录过的另一个成员。没登录过的人切不过去。

    同样不需要当前登录态（退出后直接选人）；白名单就是 deck_saved。
    """
    body = await read_model(request, SwitchRequest)
    want = body.id or ""
    for value in accounts.parse_saved(request.cookies.get(accounts.SAVED_COOKIE, "")):
        if accounts.session_uid(value) != want:
            continue
        user = accounts.find_user_by_id(want)
        if not user or not accounts.session_ok(user, value):
            continue
        resp = JSONResponse({"ok": True, "user": accounts.public_view(user)})
        sso_cookie = accounts.make_sso_session(user["id"], accounts.session_epoch(user), settings.sso_ttl)
        accounts.issue_session_cookies(resp, request, value, sso_cookie)
        return resp
    return JSONResponse(
        {"error": "not_saved", "hint": "这个人还没在这台设备上登录过，先点「添加成员」"},
        status_code=404,
    )

@router.get("/api/me", response_model=MeResponse)
async def api_me(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    # 前端 openApp() 用 ME.vault 判断「这个人有没有这个应用的凭据」：
    # 有才走 /api/handoff 免登票据，没有就直连（=要手输密码）。
    # 这个字段曾漏掉，导致**所有人点卡片都直连**、免登形同虚设（2026-11-03 实测）。
    payload = dict(user)
    payload["vault"] = vault_svc.status(user["id"])
    return JSONResponse({"ok": True, "user": payload})

@router.post("/api/me/password", response_model=OkResponse)
async def api_change_password(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, PasswordChangeRequest)
    try:
        accounts.change_password(str(user["id"]), body.old or "", body.new or "")
    except ValueError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    return JSONResponse({"ok": True})

@router.get("/api/tokens", response_model=TokenListResponse)
async def api_tokens(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    return JSONResponse({"tokens": accounts.list_tokens(str(user["id"]))})

@router.post("/api/tokens", response_model=TokenCreateResponse)
async def api_token_create(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, TokenCreate)
    try:
        row = accounts.issue_token(str(user["id"]), body.label or "")
    except ValueError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "token": row["token"], "id": row["id"], "label": row["label"]})

@router.delete("/api/tokens/{token_id}", response_model=OkResponse)
async def api_token_revoke(token_id: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    ok = accounts.revoke_token(str(user["id"]), token_id)
    return JSONResponse({"ok": ok}, status_code=200 if ok else 404)
