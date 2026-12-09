"""应用装配：只保留 `create_app()` 与 lifespan（decisions/0087）。

业务路由在 `api/`，业务规则在 `services/`，数据层仍是 #9 的 SQLite/`repository/`。
本文件不写业务路由装饰器，也不保存闭包 helper。
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import __version__ as deck_version
from . import proxy as abs_proxy
from .adapters.base import make_client
from .api import admin, auth, bookshelf, deck, health, media, music, pages, sso
from .api.contracts import attach_contracts
from .api.middleware import MusicGateMiddleware
from .core import db as state_db
from .core import errors
from .core.logging import configure as configure_logging
from .core.config import ROOT, settings
from .core.errors import ErrorCode, error_json, register_exception_handlers
from .core.security import (
    BodyLimitMiddleware,
    CsrfMiddleware,
    NoCacheHtmlMiddleware,
    RequestIdMiddleware,
    SecurityHeadersMiddleware,
    _CSP,  # noqa: F401 - 兼容导出
    _CSP_INDEX,  # noqa: F401 - 兼容导出
    _HSTS,  # noqa: F401 - 兼容导出
    request_id_of,
)
from .mcp_http import FamilyMcpHttpMiddleware, McpHttpMiddleware
from .services import accounts, net, vault, watcher
from .services import http as http_svc
from .services.maintenance import daily_backup_loop, download_cleanup_loop
from .services.sso import calibre_sso_middleware

log = logging.getLogger(__name__)


async def _cancel_task(task: asyncio.Task | None, label: str) -> None:
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        return
    except Exception as exc:  # noqa: BLE001 - 收摊失败只记日志，不掩盖原异常
        log.warning("%s cancel failed: %s", label, type(exc).__name__)


async def _storage_busy(request, _exc):  # noqa: ANN001
    return error_json(503, ErrorCode.STORAGE_BUSY, request_id=request_id_of(request.scope))


async def _storage_down(request, _exc):  # noqa: ANN001
    return error_json(503, ErrorCode.STORAGE_UNAVAILABLE, request_id=request_id_of(request.scope))


def create_app(mcp_token: str | None = None) -> FastAPI:
    """应用工厂。`mcp_token` 允许测试覆盖；生产走 `settings.mcp_token`。"""
    configure_logging()
    token = settings.mcp_token if mcp_token is None else mcp_token
    if settings.insecure:
        log.warning("DECK_INSECURE=1：证书校验已关闭（仅限自签内网，公网必须为 0）")

    mcp_app, mcp_manager = None, None
    if token:
        from .api.mcp import build_mcp_app

        mcp_app, mcp_manager = build_mcp_app(token)

    family_app, family_manager = None, None
    if settings.family_mcp_enabled:
        from .api.mcp import build_family_mcp_app

        family_app, family_manager = build_family_mcp_app()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        report = state_db.initialize()
        log.info(
            "state db ready: %s (v%s, applied=%s)",
            state_db.db_path().resolve(),
            report.get("version"),
            report.get("applied"),
        )
        backup_task = asyncio.create_task(daily_backup_loop())
        for seed, label in ((vault.seed_calibre, "Calibre-Web"), (vault.seed_moviepilot, "MoviePilot")):
            try:
                seeded = await seed()
                if seeded:
                    log.info("vault: %s 已播种 %s", label, ",".join(seeded))
            except Exception as exc:  # noqa: BLE001 - 播种失败不能挡住整站
                log.warning("vault %s seed failed: %s", label, exc)
        watch_task = asyncio.create_task(watcher.loop(settings)) if watcher.enabled() else None
        dl_task = (
            asyncio.create_task(download_cleanup_loop())
            if settings.dl_ttl_days > 0
            else None
        )
        try:
            async with AsyncExitStack() as stack:
                for manager in (mcp_manager, family_manager):
                    if manager is not None:
                        await stack.enter_async_context(manager.run())
                yield
        finally:
            await _cancel_task(backup_task, "backup")
            await _cancel_task(watch_task, "watcher")
            await _cancel_task(dl_task, "download cleanup")
            await abs_proxy.close_client()

    app = FastAPI(
        title="七小站",
        version=deck_version,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    http_svc.configure(lambda st, **kwargs: make_client(st, **kwargs))
    app.state.settings = settings
    app.state.mcp_token = token
    app.state.http_client_factory = make_client
    app.state.calibre_sessions = None
    register_exception_handlers(app)
    app.add_exception_handler(state_db.StorageBusy, _storage_busy)
    app.add_exception_handler(state_db.StorageUnavailable, _storage_down)

    for router in (
        health.router,
        auth.router,
        admin.router,
        deck.router,
        media.router,
        bookshelf.router,
        music.router,
        sso.router,
        pages.router,
    ):
        app.include_router(router)

    attach_contracts(app)
    abs_proxy.mount(app)

    # 从内到外添加；RequestIdMiddleware 最后加 = 最外层。
    # 相对基线（0085）保持同一相对顺序：MusicGate 在 CSRF/BodyLimit 外，
    # calibre_sso 最内；ErrorEnvelope 包住全部业务中间件，RequestId 最外。
    app.middleware("http")(calibre_sso_middleware)
    app.add_middleware(McpHttpMiddleware, mcp_app=mcp_app, token=token)
    app.add_middleware(FamilyMcpHttpMiddleware, mcp_app=family_app,
                       enabled=bool(settings.family_mcp_enabled))
    app.add_middleware(NoCacheHtmlMiddleware)
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(
        CsrfMiddleware,
        writable_cookie=accounts.writable_cookie,
        origin_ok=net.origin_ok,
    )
    app.add_middleware(MusicGateMiddleware)
    app.add_middleware(errors.ErrorEnvelopeMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, https_of=net.is_https)
    app.add_middleware(RequestIdMiddleware)

    web_dir = ROOT / "web"
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")
    return app


app = create_app()


def run() -> None:
    uvicorn.run(app, host="0.0.0.0", port=settings.port, log_level="info")


if __name__ == "__main__":
    run()
