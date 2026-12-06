"""`sso` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

from .deps import *

import logging

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/deck-go")
async def deck_go(request: Request, ticket: str = Query("")) -> HTMLResponse:
    # 预取/预渲染不发真请求、也不消耗票据（与 handoff 的 60s 幂等窗口双保险）
    hint = " ".join(
        str(request.headers.get(h, "")).lower()
        for h in ("sec-purpose", "purpose", "x-purpose", "x-moz")
    )
    if "prefetch" in hint or "preview" in hint or "prerender" in hint:
        return HTMLResponse("", status_code=204, headers={"Cache-Control": "no-store"})
    try:
        pay = handoff_svc.consume(ticket, host=request.headers.get("host", ""))
    except ValueError as exc:
        return _go_page(f"跳转失败：{exc}")
    svc = str(pay.get("svc") or "")
    user = accounts.find_user_by_id(str(pay.get("uid") or ""))
    if user is None:
        return _go_page("这个 deck 账号已经不存在了。")
    try:
        cred = await vault_svc.ensure_token(svc, user["id"])
        vault_svc.touch_used(user["id"], svc)
    except vault_svc.VaultError as exc:
        spec = sso_apps_svc.get(svc)
        label = spec.label if spec else svc
        target = (sso_svc.public_url(spec) + spec.default_then) if spec else "/"
        return _go_page(
            f"还没绑定 {label}（或绑定的密码已失效）。<br>"
            f"2 秒后跳到它的登录页，登录成功后到 deck 右上角「账号中心」补绑即可。",
            redirect=target)
    except Exception as exc:  # noqa: BLE001 - 应用侧网络故障别报 500
        log.warning("deck-go ensure_token failed: %s", type(exc).__name__)
        spec = sso_apps_svc.get(svc)
        target = (sso_svc.public_url(spec) + spec.default_then) if spec else "/"
        return _go_page(
            f"自动登录失败（应用那边暂时联系不上）：{type(exc).__name__}。<br>"
            f"2 秒后直接跳过去，你可以手动登录。", redirect=target)
    return HTMLResponse(
        _helper_html(svc, str(pay.get("then") or ""), cred),
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )

@router.post("/api/handoff/{svc}", response_model=HandoffResponse)
async def api_handoff(svc: str, request: Request) -> JSONResponse:
    """签发一次性跳转票据。

    2026-12（decisions/0088）：接受 `reader`/`krea` 别名并解析到 `calibre`；
    `capability=unsupported` 的服务直接 400；别名未指定落点时用展示层默认值
    （reader → `/reader/`，不是 calibre 的 `/`）。票据仍只绑底层服务。
    """
    user = _current_user(request)
    if user is None:
        return _denied_user()
    try:
        binding_key = catalog_svc.resolve(svc)
    except ValueError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    spec = sso_apps_svc.get(binding_key)
    if spec is not None and getattr(spec, "capability", "full") == "unsupported":
        return JSONResponse(
            {"error": "unsupported", "hint": "这个应用不支持免登录跳转"},
            status_code=400,
        )
    if not vault_svc.has(user["id"], binding_key):
        return JSONResponse(
            {"error": "not_bound", "hint": "先在「账号中心」里绑定这个应用的账号"},
            status_code=400,
        )
    body = await read_model(request, HandoffRequest)
    then = body.then
    if not then and binding_key != (svc or "").strip().lower():
        then = catalog_svc.default_then(svc)
    try:
        base, host = _handoff_url_base(binding_key, request)
        if not base:
            # 没有公网地址时票据无处落地（host 绑定会失败），明确让管理员先配置。
            return JSONResponse(
                {"error": "not_configured", "hint": "这个服务还没有配置公网地址"},
                status_code=400,
            )
        ticket = handoff_svc.issue(binding_key, user["id"], then, host=host)
    except ValueError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "url": f"{base}/deck-go?ticket={ticket}"})

@router.get("/api/dl-auth")
async def api_dl_auth(request: Request) -> Response:
    """`/dl/` 的 nginx auth_request 专用只读门（decisions/0085）。

    接受 v2 `deck_session`（deck 域）或 v2 `deck_sso`（应用域，父域 Cookie）；
    v1 旧会话不再为下载开门。返回 204/401，不写数据、不签发 Cookie。
    """
    if accounts.dl_auth_from_request(dict(request.cookies)) is None:
        return Response(status_code=401, headers={"Cache-Control": "no-store"})
    return Response(status_code=204, headers={"Cache-Control": "no-store"})

@router.get("/api/whoami", response_model=WhoamiResponse)
async def api_whoami(request: Request) -> Response:
    """给 nginx 的 auth_request 用：永远 200，用响应头 X-User 说"我是谁"。

    - 已登录 → X-User: 用户名（nginx 拿它做 Calibre-Web 的反代登录头）
    - 未登录 → X-User 为空（nginx 注入空值 → CW 走自己的登录页，fail-closed）
    这样即使 deck 挂了，nginx 的 auth_request 读不到头，也只会退化成"要登录"，
    而不是把请求放行成匿名可写。
    """
    user = accounts.whoami_from_request(dict(request.cookies))
    if user is None:
        # 保留现有 Bearer 本域回退（个人令牌/脚本调 whoami），不扩大权限。
        header = request.headers.get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer":
            try:
                user = accounts.token_user(value.strip())
            except Exception as exc:  # noqa: BLE001 - 令牌文件坏了也不该 500
                log.warning("whoami token parse failed: %s", type(exc).__name__)
                user = None
    name = (user or {}).get("name") or ""
    # 2026-11-03：除了 nginx 要的 X-User 头，**body 也要给一份 JSON**。
    # 听课/播客门户那侧的反查是 `json.loads(r.read())` 然后找 user/name 字段——
    # 我们以前只回头不给 body，它解析成 {} 就永远拿不到人，于是退回匿名
    # （用户看到的 `local` / 「未登录」就是这么来的）。
    out = JSONResponse(
        {"ok": True, "user": name},
        headers={"X-User": accounts.safe_header(name), "Cache-Control": "no-store"})

    # 评审 H-1：只读凭据（父域 sso / v1）只能展示身份，不能换完整 CW 会话。
    # 只有验签通过、受众为 session、代数和用户都对得上的 host-only v2 会话
    # 才算可写身份；sso/v1 不刷新、不代登。
    raw_session = request.cookies.get(accounts.COOKIE_NAME, "")
    claims = accounts.read_session_claims(raw_session)
    session_user = accounts.from_request(dict(request.cookies))
    writable = bool(
        session_user
        and claims
        and not claims.legacy
        and claims.aud == "session"
        and claims.uid == session_user.get("id")
    )

    # 只有有效 host-only v2 session 时才滑动刷新父域 sso；只带 sso 不续期。
    if writable:
        domain = net_svc.sso_cookie_domain(request)
        if domain:
            out.set_cookie(
                accounts.SSO_COOKIE,
                accounts.make_sso_session(claims.uid, claims.epoch, settings.sso_ttl),
                max_age=settings.sso_ttl,
                domain=domain,
                httponly=True,
                secure=net_svc.is_https(request.scope),
                samesite="lax",
                path="/",
            )

    # 2026-11-05：顺带保证「浏览器里的 CW 会话属于当前用户」。
    # 为什么并在这里：nginx 一个 location 只能一个 auth_request，
    # 没法再加第二个子请求；所以让这个"我是谁"顺便把会话也修好。
    # 只在**不匹配**时才登录（避免每次请求都登一次 CW）。
    # 评审 H-1：这段必须挂在 writable 上；只读 sso/v1 不能把身份升级成 CW 会话。
    if writable and name:
        try:
            raw = request.headers.get("cookie", "")
            have = book_svc._cw_session_of(raw)
            cur = book_svc._who_is(raw) if have else ""
            if not (cur and cur.lower() == name.lower()):
                cred = vault_svc.get_credential((session_user or {}).get("id") or "", "calibre") or {}
                uname = (cred.get("username") or "").strip()
                upass = cred.get("password") or ""
                if uname and upass:
                    sess = book_svc._cw_login(uname, upass)
                    if sess:
                        out.set_cookie("session", sess, domain=".tinyseven.cc",
                                       path="/", httponly=True, samesite="lax")
                        out.headers["X-Deck-Session-Fixed"] = "1"
                    else:
                        log.warning("[whoami] CW 登录失败（%s）", uname)
        except Exception as exc:  # noqa: BLE001 - 会话修不好也不能拖垮 whoami
            log.warning("[whoami] 会话检查异常: %s", type(exc).__name__)
    return out

@router.get("/api/bind", response_model=BindStatusResponse)
async def api_bind_get(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    return JSONResponse({"ok": True, "bind": vault_svc.status(user["id"])})

@router.post("/api/bind/{svc}", response_model=BindResponse)
async def api_bind_post(svc: str, request: Request) -> JSONResponse:
    """本人绑定自己的应用账号（管理员也一样：应用密码不经过别人）。

    三次机会实际只有一次：验证失败不落库，成功则覆盖旧凭据。
    这里也承认「同名字同密码」——两边应用用同一套号直接填两遍。
    """
    user = _current_user(request)
    if user is None:
        return _denied_bind()
    if svc not in vault_svc.SERVICES:
        return JSONResponse({"error": "not_found"}, status_code=404)
    body = await read_model(request, BindingCreate)
    username = (body.username or "").strip()
    password = body.password
    if not username or not password:
        return JSONResponse(
            {"error": "bad_request", "hint": "账号和密码都要填"}, status_code=400
        )
    try:
        await accounts.bind_user(user["id"], svc, username, password)
    except Exception as exc:  # noqa: BLE001 - 绑定失败按上游错误分类
        log.warning("vault bind failed: %s", type(exc).__name__)
        status, payload = accounts.bind_error(exc)
        return JSONResponse(payload, status_code=status)
    audit_svc.record("vault.bind", {"svc": svc, "username": username}, {"ok": True}, user=user["name"])
    return JSONResponse({"ok": True, "bind": vault_svc.status(user["id"])})

@router.delete("/api/bind/{svc}", response_model=BindResponse)
async def api_bind_delete(svc: str, request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    if svc not in vault_svc.SERVICES:
        return JSONResponse({"error": "not_found"}, status_code=404)
    removed = vault_svc.clear(user["id"], svc)

    audit_svc.record("vault.unbind", {"svc": svc}, {"ok": removed}, user=user["name"])
    return JSONResponse({"ok": True, "removed": removed, "bind": vault_svc.status(user["id"])})

@router.get("/api/sso-apps", response_model=SSOAppsResponse)
async def api_sso_apps(request: Request) -> JSONResponse:
    """支持免登录的应用清单：页面据此渲染绑定行、识别卡片。

    加一个新应用 = 在 `sso_svc.py` 的表里加一条 + 写个适配器，页面不用改。

    **有登录门**（decisions/0055）：这张表把家里有哪些应用、各自的主机名
    前缀与落点全列出来了，未登录的人不该拿到——那是免费的踩点清单。
    页面侧 `loadSSOApps()` 本来就带 try/catch 兜成空表，登录前拿 401
    不会影响任何渲染。
    """
    if _current_user(request) is None:
        return _denied_user()
    apps = []
    for a in sso_apps_svc.APPS:
        apps.append({
            "key": a.key,
            "label": a.label,
            "host": a.host,
            "kind": a.kind,
            "prefix": a.then_prefix,
            "default_then": a.default_then,
            "capability": getattr(a, "capability", "full") or "full",
            # 这里按应用自身地址判断，不能借用 reader 别名（calibre 同时是
            # 看书行的底层凭据，两者的配置依赖不同）。
            "configured": bool(
                sso_svc.public_url(a) or sso_svc.internal_url(a)
            ),
        })
    return JSONResponse({"ok": True, "apps": apps})
