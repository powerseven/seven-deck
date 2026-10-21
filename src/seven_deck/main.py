from __future__ import annotations

import logging
import secrets
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .ask import ask, confirm
from .config import ROOT, settings
from .mcp_http import McpHttpMiddleware
from .mcp_tools import build_mcp_server
from .probe import probe_health
from .registry import health_targets
from .snapshot import get_snapshot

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
        version="0.2.0",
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

    @app.get("/api/deck")
    async def deck(force: int = Query(0, ge=0, le=1)) -> JSONResponse:
        return JSONResponse(await get_snapshot(force=bool(force)))

    def _check_token(request) -> JSONResponse | None:
        """页面上的提问入口要口令。

        页面本身是公开的，如果提问不设门槛，就等于给陌生人开了一个
        能改你媒体状态的接口——所以这里用同一把 `MCP_TOKEN`。
        """
        if not token:
            return JSONResponse({"error": "ask_disabled"}, status_code=404)
        header = request.headers.get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(value.strip(), token):
            return JSONResponse(
                {"error": "unauthorized", "hint": "页面需要口令（就是 MCP_TOKEN）"},
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="seven-deck"'},
            )
        return None

    @app.post("/api/ask")
    async def api_ask(request: Request) -> JSONResponse:
        denied = _check_token(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        text = str(body.get("text", ""))
        try:
            result = await ask(text)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "reply": f"出错了：{type(exc).__name__}: {exc}"}, status_code=200
            )
        return JSONResponse(result)

    @app.post("/api/ask/confirm")
    async def api_ask_confirm(request: Request) -> JSONResponse:
        denied = _check_token(request)
        if denied is not None:
            return denied
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        try:
            result = await confirm(str(body.get("token", "")))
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
