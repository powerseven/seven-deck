from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from . import users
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
        if mcp_manager is None:
            yield
            return
        async with mcp_manager.run():
            yield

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
