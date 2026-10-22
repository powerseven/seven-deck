from __future__ import annotations

import json
import logging
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import proxy as abs_proxy
from . import users, vault, handoff as sso
from . import bookmarks as bm
from . import summaries as sums
from .adapters.abs import AbsAdapter
from .adapters.emby import EmbyAdapter
from .ask import ask, confirm
from .config import ROOT, settings
from .mcp_http import McpHttpMiddleware
from .mcp_tools import build_mcp_server
from .probe import probe_health
from .registry import health_targets
from .snapshot import get_snapshot
from .users import COOKIE_NAME, SESSION_TTL, binding_of

log = logging.getLogger(__name__)


def create_app(mcp_token: str | None = None) -> FastAPI:
    """应用工厂。`mcp_token` 允许测试覆盖；生产走 `settings.mcp_token`。"""
    token = settings.mcp_token if mcp_token is None else mcp_token

    mcp_manager = None
    mcp_app = None
    if token:
        mcp = build_mcp_server()
        # host=0.0.0.0 关闭 SDK 默认的 localhost-only DNS rebinding 白名单：
        # 请求来自 Lucky 反代，Host 是 deck.tinyseven.cc。身份校验由 McpHttpMiddleware 负责。
        mcp_app = mcp.streamable_http_app(streamable_http_path="/mcp", host="0.0.0.0")
        mcp_manager = mcp.session_manager

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # 这两个没有长期令牌，只能现登一次播种（decisions/0014、0016）
        for seed, label in ((vault.seed_calibre, "Calibre-Web"), (vault.seed_moviepilot, "MoviePilot")):
            try:
                seeded = await seed()
                if seeded:
                    log.info("vault: %s 已播种 %s", label, ",".join(seeded))
            except Exception as exc:  # noqa: BLE001 - 播种失败不能挡住整站
                log.warning("vault %s seed failed: %s", label, exc)
        try:
            if mcp_manager is None:
                yield
            else:
                async with mcp_manager.run():
                    yield
        finally:
            # ABS 代管的常驻连接池随进程收摊（decisions/0012）
            await abs_proxy.close_client()

    app = FastAPI(
        title="Seven's Deck",
        version="0.3.0",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    @app.get("/api/health")
    async def health() -> dict:
        return {"ok": True, "version": app.version, "mcp": bool(token)}

    @app.get("/api/health/services")
    async def service_health() -> dict:
        """健康点单独一个接口，避免内网不可达的服务拖慢首屏（见 decisions/0001 风险项）。"""
        try:
            result = await probe_health(settings, health_targets())
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc), "up": {}}
        return {"ok": True, "up": result}

    # ── 账号与会话（decisions/0011）─────────────────────────────────────

    def _current_user(request: Request) -> dict | None:
        try:
            return users.from_request(dict(request.cookies))
        except Exception:  # noqa: BLE001 - 会话坏掉就当没登录
            return None

    def _denied_user() -> JSONResponse:
        return JSONResponse(
            {"error": "unauthorized", "hint": "先登录（/login）"}, status_code=401
        )

    def _denied_bind() -> JSONResponse:
        """绑定被拒时的说法要说清是「deck 的登录态没了」，不是应用那边的事。"""
        return JSONResponse(
            {
                "error": "unauthorized",
                "hint": "deck 的登录态没了：刷新页面重新登录，再来绑定（这不是应用账号的问题）",
            },
            status_code=401,
        )

    def _check_token(request: Request) -> JSONResponse | None:
        """口令路径（除了成员的登录 cookie，大人的另一个门）。

        `/mcp` 和自动化客户端用 `MCP_TOKEN`；有了成员 cookie 后，
        页面上的人不用它。两把钥匙都能进 `/api/ask`——谁跟请求走算谁。
        """
        if not token:
            return JSONResponse({"error": "ask_disabled"}, status_code=404)
        header = request.headers.get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(value.strip(), token):
            return JSONResponse(
                {"error": "unauthorized", "hint": "需要登录或 MCP_TOKEN"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="seven-deck"'},
            )
        return None

    @app.get("/api/bootstrap-status")
    async def bootstrap_status() -> dict:
        """账号库是不是空的。空 = 第一次启用，登录页显示「创建管理员」。"""
        return {"has_users": users.count_users() > 0}

    @app.get("/login")
    async def login_page() -> object:
        """登录页的短地址：web/ 下是 login.html，这里做个名字上的跳转。"""
        from fastapi.responses import RedirectResponse

        return RedirectResponse("/login.html", status_code=307)

    @app.post("/api/login")
    async def api_login(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        name = str(body.get("name", "")).strip()
        password = str(body.get("password", ""))

        if users.count_users() == 0:
            # 第一次启用：创建的人自动成为管理员
            try:
                user = users.add_user(name, password, role="admin")
            except ValueError as exc:
                return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        else:
            user = users.check_login(name, password)
            if user is None:
                return JSONResponse(
                    {"error": "unauthorized", "hint": "姓名或密码不对"}, status_code=401
                )

        resp = JSONResponse({"ok": True, "user": user})
        resp.set_cookie(
            COOKIE_NAME,
            users.make_session(user["id"]),
            max_age=SESSION_TTL,
            httponly=True,
            samesite="lax",
            path="/",
        )
        return resp

    @app.post("/api/logout")
    async def api_logout() -> JSONResponse:
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE_NAME, path="/")
        return resp

    @app.get("/api/me")
    async def api_me(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return JSONResponse({"ok": True, "user": user})

    def _admin(request: Request) -> JSONResponse | dict:
        """管理员校验。是管理员返回用户 dict，否则返回 401/403 响应。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        if user.get("role") != "admin":
            return JSONResponse(
                {"error": "forbidden", "hint": "只有管理员能做这件事"}, status_code=403
            )
        return user

    @app.get("/api/service-users")
    async def api_service_users(request: Request) -> JSONResponse:
        """Emby / Audiobookshelf 上的账号清单，给管理员挑绑定时用。"""
        if not isinstance((admin := _admin(request)), dict):
            return admin
        try:
            emby_rows = await EmbyAdapter(settings).list_server_users()
        except Exception:  # noqa: BLE001
            emby_rows = []
        try:
            abs_rows = await AbsAdapter(settings).list_server_users()
        except Exception:  # noqa: BLE001
            abs_rows = []
        return JSONResponse(
            {"ok": True, "emby": emby_rows, "abs": abs_rows}
        )

    @app.get("/api/users")
    async def api_users(request: Request) -> JSONResponse:
        if not isinstance((admin := _admin(request)), dict):
            return admin
        return JSONResponse({"ok": True, "users": users.list_users()})

    @app.post("/api/users")
    async def api_users_add(request: Request) -> JSONResponse:
        if not isinstance((admin := _admin(request)), dict):
            return admin
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        try:
            user = users.add_user(str(body.get("name", "")), str(body.get("password", "")))
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "user": user})

    @app.patch("/api/users/{uid}")
    async def api_users_patch(uid: str, request: Request) -> JSONResponse:
        if not isinstance((admin := _admin(request)), dict):
            return admin
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        password = body.get("password")
        bindings = body.get("bindings")
        try:
            user = users.update_user(
                uid,
                password=str(password) if password is not None else None,
                bindings=bindings if isinstance(bindings, dict) else None,
            )
        except (ValueError, TypeError) as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        if user is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"ok": True, "user": user})

    @app.delete("/api/users/{uid}")
    async def api_users_delete(uid: str, request: Request) -> JSONResponse:
        if not isinstance((admin := _admin(request)), dict):
            return admin
        try:
            removed = users.delete_user(uid)
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        if not removed:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"ok": True})

    # ── 跨应用免登录（decisions/0012）─────────────────────────────────
    # 管理员的 `.env` 长期令牌直接播种；家人各绑各的（应用账号名+密码）。
    try:
        seeded = vault.seed_from_env()
        if seeded:
            log.info("vault: 管理员密钥已播种 %s", ",".join(seeded))
    except Exception as exc:  # noqa: BLE001 - 播种失败不能挡住整站
        log.warning("vault seed failed: %s", exc)

    abs_proxy.mount(app)

    _GO_CSS = (
        "background:var(--bg,#141414);color:var(--tx,#eee);font:14px/1.6 system-ui,"
        "sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px;"
        "text-align:center"
    )

    def _go_page(text: str, link: bool = True) -> HTMLResponse:
        back = '<p><a href="/" style="color:var(--acc,#7cc4ff);text-decoration:none">← 回首页</a></p>' if link else ""
        return HTMLResponse(
            f'<!doctype html><meta charset="utf-8"><body style="{_GO_CSS}"><div>{text}{back}</div></body>',
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    def _helper_html(svc: str, then: str, cred: dict) -> str:
        """把「这个人」的会话写进这个域名的 localStorage，然后跳进应用。

        页面本身跑在应用域名上（deck 域原住 ABS；Emby 走 Lucky 的 /deck-go
        转发），所以脚本能直接写那个域的存储。token 只出现在这一跳的
        HTML 里（TLS 之下），票据一次一用。会话不到位时应用自己会弹出
        登录页——本页绝不挡道。
        """
        js = json.dumps
        if svc == "abs":
            body_js = (
                "try{localStorage.setItem('token'," + js(cred["token"]) + ")}catch(e){}"
            )
            nav = "try{location.replace(then)}catch(e){location.replace('/')}"
        elif svc == "calibre":
            # Calibre-Web 的会话绑在「登录时那个客户端」的 IP+UA 上，服务端换好的
            # cookie 交给浏览器用不了（实测：换 UA 或代理改写 X-Forwarded-For 都掉登录）。
            # 所以让浏览器自己在 book 域上登一次：先取 csrf，再 POST /login。
            # 账号密码只在这一跳的页面里出现一次（TLS 之下、一次性票据、单次用）。
            cred_js = js(
                {
                    "username": cred.get("username") or "",
                    "password": cred.get("password") or "",
                }
            )
            body_js = (
                "var c=" + cred_js + ";"
                "fetch('/login',{credentials:'same-origin'}).then(function(r){return r.text()})"
                ".then(function(h){"
                "var m=h.match(/name=\\\"csrf_token\\\"[^>]*value=\\\"([^\\\"]+)\\\"/)"
                "||h.match(/value=\\\"([^\\\"]+)\\\"[^>]*name=\\\"csrf_token\\\"/);"
                "var t=m?m[1]:'';"
                "return fetch('/login',{method:'POST',credentials:'same-origin',"
                "headers:{'Content-Type':'application/x-www-form-urlencoded'},"
                "body:'username='+encodeURIComponent(c.username)+'&password='+encodeURIComponent(c.password)"
                "+'&csrf_token='+encodeURIComponent(t)+'&next='+encodeURIComponent(then)});"
                "}).then(function(){location.replace(then)}).catch(function(){location.replace('/login')})"
            )
            nav = ""
        elif svc == "moviepilot":
            # MoviePilot 把 JWT 放在 localStorage["auth"]（Pinia 的 auth store，
            # persist 打开）。形状是照它自己的前端代码抄的：token/remember/originalPath
            body_js = (
                "try{localStorage.setItem('auth',JSON.stringify({token:"
                + js(cred["token"])
                + ",remember:true,originalPath:null}))}catch(e){}"
            )
            nav = "try{location.replace(then)}catch(e){location.replace('/#/dashboard')}"
        else:
            # servercredentials3 的形状来自 Emby 官方 apiclient credentials.js
            # （StorageKey="servercredentials3"，Servers[] 按 Id 站点逐条匹配）
            body_js = (
                "(function(){var k='servercredentials3',sid=" + js(cred.get("server_id") or "")
                + ";var c={};try{c=JSON.parse(localStorage.getItem(k)||'{}')}catch(e){}"
                + "c.Servers=Array.isArray(c.Servers)?c.Servers:[];var e=null;"
                + "for(var i=0;i<c.Servers.length;i++){if(String(c.Servers[i].Id||'').toLowerCase()"
                + "===String(sid).toLowerCase()){e=c.Servers[i];break}}"
                + "var now=Date.now();if(!e){e={Id:sid,DateLastAccessed:now};c.Servers.push(e)}"
                + "e.Id=sid;e.UserId=" + js(cred.get("token_user_id") or "")
                + ";e.AccessToken=" + js(cred["token"])
                + ";e.DateLastAccessed=now;e.ManualAddress=location.origin;e.ConnectionMode=1;"
                + "try{localStorage.setItem(k,JSON.stringify(c))}catch(e){}})()"
            )
            nav = "try{location.replace(then)}catch(e){location.replace('/')}"
        return (
            '<!doctype html><meta charset="utf-8"><title>跳转中…</title>'
            '<pre style="font:13px system-ui;color:#888;margin:24px">正在进入，稍候…</pre>'
            "<script>(function(){var then=" + js(then) + ";"
            + body_js
            + (";" + nav if nav else "")
            + "})();</script>"
        )

    @app.get("/deck-go")
    async def deck_go(request: Request, ticket: str = Query("")) -> HTMLResponse:
        try:
            pay = sso.consume(ticket, host=request.headers.get("host", ""))
        except ValueError as exc:
            return _go_page(f"跳转失败：{exc}")
        svc = str(pay.get("svc") or "")
        user = users.find_user_by_id(str(pay.get("uid") or ""))
        if user is None:
            return _go_page("这个 deck 账号已经不存在了。")
        try:
            cred = await vault.ensure_token(svc, user["id"])
        except vault.VaultError as exc:
            return _go_page(f"免登录失败：{exc}<br>先到首页右上角「应用绑定」处理。")
        except Exception as exc:  # noqa: BLE001 - 应用侧网络故障别报 500
            return _go_page(f"免登录失败（应用那边暂时联系不上）：{type(exc).__name__}: {exc}")
        return HTMLResponse(
            _helper_html(svc, str(pay.get("then") or ""), cred),
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    def _handoff_url_base(svc: str, request: Request) -> tuple[str, str]:
        """票据要落到哪个域名。（deck 域 = 本请求的 Host；Emby/Calibre 域 = 公网地址）"""
        if svc == "abs":
            host = request.headers.get("host", "")
            proto = request.headers.get("x-forwarded-proto", "https").split(",")[0].strip()
            return f"{proto}://{host}", host
        public = ""
        if svc == "calibre":
            public = settings.calibre_public or ""
        elif svc == "moviepilot":
            public = settings.mp_public or ""
        else:
            public = settings.emby_public or ""
        return public, urlparse(public).netloc

    @app.post("/api/handoff/{svc}")
    async def api_handoff(svc: str, request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        if not vault.has(user["id"], svc):
            return JSONResponse(
                {"error": "not_bound", "hint": "先在「应用绑定」里绑定这个应用的账号"},
                status_code=400,
            )
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        then = str(body.get("then", "")) if isinstance(body, dict) else ""
        try:
            base, host = _handoff_url_base(svc, request)
            ticket = sso.issue(svc, user["id"], then, host=host)
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "url": f"{base}/deck-go?ticket={ticket}"})

    @app.get("/api/bind")
    async def api_bind_get(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return JSONResponse({"ok": True, "bind": vault.status(user["id"])})

    @app.post("/api/bind/{svc}")
    async def api_bind_post(svc: str, request: Request) -> JSONResponse:
        """本人绑定自己的应用账号（管理员也一样：应用密码不经过别人）。

        三次机会实际只有一次：验证失败不落库，成功则覆盖旧凭据。
        这里也承认「同名字同密码」——两边应用用同一套号直接填两遍。
        """
        user = _current_user(request)
        if user is None:
            return _denied_bind()
        if svc not in vault.SERVICES:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "bad_request"}, status_code=400)
        username = str((body or {}).get("username", "")).strip()
        password = str((body or {}).get("password", ""))
        if not username or not password:
            return JSONResponse(
                {"error": "bad_request", "hint": "账号和密码都要填"}, status_code=400
            )
        try:
            if svc == "emby":
                from .adapters.emby import authenticate as emby_auth

                info = await emby_auth(settings, username, password)
            elif svc == "calibre":
                from .adapters.calibre import authenticate as calibre_auth

                info = await calibre_auth(settings, username, password)
            elif svc == "moviepilot":
                from .adapters.moviepilot import authenticate as mp_auth

                info = await mp_auth(settings, username, password)
            else:
                from .adapters.abs import authenticate as abs_auth

                info = await abs_auth(settings, username, password)
        except Exception as exc:  # noqa: BLE001
            from .adapters.base import AuthError, WriteError

            if isinstance(exc, AuthError):
                return JSONResponse(
                    {"error": "auth_failed", "hint": str(exc)}, status_code=401
                )
            hint = str(exc) if isinstance(exc, WriteError) else f"应用暂时联系不上：{exc}"
            return JSONResponse({"error": "upstream_failed", "hint": hint}, status_code=502)
        vault.set_credential(
            user["id"], svc, username, password,
            token=info["token"],
            token_user_id=info.get("user_id", ""),
            server_id=info.get("server_id", ""),
        )
        if svc == "emby" and not info.get("server_id"):
            try:
                from .adapters.emby import get_server_id as emby_server_id

                sid = await emby_server_id(settings)
                if sid:
                    vault.update_token(user["id"], "emby", info["token"], info["user_id"], sid)
            except Exception:  # noqa: BLE001
                pass
        from .audit import record

        record("vault.bind", {"svc": svc, "username": username}, {"ok": True}, user=user["name"])
        return JSONResponse({"ok": True, "bind": vault.status(user["id"])})

    @app.delete("/api/bind/{svc}")
    async def api_bind_delete(svc: str, request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        if svc not in vault.SERVICES:
            return JSONResponse({"error": "not_found"}, status_code=404)
        removed = vault.clear(user["id"], svc)
        from .audit import record

        record("vault.unbind", {"svc": svc}, {"ok": removed}, user=user["name"])
        return JSONResponse({"ok": True, "removed": removed, "bind": vault.status(user["id"])})

    # ── 外网收藏（decisions/0015）────────────────────────────────────────

    def _bm_view(uid: str) -> list[dict]:
        """收藏列表 + 每条的摘要（缓存里现成的；没有就空着，页面自己去要）。"""
        out = []
        for item in bm.list_for(uid):
            row = dict(item)
            hit = sums.cached(item.get("url") or "")
            row["summary"] = (hit or {}).get("summary") or ""
            row["summary_source"] = (hit or {}).get("source") or ""
            out.append(row)
        return out

    @app.get("/api/bookmarks")
    async def api_bookmarks_get(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return JSONResponse({"ok": True, "bookmarks": _bm_view(user["id"])})

    @app.post("/api/bookmarks")
    async def api_bookmarks_post(request: Request) -> JSONResponse:
        """加一条自己的收藏。名字与网址必填，网址只收 http(s)。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "bad_request"}, status_code=400)
        try:
            item = bm.add(
                user["id"],
                str((body or {}).get("name", "")),
                str((body or {}).get("url", "")),
                str((body or {}).get("desc", "")),
            )
        except bm.BookmarkError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        from .audit import record

        record("bookmark.add", {"name": item["name"], "url": item["url"]}, {"ok": True}, user=user["name"])
        return JSONResponse({"ok": True, "bookmark": item})

    @app.patch("/api/bookmarks/{bid}")
    async def api_bookmarks_patch(bid: str, request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "bad_request"}, status_code=400)
        body = body or {}
        try:
            item = bm.update(
                user["id"], bid,
                name=body.get("name") if "name" in body else None,
                url=body.get("url") if "url" in body else None,
                desc=body.get("desc") if "desc" in body else None,
            )
        except bm.BookmarkError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        from .audit import record

        record("bookmark.edit", {"id": bid, "name": item["name"], "url": item["url"]}, {"ok": True}, user=user["name"])
        return JSONResponse({"ok": True, "bookmark": item})

    @app.delete("/api/bookmarks/{bid}")
    async def api_bookmarks_delete(bid: str, request: Request) -> JSONResponse:
        """删掉自己的一条收藏（内置默认删不掉）。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        removed = bm.delete(user["id"], bid)
        if not removed:
            return JSONResponse({"error": "not_found", "hint": "没有这条收藏"}, status_code=404)
        from .audit import record

        record("bookmark.delete", {"id": bid}, {"ok": True}, user=user["name"])
        return JSONResponse({"ok": True})

    @app.post("/api/summary")
    async def api_summary(request: Request) -> JSONResponse:
        """给一条收藏配摘要（页面在卡片上按需调用）。

        抓的是那个网站自己的标题与描述，再让模型改写成一句中文；
        模型没配就退回原文。缓存在 `.data/summaries.json`，30 天内不重复抓。
        """
        user = _current_user(request)
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "bad_request"}, status_code=400)
        url = str((body or {}).get("url", "")).strip()
        name = str((body or {}).get("name", "")).strip()
        if not url:
            return JSONResponse({"error": "bad_request", "hint": "缺网址"}, status_code=400)
        try:
            bm.check_url(url)
        except bm.BookmarkError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        # 内网/保留段地址直接拒（别去连）
        try:
            await sums.check_public(url)
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        try:
            row = await sums.summarize(name, url, force=bool((body or {}).get("force")))
        except Exception as exc:  # noqa: BLE001 - 抓不到就如实说
            return JSONResponse(
                {"error": "summary_failed", "hint": f"{type(exc).__name__}: {exc}"}, status_code=502
            )
        return JSONResponse({"ok": True, "summary": row})

    # ── 首页数据：按登录的人出他的进度 ──────────────────────────────────

    @app.get("/api/deck")
    async def deck(
        request: Request, force: int = Query(0, ge=0, le=1)
    ) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        payload = await get_snapshot(force=bool(force), binding=binding_of(user))
        payload["user"] = user
        return JSONResponse(payload)

    @app.post("/api/ask")
    async def api_ask(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None and not _check_token(request):
            # 没登录但口令对（curl / MCP 客户端用）：按管理员缺省视角
            user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        text = str(body.get("text", ""))
        try:
            result = await ask(text, binding=binding_of(user), user_name=user.get("name", ""))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "reply": f"出错了：{type(exc).__name__}: {exc}"}, status_code=200
            )
        return JSONResponse(result)

    @app.post("/api/ask/confirm")
    async def api_ask_confirm(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None and not _check_token(request):
            user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        try:
            result = await confirm(str(body.get("token", "")), user_name=user.get("name", ""))
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "reply": f"出错了：{type(exc).__name__}: {exc}"}, status_code=200
            )
        return JSONResponse(result)

    if mcp_app is not None and token:
        log.info("MCP streamable HTTP enabled at /mcp")
    else:
        log.info("MCP HTTP disabled (set MCP_TOKEN to enable)")
    # 始终安装：未启用时 `/mcp` 明确 404，而不是落到静态目录的 405。
    app.add_middleware(McpHttpMiddleware, mcp_app=mcp_app, token=token)

    web_dir = ROOT / "web"
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    return app


app = create_app()


def run() -> None:
    uvicorn.run(app, host="0.0.0.0", port=settings.port, log_level="info")


if __name__ == "__main__":
    run()
