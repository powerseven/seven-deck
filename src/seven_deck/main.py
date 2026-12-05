from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from pathlib import Path
import re
import secrets
import time
from contextlib import asynccontextmanager
from urllib.parse import urlparse
from html import escape as html_escape

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp

from . import proxy as abs_proxy
from . import users, vault, handoff as sso
from . import audit
from . import bookmarks as bm
from . import annotations as anns
from . import db as state_db
from . import downloads
from . import netutil
from . import summaries as sums
from . import watcher
from .adapters import hermes_agents, octop_chat
from .adapters.abs import AbsAdapter
from .adapters.base import make_client
from .adapters.emby import EmbyAdapter
from .adapters import emby as emby_media
from .ask import ask, confirm
from .config import ROOT, settings
from .login_limit import limiter as login_limiter, login_key
from .mcp_http import McpHttpMiddleware
from .mcp_tools import build_mcp_server
from . import player
from . import music_playlists
from . import favorites
from . import plays
from . import inprogress
from . import pages
from . import publish_tokens
from .probe import probe_health
from .registry import health_targets
from .repository import users as user_repo
from .snapshot import get_snapshot
from .users import COOKIE_NAME, SESSION_TTL, binding_of
from .websec import BodyLimitMiddleware, CsrfMiddleware

log = logging.getLogger(__name__)

#: 全站内容安全策略（decisions/0055）。
#:
#: `'unsafe-inline'` 是**让步，不是疏忽**：前端是一整页手写内联 JS + 内联 style
#: 属性（硬规则 1：无构建链），要上 nonce 就得给每个响应改写 HTML。代价说清楚——
#: 这条 CSP **挡不住** 0051 那类属性注入（内联事件处理器照样跑），挡得住的是
#: 「从外部域拉脚本/样式」和「把 deck 套进 iframe」。注入的防线是转义（0051），
#: 别指望这里。
#:
#: 各条都是按页面**实际**用到的东西定的，不是抄模板：
#: - `img-src … https:`：封面走 `*_PUBLIC_URL`（Emby/ABS/Calibre 各自的公网域）；
#: - `media-src 'self' blob:`：音频一律 `/api/player/...`（0039/0050，同源代理）；
#: - `connect-src 'self' ws: wss:`：页面里所有 fetch 都是相对路径（实测 0 处绝对 URL），
#:   `ws:`/`wss:` 是给经 `/audiobookshelf/socket.io/` 转发的 ABS 会话留的；
#: - `frame-ancestors 'none'`：deck 没有需要被别人嵌的场景。
_CSP = (
    "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'none'; "
    "form-action 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https:; media-src 'self' blob:; font-src 'self' data:; "
    "connect-src 'self' ws: wss:"
)

#: HSTS。**30 天，不是一年**，理由写在 0055 里：公网证书是 Let's Encrypt、
#: 2026-11-24 到期，续期由 Lucky 的 ACME 跑，而我没法在这次改动里证明它一定会续上。
#: 证书真死了又有 HSTS，浏览器会拒绝加载且不给「继续访问」按钮。
#: 确认续期在跑之后可以提到 31536000。不加 `preload`——那个是撤不回来的。
_HSTS = "max-age=2592000; includeSubDomains"

#: 首页专用：拆成 ES modules 后没有内联脚本，`script-src` 可以收紧到 `'self'`。
#: `style-src` 仍留 `'unsafe-inline'`——页面还有大量内联 style 属性（本轮不迁）。
_CSP_INDEX = _CSP.replace("script-src 'self' 'unsafe-inline'", "script-src 'self'")

#: 入站 request id 白名单。不合法就重新生成，避免把任意头回显到响应里。
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

#: 这些路径**不戴 deck 的安全头**：`/audiobookshelf/...` 是 ABS 自己的页面，
#: deck 只做同域转发（0012）。替第三方应用定 CSP，只会把它弄坏——
#: 它的资源形状不由我们说了算。
_NO_SEC_HEADERS = ("/audiobookshelf",)


def _public_hosts() -> set[str]:
    """配置里写明的公网域名（小写、去端口）。每次现算，测试改 settings 立刻生效。"""
    return netutil.public_hosts()


def _header_safe(name: str) -> str:
    """用户名要放进 HTTP 头：只留 ASCII 字母数字和 _- .，其他一律丢掉（防头注入）。"""
    return "".join(
        ch for ch in (name or "") if ch.isascii() and (ch.isalnum() or ch in "_-.")
    )


def _is_https(scope_or_headers) -> bool:
    """这次请求走没走 TLS（口径集中在 netutil，见 decisions/0056/0084）。

    判错的代价不对称：LAN 上还有 `http://<nas-ip>:9100` 的用法，给明文请求发
    `secure` cookie 等于当场把人登不出去，所以宁可漏判成明文。
    """
    if isinstance(scope_or_headers, dict):
        return netutil.is_https(scope_or_headers)
    pairs = scope_or_headers or []
    return netutil.is_https({"headers": pairs})


def _is_public_request(request: Request) -> bool:
    """这次请求是不是从公网域名进来的（decisions/0071）。

    `deck.tinyseven.cc` 在 Lucky 上是**直连 9100**（不过那层前置 nginx），
    所以这里看到的 `Host` 就是原始的。内网直连（`http://192.168.31.231:9100`）
    或经 8397-8411 那层 nginx（`Host` = IP:端口）都会落到 False。

    用途：公网入口只下发在 Lucky 上真放开的那几张卡片。Lucky 关掉的域名
    在浏览器里点了就是 404，与其让人在外面逐个撞墙，不如直接不显示。
    """
    host = request.headers.get("host", "").split(":")[0].strip().lower()
    return bool(host) and host in _public_hosts()


async def _daily_backup_loop() -> None:
    """每天 UTC 一份 `.backup`；同名不重复，保留 14 份。"""
    from . import backup as backup_mod

    while True:
        try:
            backup_mod.daily_backup()
        except Exception as exc:  # noqa: BLE001 - 备份失败不能挡住整站
            log.warning("daily backup failed: %s", exc)
        await asyncio.sleep(3600)
def _sso_cookie_domain(request: Request) -> str | None:
    """父域（tinyseven.cc）。用 IP/LAN 访问时不要带 domain，否则清不掉也种不下。"""
    host = netutil.host_only(request.headers.get("host", ""))
    if host.endswith(".tinyseven.cc"):
        return "tinyseven.cc"
    return None


def _is_deck_host(request: Request) -> bool:
    """这次请求是不是 deck 自己的入口（只有它才配拿可写 deck_session）。

    评审 H-2：以前对任意未知 host 都兜底 True，于是配置里的 emby/abs/calibre/mp
    公网 host 也能登录并拿到 host-only `deck_session`。现在先把配置的公网 host
    当作「应用域」排除，只对 deck 自己的 host、`*.tinyseven.cc` 之外的 LAN/IP/
    localhost 兜底；未知公网域名一律不是 deck。
    """
    host = netutil.host_only(request.headers.get("host", ""))
    if not host:
        # 测试客户端/极老的 HTTP/1.0 可能没有 Host；保持原行为。
        return True
    public = (settings.deck_public or "").strip()
    deck_host = ""
    if public:
        deck_host = netutil.host_only(public.split("://", 1)[-1].split("/", 1)[0])
    if deck_host and host == deck_host:
        return True
    if host in netutil.public_hosts():
        # 配置里写明的其他应用公网 host（emby/abs/calibre/mp）不是 deck。
        return False
    if not deck_host and host == "deck.tinyseven.cc":
        return True
    if host.endswith(".tinyseven.cc"):
        return False
    return netutil.is_lan_host(host)


def _issue_session_cookies(resp, request: Request, session: str, sso: str = "") -> None:
    """按 host 下发两枚 Cookie（decisions/0085）。

    - `deck_session`：host-only，唯一可写；只在 deck 入口下发；
    - `deck_sso`：父域、短命、只读；只给 whoami / dl-auth；
    - 先清历史父域 `deck_session`，避免旧 30 天凭据继续被浏览器带着；
    - `DECK_COOKIE_SPLIT=0` 时回滚为旧的父域 `deck_session`，不发 sso。
    """
    domain = _sso_cookie_domain(request)
    secure = _is_https(request.scope)
    if domain:
        resp.delete_cookie(
            COOKIE_NAME, path="/", domain=domain,
            httponly=True, secure=secure, samesite="lax",
        )
    if settings.cookie_split:
        if _is_deck_host(request):
            resp.set_cookie(
                COOKIE_NAME, session, max_age=SESSION_TTL,
                httponly=True, secure=secure, samesite="lax", path="/",
            )
        if sso and domain:
            resp.set_cookie(
                users.SSO_COOKIE, sso, max_age=settings.sso_ttl, domain=domain,
                httponly=True, secure=secure, samesite="lax", path="/",
            )
    else:
        resp.set_cookie(
            COOKIE_NAME, session, max_age=SESSION_TTL, domain=domain,
            httponly=True, secure=secure, samesite="lax", path="/",
        )


def create_app(mcp_token: str | None = None) -> FastAPI:
    """应用工厂。`mcp_token` 允许测试覆盖；生产走 `settings.mcp_token`。"""
    token = settings.mcp_token if mcp_token is None else mcp_token
    if settings.insecure:
        # 显式开启才告警；默认是校验证书。不得包含任何密钥/地址。
        log.warning("DECK_INSECURE=1：证书校验已关闭（仅限自签内网，公网必须为 0）")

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
        # 状态库必须最先就绪：迁移/导入失败就拒绝启动（decisions/0084）。
        report = state_db.initialize()
        log.info("state db ready: %s (v%s, applied=%s)",
                 state_db.db_path().resolve(), report.get("version"), report.get("applied"))
        # 每日 .backup（只 Web 进程启动；MCP stdio 不做）
        backup_task = asyncio.create_task(_daily_backup_loop())
        # 这两个没有长期令牌，只能现登一次播种（decisions/0014、0016）
        for seed, label in ((vault.seed_calibre, "Calibre-Web"), (vault.seed_moviepilot, "MoviePilot")):
            try:
                seeded = await seed()
                if seeded:
                    log.info("vault: %s 已播种 %s", label, ",".join(seeded))
            except Exception as exc:  # noqa: BLE001 - 播种失败不能挡住整站
                log.warning("vault %s seed failed: %s", label, exc)
        # 主动巡检（decisions/0026）：一个进程里跑，不引 cron；挂了只影响铃铛
        watch_task = asyncio.create_task(watcher.loop(settings)) if watcher.enabled() else None
        # 下载目录过期清理（decisions/0085）：启动跑一次，之后每 24 小时一次。
        async def _dl_loop() -> None:
            while True:
                try:
                    await asyncio.to_thread(downloads.cleanup)
                except Exception as exc:  # noqa: BLE001 - 清理失败不能拖垮整站
                    log.warning("dl.cleanup failed: %s", type(exc).__name__)
                await asyncio.sleep(24 * 3600)

        dl_task = asyncio.create_task(_dl_loop()) if settings.dl_ttl_days > 0 else None
        try:
            if mcp_manager is None:
                yield
            else:
                async with mcp_manager.run():
                    yield
        finally:
            backup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await backup_task
            for task in (watch_task, dl_task):
                if task is None:
                    continue
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 收摊时不报错
                    pass
            # ABS 代管的常驻连接池随进程收摊（decisions/0012）
            await abs_proxy.close_client()

    from . import __version__ as deck_version

    app = FastAPI(
        title="七小站",
        # 版本只有一个事实源：src/seven_deck/__init__.py（0083）。
        # 以前这里、pyproject、__init__ 三处各写一个数，/api/health 说的是哪个没人知道。
        version=deck_version,
        docs_url=None,
        redoc_url=None,
        # 公开 schema 会暴露全部路径与 docstring 内部说明（decisions/0085，P0）。
        openapi_url=None,
        lifespan=lifespan,
    )

    @app.exception_handler(state_db.StorageBusy)
    async def _storage_busy(_request, _exc):  # noqa: ANN001
        return JSONResponse({"ok": False, "error": "storage_busy"}, status_code=503)

    @app.exception_handler(state_db.StorageUnavailable)
    async def _storage_down(_request, _exc):  # noqa: ANN001
        return JSONResponse({"ok": False, "error": "storage_unavailable"}, status_code=503)

    @app.get("/api/health")
    async def health():
        payload: dict = {"ok": True, "version": app.version, "mcp": bool(token)}
        try:
            info = state_db.verify()
        except state_db.DatabaseError as exc:
            # 首次请求（或测试里未跑 lifespan）库还没建：补一次 initialize；
            # 其他 DB 错误一律反映为不健康，不能继续报 ok=True（评审 P2-7）。
            if isinstance(exc, state_db.StorageUnavailable) and not state_db.db_path().exists():
                try:
                    state_db.initialize()
                    info = state_db.verify()
                except Exception as init_exc:  # noqa: BLE001
                    payload.update(
                        {"ok": False, "db": {"ok": False, "error": type(init_exc).__name__}}
                    )
                    return JSONResponse(payload, status_code=503)
            else:
                payload.update({"ok": False, "db": {"ok": False, "error": type(exc).__name__}})
                return JSONResponse(payload, status_code=503)
        except Exception as exc:  # noqa: BLE001 - 健康检查永不 500
            payload.update({"ok": False, "db": {"ok": False, "error": type(exc).__name__}})
            return JSONResponse(payload, status_code=503)
        payload["db"] = {
            "ok": bool(info.get("ok")),
            "version": info.get("version"),
            "journal_mode": info.get("journal_mode"),
            "integrity": info.get("integrity"),
        }
        if not info.get("ok"):
            payload["ok"] = False
            return JSONResponse(payload, status_code=503)
        return payload

    # ── 单点登录：认 Calibre-Web 的会话（2026-11-01）────────────────────
    # CW 的 cookie 现在发到父域 .tinyseven.cc，deck 子域也能收到。
    # deck 自己不解密它（那是 Flask 的签），交给已经会验的 reader 做一次服务端校验，
    # 拿到用户名后在 deck 这边建/复用同名账号并签发 deck 会话——用户全程不输密码。
    async def _cw_silent_login(uid: str) -> str:
        """用 vault 里绑定的 Calibre-Web 账密，在服务端登一次，返回 CW 的 session 值。

        为什么放在服务端：跨子域让浏览器"顺便"把 CW cookie 带过去，试过三轮都不稳
        （host-only 残留、同名多值、CSP/预取…）。改成由 deck 亲手持票，浏览器只负责
        接收一个父域 cookie，少一跳就少一个失败点。
        密码只在服务端内存里流转：不写日志、不下发前端。
        """
        import httpx
        from . import sso as _sso

        spec = _sso.get("calibre")
        if spec is None:
            return ""
        cred = vault.get_credential(uid, "calibre")
        if not cred or not cred.get("username") or not cred.get("password"):
            print("[deck] 静默登录跳过：vault 里没有可用的 calibre 账密（uid=%s, has=%s）"
                  % (uid, bool(cred)), flush=True)
            return ""
        base = (os.environ.get("CW_URL") or spec.internal_url).rstrip("/")
        try:
            async with make_client(settings, timeout=httpx.Timeout(4.0, connect=2.0),
                                   follow_redirects=False) as client:
                r1 = await client.get(base + "/login")
                import re as _re
                m = _re.search(r'name="csrf_token"[^>]*value="([^"]+)"', r1.text)
                if not m:
                    print("[deck] 静默登录失败：CW 登录页没有 csrf_token", flush=True)
                    return ""
                cookies = "; ".join(
                    c.split(";")[0] for c in (r1.headers.get_list("set-cookie") or []))
                r2 = await client.post(base + "/login",
                                       data={"username": cred["username"],
                                             "password": cred["password"],
                                             "csrf_token": m.group(1), "submit": "", "next": ""},
                                       headers={"cookie": cookies} if cookies else {},
                                       )
                if 'name="password"' in r2.text:
                    print("[deck] 静默登录失败：CW 拒绝了凭据（用户名/密码不对）", flush=True)
                    return ""
                cw = ""
                for c in (r2.headers.get_list("set-cookie") or []):
                    name, _, rest = c.partition("=")
                    if name.strip() == "session":
                        cw = rest.split(";")[0]
                if not cw:
                    print("[deck] 静默登录失败：CW 登录成功但没回 session cookie", flush=True)
                return cw
        except Exception as exc:  # noqa: BLE001
            print("[deck] 静默登录异常：%s" % type(exc).__name__, flush=True)
            return ""

    @app.middleware("http")
    async def _sso_from_calibre(request: Request, call_next):
        try:
            path = request.url.path
            # 刚点过退出：60 秒内不做任何 SSO 自动登录，让登录页真的出现
            if request.cookies.get("deck_logged_out"):
                return await call_next(request)
            # 评审 C-1：只看 Cookie 名会把伪造/旧 epoch 的 token 当成已登录，
            # 再用未验签 uid 去换 Calibre-Web 会话。这里必须用验签后的可写会话；
            # sso / v1 / 伪造 / 旧 epoch / 已删用户一律不算。
            _deck_user = users.from_request(dict(request.cookies))
            has_deck = _deck_user is not None
            # ⚠️ 同名 session 可能来两个（父域化之前遗留的 host-only + 新的 Domain=.tinyseven.cc）。
            # Starlette 的 cookies 是 dict，只会留下一个——如果留的是失效的那个，SSO 就永远不成立。
            # 所以这里看原始头，并把**剥离 deck_* 后的 Cookie 头**转给 reader（reader 会逐个验签）。
            _raw_cookie = request.headers.get("cookie", "")
            # 评审 H-3：host-only 是浏览器边界，服务端把整串 Cookie 转给兄弟应用
            # 等于把可写凭据送出 deck 主机。转发前统一剥离 deck_*。
            _upstream_cookie = netutil.strip_deck_cookies(_raw_cookie)
            # ⚠️ 别用子串判断：deck_session= 里也含 "session="，会误判成"有 CW 会话"，
            # 于是服务端代登永远不触发（这个 bug 让我们白折腾了三轮）。
            import re as _re2
            has_cw = bool(_re2.search(r"(?:^|;\s*)session=", _upstream_cookie))
            # 只在「页面导航」时做 SSO：API 请求即使签了会话也来不及被本次 handler 读到，
            # 浏览器先加载页面拿到 cookie 后，后续 /api/* 自然就带上了。
            # ② deck 已登录，但浏览器没有 CW 会话 —— 或者**有一个但已经失效**
            #    （CW 换 secret / 会话过期 / cookie 被写坏）。失效那种最坑：
            #    只要叫 session 的 cookie 在，就直接跳过代登，于是永远登不进去。
            #    所以先让 reader 验一次，验不过就当没有。
            if has_deck and has_cw and not path.startswith("/api/"):
                import httpx
                _u = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
                _owner = ""
                try:
                    async with make_client(settings, timeout=httpx.Timeout(1.2, connect=0.6),
                                           follow_redirects=False) as client:
                        _r = await client.get(_u, headers={"cookie": _upstream_cookie, "accept": "application/json"})
                    _d = _r.json() if _r.status_code == 200 else {}
                    has_cw = bool(_d.get("authenticated"))
                    _owner = str((_d.get("user") or {}).get("name") or "")
                except Exception:  # noqa: BLE001 - 验不了就当有，别乱覆盖
                    has_cw = True

                # ⚠️ 安全级：**会话有效 ≠ 是这个人在用**。浏览器里可能残留上一个用户
                # 的 CW 会话（同一台设备换人登录时必然发生）。以前只验「有效」，
                # 于是 ghost 顶着 tinyseven 的身份进书库，还能看到「上传书籍/管理权限」
                # （2026-11-03 用户截图报的越权）。这里必须核对「这个会话属于谁」，
                # 对不上就当作没有 → 走下面的代登分支重种成本人的。
                if has_cw and _owner:
                    # 用验签后的身份比较，不再用未验签的 session_uid。
                    _deck_name = str((_deck_user or {}).get("name") or "")
                    if _deck_name and _owner.strip().lower() != _deck_name.strip().lower():
                        print("[deck] CW 会话属于 %s，与 deck 当前用户 %s 不一致：作废并重种"
                              % (_owner, _deck_name), flush=True)
                        has_cw = False

            if has_deck and not has_cw and not path.startswith("/api/"):
                try:
                    _uid = str((_deck_user or {}).get("id") or "")
                    if _uid:
                        _cw = await _cw_silent_login(_uid)
                        if _cw:
                            _resp = await call_next(request)
                            # 旧会话可能以两条同名 cookie 存在（历史 host-only + 现在的父域）。
                            # 只 set 不删的话，浏览器会带着两份，reader 逐个验签时
                            # 可能选中**别人那份**——串号就是这么回来的。
                            _resp.delete_cookie("session", path="/")
                            _resp.delete_cookie("session", path="/",
                                                domain=_sso_cookie_domain(request))
                            # 父域 cookie 只在真域名下种得下：http://<ip>:9100 上浏览器会
                            # 直接拒收 Domain=tinyseven.cc（IP 不是该域的后缀），
                            # 于是「用 IP 打开」永远登不进 CW、我的阅读永远空态。
                            # IP 入口改种 host-only——cookie 不区分端口，
                            # 192.168.31.231:9100 与 :8083（CW）共享同一份，SSO 照样成立。
                            _host = (request.headers.get("host") or "").split(":")[0].lower()
                            _domain = None if _host.replace(".", "").isdigit() else "tinyseven.cc"
                            _resp.set_cookie(
                                "session", _cw, max_age=30 * 24 * 3600, path="/",
                                domain=_domain, httponly=True, samesite="lax",
                                secure=_is_https(request.scope))
                            return _resp
                except Exception as _e:  # noqa: BLE001 - 代登失败就走原逻辑
                    print("[deck] 静默登录异常: %s: %s" % (type(_e).__name__, _e), flush=True)

            if ((not has_deck) and has_cw and not path.startswith("/api/")
                    and path not in ("/login", "/sso")):
                import httpx
                url = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
                who = None
                try:
                    async with make_client(settings, timeout=httpx.Timeout(1.2, connect=0.6),
                                           follow_redirects=False) as client:
                        r = await client.get(url, headers={
                            "cookie": _upstream_cookie,
                            "accept": "application/json"})
                    if r.status_code == 200:
                        data = r.json()
                        if data.get("authenticated"):
                            who = data.get("user") or {}
                except Exception:  # noqa: BLE001 - SSO 失败就当没登录，走原逻辑
                    who = None
                if who and who.get("name"):
                    name = str(who["name"])
                    role = "admin" if who.get("role") == "admin" else "member"
                    # 先按「应用绑定」反查（用户自己绑的，最准），再退回同名账号
                    user = None
                    try:
                        bound_uid = vault.find_user_by_svc_username("calibre", name)
                        if bound_uid:
                            user = users.find_user_by_id(bound_uid)
                    except Exception:  # noqa: BLE001 - 绑定表坏了就用同名兜底
                        user = None
                    if user is None:
                        user = users.find_user(name)
                    if user is None:
                        try:
                            user = users.add_user(name, secrets.token_urlsafe(24), role=role)
                        except Exception:  # noqa: BLE001
                            user = None
                    if user is not None:
                        sess = users.make_session(user["id"], users.session_epoch(user))
                        sso = users.make_sso_session(
                            user["id"], users.session_epoch(user), settings.sso_ttl
                        )
                        response = await call_next(request)
                        _issue_session_cookies(response, request, sess, sso)
                        return response
        except Exception:  # noqa: BLE001 - 中间件绝不能把请求搞挂
            pass
        return await call_next(request)

    @app.get("/api/reading")
    async def api_reading(request: Request) -> JSONResponse:
        """「我的阅读」门面数据：把 deck 访问者的 CW 会话转给 seven-reader 拿概览。

        为什么要经 deck 转一手：deck 和阅读器不同域，浏览器直连会有 CORS 与
        cookie 跨域问题；这里用服务端带着原样的 Cookie 去问，reader 侧既有的
        CW 免登录逻辑就能认人。**任何异常都降级成 ok=false，绝不拖慢首页。**
        """
        import httpx

        cookie = netutil.strip_deck_cookies(request.headers.get("cookie", ""))
        url = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
        try:
            async with make_client(settings, timeout=httpx.Timeout(1.5, connect=0.8),
                                   follow_redirects=False) as client:
                r = await client.get(url, headers={"cookie": cookie, "accept": "application/json"})
            if r.status_code != 200:
                return JSONResponse({"ok": False, "reason": f"reader {r.status_code}"},
                                    headers={"Cache-Control": "no-store"})
            data = r.json()
            return JSONResponse(data, headers={"Cache-Control": "no-store"})
        except Exception as exc:  # noqa: BLE001 - 阅读器挂了不能连累首页
            return JSONResponse({"ok": False, "reason": type(exc).__name__},
                                headers={"Cache-Control": "no-store"})

    # 2026-11-05：管理类服务只给 admin 看。
    # 用户要求：普通成员只看到内容入口（看书/听课/播客/视频/音乐），
    # 管理台（qb/MP/Lucky/Dockge/ABS 后台/CW 后台/Stirling/Syncthing/Vaultwarden…）
    # 一律 admin 可见——而且是**服务端过滤**，不能只在前端隐藏。
    ADMIN_ONLY = {
        "qbittorrent", "moviepilot", "mp", "lucky", "dockge", "abs", "calibre",
        "stirling", "syncthing", "vaultwarden", "mihomo", "iyuu", "threadfin",
        "filestation", "photos", "drive", "filebox", "plex", "readest", "nba",
        "dsh", "weknora", "hermes", "memos",
    }

    def _visible_services(svcs, user):
        """按用户的 visibility 裁服务清单（2026-11-05，decisions/0076）。

        visibility.services 为 None → 表示不过滤（admin 默认）。
        否则按白名单过滤；同时 member 仍受 ADMIN_ONLY 兜底（防止管理员误勾管理类给家人）。
        """
        user = user or {}
        vis = users.visibility_of(user) if hasattr(users, 'visibility_of') else {}
        allow = vis.get("services", "__missing__")

        if allow is None:
            # admin 全开
            return svcs
        if not isinstance(allow, list):
            # 没配置 → 角色默认（兜底老逻辑）
            if user.get("role") == "admin":
                return svcs
            return [s for s in svcs if getattr(s, 'id', '') not in ADMIN_ONLY]

        def _sid(x):
            # 兼容：/api/services 传进来是 Service 对象，/api/deck 传进来是 to_dict() 后的 dict
            return x.get("id", "") if isinstance(x, dict) else getattr(x, "id", "")

        allowed = set(allow)
        out = [s for s in svcs if _sid(s) in allowed]
        if user.get("role") != "admin":
            out = [s for s in out if _sid(s) not in ADMIN_ONLY]
        return out

    @app.get("/api/services")
    async def api_services(request: Request) -> JSONResponse:
        """抽屉用的**全量**服务清单（含只在局域网可达的那些）。

        为什么不复用 /api/deck：那里按 decisions/0071 会把公网入口的卡片裁成 external 那几张。
        首页现在不摆服务卡了，抽屉是"工具柜"，用户要看到全部 27 项——
        点不到是点击时的事，不该在清单里假装它不存在。
        """
        user = _current_user(request)
        if user is None:
            return _denied_user()
        from .registry import load_services

        svcs = _visible_services(load_services(), user)
        # 2026-11-05：外网收藏（ext-*）单独按 visibility.ext 过滤后并进来，
        # 这样首页服务区才有一个「外网」组，用户勾掉的那条就不出现。
        try:
            vis = users.visibility_of(user)
            allow_ext = vis.get("ext")
            all_svcs = load_services()
            ext_svcs = [x for x in all_svcs if (x.id or "").startswith("ext-")]
            if allow_ext is not None:
                ext_svcs = [x for x in ext_svcs if x.id in set(allow_ext)]
            have = {x.id for x in svcs}
            svcs = list(svcs) + [x for x in ext_svcs if x.id not in have]
        except Exception:  # noqa: BLE001
            pass
        return JSONResponse({"ok": True, "services": [s.to_dict() for s in svcs]},
                            headers={"Cache-Control": "no-store"})

    # ── 用户可见性管理（2026-11-05，decisions/0076）────────────────────
    # 只有 admin 能调；member 一律 403。

    def _require_admin(request: Request):
        u = _current_user(request)
        if u is None:
            return None, _denied_user()
        if (u.get("role") or "member") != "admin":
            return None, JSONResponse({"ok": False, "error": "需要管理员权限"}, status_code=403)
        return u, None

    # ── 个人设置 API（2026-11-05，decisions/0076）─────────────────────
    # 关键纪律：**user id 一律从会话取，绝不接受客户端传别人的 id**。
    # 想改别人 → 只能走 /api/admin/users/...（那里有 admin 校验）。

    @app.get("/api/me/settings")
    async def api_me_settings(request: Request) -> JSONResponse:
        u = _current_user(request)
        if u is None:
            return _denied_user()
        return JSONResponse({
            "ok": True,
            "user": {"id": u.get("id"), "name": u.get("name"), "role": u.get("role") or "member"},
            "visibility": users.visibility_of(u),
            "my_links": users.my_links_of(u),
            "modules": users.MODULES,
        }, headers={"Cache-Control": "no-store"})

    @app.put("/api/me/modules")
    async def api_me_modules(request: Request) -> JSONResponse:
        u = _current_user(request)
        if u is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        mods = body.get("modules") if isinstance(body, dict) else None
        if not isinstance(mods, list):
            return JSONResponse({"ok": False, "error": "modules 必须是数组"}, status_code=400)
        got = users.set_modules(u.get("id") or "", mods)
        if got is None:
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    @app.put("/api/me/ext")
    async def api_me_ext(request: Request) -> JSONResponse:
        """用户自助勾选「默认外链」10 条（2026-11-05）。只认 ext-* 前缀的 id。"""
        u = _current_user(request)
        if u is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        exts = body.get("ext") if isinstance(body, dict) else None
        if exts is not None and not isinstance(exts, list):
            return JSONResponse({"ok": False, "error": "ext 必须是数组或 null"}, status_code=400)
        if isinstance(exts, list):
            exts = [str(x) for x in exts if str(x).startswith("ext-")][:50]
        vis = users.visibility_of(u)
        vis["ext"] = exts
        got = users.set_visibility(u.get("id") or "", vis)
        if got is None:
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    @app.post("/api/me/links")
    async def api_me_link_add(request: Request) -> JSONResponse:
        u = _current_user(request)
        if u is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        name = (body.get("name") or "").strip() if isinstance(body, dict) else ""
        url = (body.get("url") or "").strip() if isinstance(body, dict) else ""
        if not name or not url:
            return JSONResponse({"ok": False, "error": "name 和 url 都要填"}, status_code=400)
        if not (url.startswith("http://") or url.startswith("https://")):
            return JSONResponse({"ok": False, "error": "url 必须以 http:// 或 https:// 开头"}, status_code=400)
        got = users.add_my_link(u.get("id") or "", name[:40], url[:500])
        if got is None:
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    @app.put("/api/me/links/{lid}")
    async def api_me_link_update(lid: str, request: Request) -> JSONResponse:
        u = _current_user(request)
        if u is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        name = body.get("name") if isinstance(body, dict) else None
        url = body.get("url") if isinstance(body, dict) else None
        if url is not None and not (url.startswith("http://") or url.startswith("https://")):
            return JSONResponse({"ok": False, "error": "url 必须以 http 开头"}, status_code=400)
        got = users.update_my_link(u.get("id") or "", lid, name, url)
        if got is None:
            return JSONResponse({"ok": False, "error": "没这条链接"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    @app.delete("/api/me/links/{lid}")
    async def api_me_link_delete(lid: str, request: Request) -> JSONResponse:
        u = _current_user(request)
        if u is None:
            return _denied_user()
        got = users.delete_my_link(u.get("id") or "", lid)
        if got is None:
            return JSONResponse({"ok": False, "error": "没这条链接"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    # ── 管理员管别人的外链（2026-11-05，补完「管理员可删除」那半）──────

    def _find_uid(uid: str):
        """uid 或用户名都能定位到人。"""
        return users.find_user_by_id(uid) or users.find_user(uid)

    @app.get("/api/admin/users/{uid}/links")
    async def api_admin_user_links(uid: str, request: Request) -> JSONResponse:
        me, deny = _require_admin(request)
        if deny:
            return deny
        u = _find_uid(uid)
        if u is None:
            return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
        return JSONResponse({"ok": True, "user": {"id": u.get("id"), "name": u.get("name")},
                             "my_links": users.my_links_of(u)}, headers={"Cache-Control": "no-store"})

    @app.post("/api/admin/users/{uid}/links")
    async def api_admin_user_link_add(uid: str, request: Request) -> JSONResponse:
        me, deny = _require_admin(request)
        if deny:
            return deny
        u = _find_uid(uid)
        if u is None:
            return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        name = (body.get("name") or "").strip() if isinstance(body, dict) else ""
        url = (body.get("url") or "").strip() if isinstance(body, dict) else ""
        if not name or not url:
            return JSONResponse({"ok": False, "error": "name 和 url 都要填"}, status_code=400)
        if not (url.startswith("http://") or url.startswith("https://")):
            return JSONResponse({"ok": False, "error": "url 必须以 http(s):// 开头"}, status_code=400)
        got = users.add_my_link(u.get("id") or "", name[:40], url[:500])
        if got is None:
            return JSONResponse({"ok": False, "error": "写入失败"}, status_code=500)
        return JSONResponse({"ok": True, "user": got})

    @app.put("/api/admin/users/{uid}/links/{lid}")
    async def api_admin_user_link_update(uid: str, lid: str, request: Request) -> JSONResponse:
        me, deny = _require_admin(request)
        if deny:
            return deny
        u = _find_uid(uid)
        if u is None:
            return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        name = body.get("name") if isinstance(body, dict) else None
        url = body.get("url") if isinstance(body, dict) else None
        if url is not None and not (url.startswith("http://") or url.startswith("https://")):
            return JSONResponse({"ok": False, "error": "url 必须以 http 开头"}, status_code=400)
        got = users.update_my_link(u.get("id") or "", lid, name, url)
        if got is None:
            return JSONResponse({"ok": False, "error": "没这条链接"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    @app.delete("/api/admin/users/{uid}/links/{lid}")
    async def api_admin_user_link_delete(uid: str, lid: str, request: Request) -> JSONResponse:
        me, deny = _require_admin(request)
        if deny:
            return deny
        u = _find_uid(uid)
        if u is None:
            return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
        got = users.delete_my_link(u.get("id") or "", lid)
        if got is None:
            return JSONResponse({"ok": False, "error": "没这条链接"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    # ── 应用绑定（2026-11-05：收进 /settings 与 /admin/users，旧的散装面板撤掉）──

    async def _bind_user_svc(uid: str, svc: str, username: str, password: str) -> None:
        """把某个用户的某应用账号绑进 vault：**先真登一次拿 token，再落库**。

        `/api/me/bindings/{svc}` 与 `/api/admin/users/{uid}/bindings/{svc}` 共用这一条，
        与 `/api/bind/{svc}` 的「真登一次」同路。以前这两条直接 `set_credential(...)`，
        少传必填的 `token`，于是「应用绑定」整条链路**必定 400**
        `set_credential() missing 1 required positional argument: 'token'`（0083）。
        认证失败抛 `AuthError`、上游不可用抛 `WriteError`，由调用方翻成状态码。
        """
        from . import sso

        spec = sso.get(svc)
        if spec is None or not spec.auth:
            # 调用方传了个不认识/不可绑定的应用 → 400，不是上游 502
            raise ValueError("这个应用暂时不能在这里绑定")
        info = await sso.resolve(spec.auth)(settings, username, password)
        vault.set_credential(
            uid, svc, username, password,
            token=info["token"],
            token_user_id=info.get("user_id", ""),
            server_id=info.get("server_id", ""),
            refresh=info.get("refresh", ""),
            extra=info.get("extra", ""),
        )
        if svc == "emby" and not info.get("server_id"):
            try:
                from .adapters.emby import get_server_id as emby_server_id

                sid = await emby_server_id(settings)
                if sid:
                    vault.update_token(uid, "emby", info["token"], info["user_id"], sid)
            except Exception:  # noqa: BLE001
                pass

    def _bind_error(exc: Exception) -> JSONResponse:
        from .adapters.base import AuthError, WriteError

        if isinstance(exc, ValueError):
            return JSONResponse({"ok": False, "error": "bad_request", "hint": str(exc)}, status_code=400)
        if isinstance(exc, AuthError):
            return JSONResponse({"ok": False, "error": "auth_failed", "hint": str(exc)}, status_code=401)
        hint = str(exc) if isinstance(exc, WriteError) else f"应用暂时联系不上：{exc}"
        return JSONResponse({"ok": False, "error": "upstream_failed", "hint": hint}, status_code=502)

    def _bindings_snapshot(uid: str) -> list[dict]:
        """列出该用户在 14 个服务上的绑定状态（不测活，只读 vault）。"""
        from .sso import APPS

        out = []
        for a in APPS:
            has = vault.has(uid, a.key)
            uname = vault.username_of(uid, a.key) if has else ""
            out.append({
                "key": a.key, "label": a.label,
                "bound": has, "username": uname,
                "internal_url": getattr(a, "internal_url", ""),
            })
        return out

    @app.get("/api/me/bindings")
    async def api_me_bindings(request: Request) -> JSONResponse:
        u = _current_user(request)
        if u is None:
            return _denied_user()
        return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/me/bindings/{svc}")
    async def api_me_bind(svc: str, request: Request) -> JSONResponse:
        u = _current_user(request)
        if u is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        username = (body.get("username") or "").strip() if isinstance(body, dict) else ""
        password = (body.get("password") or "") if isinstance(body, dict) else ""
        if not username or not password:
            return JSONResponse({"ok": False, "error": "账号和密码都要填"}, status_code=400)
        try:
            await _bind_user_svc(u.get("id") or "", svc, username, password)
        except Exception as exc:  # noqa: BLE001
            return _bind_error(exc)
        return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")})

    @app.delete("/api/me/bindings/{svc}")
    async def api_me_unbind(svc: str, request: Request) -> JSONResponse:
        u = _current_user(request)
        if u is None:
            return _denied_user()
        vault.clear(u.get("id") or "", svc)
        return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")})

    @app.get("/api/admin/users/{uid}/bindings")
    async def api_admin_bindings(uid: str, request: Request) -> JSONResponse:
        me, deny = _require_admin(request)
        if deny:
            return deny
        u = _find_uid(uid)
        if u is None:
            return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
        return JSONResponse({"ok": True, "user": {"id": u.get("id"), "name": u.get("name")},
                             "bindings": _bindings_snapshot(u.get("id") or "")},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/admin/users/{uid}/bindings/{svc}")
    async def api_admin_bind(uid: str, svc: str, request: Request) -> JSONResponse:
        me, deny = _require_admin(request)
        if deny:
            return deny
        u = _find_uid(uid)
        if u is None:
            return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        username = (body.get("username") or "").strip() if isinstance(body, dict) else ""
        password = (body.get("password") or "") if isinstance(body, dict) else ""
        if not username or not password:
            return JSONResponse({"ok": False, "error": "账号和密码都要填"}, status_code=400)
        try:
            await _bind_user_svc(u.get("id") or "", svc, username, password)
        except Exception as exc:  # noqa: BLE001
            return _bind_error(exc)
        return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")})

    @app.delete("/api/admin/users/{uid}/bindings/{svc}")
    async def api_admin_unbind(uid: str, svc: str, request: Request) -> JSONResponse:
        me, deny = _require_admin(request)
        if deny:
            return deny
        u = _find_uid(uid)
        if u is None:
            return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
        vault.clear(u.get("id") or "", svc)
        return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")})

    @app.get("/api/me/bindings/check")
    async def api_me_bindings_check(request: Request) -> JSONResponse:
        """用已存凭据**真实登录**一次，标出失效项（2026-11-05）。
        只测已绑的那几项，不做 14 项全量探测。"""
        u = _current_user(request)
        if u is None:
            return _denied_user()
        uid = u.get("id") or ""
        from . import bindcheck

        rows = _bindings_snapshot(uid)
        result = []
        for r in rows:
            if not r["bound"]:
                r["valid"] = None          # 未绑定，不判有效/失效
            else:
                r["valid"] = bindcheck.verify(uid, r["key"])
            result.append(r)
        return JSONResponse({"ok": True, "bindings": result}, headers={"Cache-Control": "no-store"})

    # ── 书库会话保证（2026-11-05，正解）──────────────────────────────
    # nginx 不再剥 session；改由 deck 保证「浏览器里那条 CW 会话属于当前用户」。
    # nginx 在 book 域用 auth_request 调这里，并用 auth_request_set 把
    # Set-Cookie 转发给浏览器（deck 与 book 同属 .tinyseven.cc，能覆盖）。

    @app.get("/api/ensure-book-session")
    async def ensure_book_session(request: Request) -> Response:
        u = _current_user(request)
        if u is None:
            return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
        from . import book_session

        raw_cookie = request.headers.get("x-orig-cookie") or request.headers.get("cookie", "")
        want = (u.get("name") or "").strip()
        have = book_session._cw_session_of(raw_cookie)
        cur = book_session._who_is(raw_cookie) if have else ""

        if cur and cur.lower() == want.lower():
            return Response(status_code=204)          # 已经是对的，放行

        cred = vault.get_credential(u.get("id") or "", "calibre") or {}
        uname = (cred.get("username") or "").strip()
        upass = cred.get("password") or ""
        if not uname or not upass:
            return JSONResponse({"ok": False, "error": "未绑定书库账号，请先在「我的账号 → 应用绑定」里绑定 Calibre-Web"}, status_code=403)

        new_sess = book_session._cw_login(uname, upass)
        if not new_sess:
            return JSONResponse({"ok": False, "error": "书库账号登录失败，请检查绑定密码"}, status_code=502)

        resp = Response(status_code=204)
        resp.set_cookie("session", new_sess, domain=".tinyseven.cc", path="/", httponly=True, samesite="lax")
        resp.headers["X-Deck-Session-Fixed"] = "1"
        return resp

    @app.get("/api/version")
    async def api_version() -> Response:
        """2026-11-05：版本号给用户看，判断"是不是旧页面"。

        返回 HTML 的 md5 前 7 位 + 文件修改时间 + 大小 + 容器启动时间。
        """
        import hashlib
        from pathlib import Path

        web = Path(__file__).resolve().parent.parent.parent / "web"
        idx = web / "index.html"
        try:
            raw = idx.read_bytes()
            h = hashlib.md5(raw).hexdigest()[:7]
            mt = time.strftime("%m-%d %H:%M", time.localtime(idx.stat().st_mtime))
            size = len(raw)
        except Exception:  # noqa: BLE001
            h, mt, size = "unknown", "unknown", 0
        try:
            import os
            up = int(time.time() - os.stat("/proc/1").st_mtime)
            uptime = "%dh%dm" % (up // 3600, (up % 3600) // 60)
        except Exception:  # noqa: BLE001
            uptime = "?"
        return JSONResponse(
            {"hash": h, "built": mt, "size": size, "uptime": uptime},
            headers={"Cache-Control": "no-store"})

    @app.get("/api/team-feed")
    async def api_team_feed(request: Request) -> Response:
        """团队动态（2026-11-11）：读 team/ 下的 decisions.md 和 current.md。

        仅管理员——普通成员不需要看团队内部决策。
        team/ 在宿主 /volume1/Media/Downloads/public/team/，容器里没挂载，
        所以走 ssh 读（deck 容器里有 ssh 吗？没有——改用 docker 挂载点或 HTTP？）
        """
        me = _current_user(request)
        if me is None or (me.get("role") or "") != "admin":
            return JSONResponse({"ok": False, "error": "仅管理员"}, status_code=403)

        import re as _re
        from pathlib import Path as _Path

        base = _Path("/app/.data/team")          # 容器内挂载点（见 compose）
        dec_file = base / "decisions.md"
        cur_file = base / "current.md"

        decisions: list[dict] = []
        if dec_file.exists():
            txt = dec_file.read_text(encoding="utf-8", errors="replace")
            # 每条以 "## YYYY-MM-DD 标题" 开头
            for m in _re.finditer(r"(?m)^##\s+(\d{4}-\d{2}-\d{2})\s+(.+?)\s*$", txt):
                decisions.append({"date": m.group(1), "title": m.group(2).strip(), "who": ""})
        decisions.reverse()                       # 最新的在前
        decisions = decisions[:5]

        current: dict = {"doing": "", "todo": [], "blocked": ""}
        if cur_file.exists():
            txt = cur_file.read_text(encoding="utf-8", errors="replace")

            def _section(name: str) -> str:
                m = _re.search(r"(?ms)^##\s*" + name + r"\s*$(.*?)(?=^##\s|\Z)", txt)
                return (m.group(1) if m else "").strip()

            doing = _section("在做")
            # 「在做」里取第一行非表头、非空
            for line in doing.splitlines():
                t = line.strip()
                if not t or t.startswith("|") and ("---" in t or "成员" in t):
                    continue
                if t.startswith("|"):
                    cells = [c.strip() for c in t.strip("|").split("|")]
                    if len(cells) >= 2 and cells[1] and cells[1] not in ("—", "-", "（暂无）"):
                        current["doing"] = cells[0] + " · " + cells[1]
                        break
                elif t.startswith("-"):
                    current["doing"] = t.lstrip("- ").strip()
                    break

            todo_block = _section("待办")
            for line in todo_block.splitlines():
                t = line.strip()
                if t.startswith("- [ ]") or t.startswith("- [x]"):
                    body = t[5:].strip()
                    if body:
                        current["todo"].append(body)

            blk = _section("阻塞")
            for line in blk.splitlines():
                t = line.strip()
                if t.startswith("-"):
                    body = t.lstrip("- ").strip()
                    if body and body != "无":
                        current["blocked"] = body
                        break

        return JSONResponse(
            {"ok": True, "decisions": decisions, "current": current},
            headers={"Cache-Control": "no-store"})

    @app.get("/settings")
    async def settings_page(request: Request):
        # 2026-11-05：设置并入 /admin/users，老链接 302 过去。
        # 2026-11-29：遗留的旧设置页与其路由一起删掉（0083）。
        from fastapi.responses import RedirectResponse

        return RedirectResponse("/admin/users#me", status_code=302)

    # ── 2026-11-05：账号信息 / 改角色 / 重置密码 ─────────────────────

    def _find_by_id_or_name(uid: str):
        return users.find_user_by_id(uid) or users.find_user(uid)

    @app.put("/api/admin/users/{uid}/role")
    async def api_set_role(uid: str, request: Request) -> Response:
        _me = _current_user(request)
        if _me is None or (_me.get("role") or "") != "admin":
            return JSONResponse({"ok": False, "error": "仅管理员"}, status_code=403)
        body = await request.json()
        role = (body.get("role") or "").strip()
        if role not in ("admin", "member"):
            return JSONResponse({"ok": False, "error": "角色只能是 admin / member"}, status_code=400)
        u = _find_by_id_or_name(uid)
        if not u:
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        # 最后管理员检查放进同一个写事务，避免两个管理员并发降级后归零。
        got, reason = user_repo.set_role(str(u.get("id")), role)
        if reason == "last_admin":
            return JSONResponse(
                {"ok": False, "error": "这是最后一个管理员，不能降级；请先把别人设为 admin"},
                status_code=400)
        if got is None:
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        return JSONResponse({"ok": True, "role": role})

    @app.put("/api/admin/users/{uid}/password")
    async def api_set_password(uid: str, request: Request) -> Response:
        body = await request.json()
        pw = str(body.get("password") or "")
        me = _current_user(request)
        if me is None:
            return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
        target = _find_by_id_or_name(uid)
        if not target:
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        if (me.get("role") != "admin") and (target.get("id") != me.get("id")):
            return JSONResponse({"ok": False, "error": "只能改自己的密码"}, status_code=403)
        # P0（decisions/0085）：不再保留 6 位特例，按目标账号角色统一 8/10 位。
        try:
            users.validate_new_password(pw, target.get("role") or "member")
        except ValueError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        # 2026-11-05 修 bug：字段名是 password_hash（不是 pw / pw_hash）。
        got = user_repo.set_password_hash(str(target.get("id")), users.hash_password(pw))
        if got is None:
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        return JSONResponse({"ok": True})

    @app.get("/api/admin/users/{uid}/account")
    async def api_account_info(uid: str, request: Request) -> Response:
        me = _current_user(request)
        if me is None:
            return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
        target = _find_by_id_or_name(uid)
        if not target:
            return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
        if (me.get("role") != "admin") and (target.get("id") != me.get("id")):
            return JSONResponse({"ok": False, "error": "无权查看他人"}, status_code=403)
        return JSONResponse({"ok": True, "account": {
            "id": target.get("id"), "name": target.get("name"),
            "role": target.get("role") or "member",
            "last_login": target.get("last_login") or "",
            "enabled": target.get("enabled", True),
        }})

    @app.get("/admin/users")
    async def admin_users_page(request: Request):
        """用户管理页（2026-11-05）。管理员专属，但页面本身只做静态壳，
        真正的权限判断在 /api/admin/users（member 调它会 403）。"""
        from fastapi.responses import HTMLResponse

        web_dir = Path(__file__).resolve().parent.parent.parent / "web"
        f = web_dir / "admin.html"
        if not f.exists():
            return HTMLResponse("<h1>admin.html 缺失</h1>", status_code=500)
        return HTMLResponse(f.read_text(encoding="utf-8"))

    @app.get("/api/admin/users")
    async def api_admin_users(request: Request) -> JSONResponse:
        # 2026-11-05：member 也允许进（个人设置并入此页），但服务端只返回他自己。
        me, deny = _require_admin(request)
        if deny:
            # 不是 admin：只回自己那一条，不暴露其他人
            cur = _current_user(request)
            if cur is None:
                return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
            only = [u for u in users.list_users() if u.get("id") == cur.get("id")]
            rows = []
            for u in only:
                rows.append({
                    "id": u.get("id"), "name": u.get("name"), "role": u.get("role"),
                    "created": u.get("created"),
                    "bindings": u.get("bindings") or {},
                    "vault": u.get("vault") or {},
                    "visibility": users.visibility_of(u),
                    "my_links": users.my_links_of(u),
                })
            # 2026-11-05 关键修复：必须带 catalog / modules，否则 admin.html 的
            # paint() 里 DATA.modules.forEach 抛错，整个展开面板变空白。
            from .registry import load_services as _ls2
            return JSONResponse({
                "ok": True, "users": rows, "self_only": True,
                "catalog": [x.to_dict() for x in _ls2()],
                "modules": users.MODULES,
            }, headers={"Cache-Control": "no-store"})
        from .registry import load_services
        rows = []
        for u in users.list_users():
            rows.append({
                "id": u.get("id"), "name": u.get("name"), "role": u.get("role"),
                "created": u.get("created"),
                "bindings": u.get("bindings") or {},
                "vault": u.get("vault") or {},
                "visibility": u.get("visibility") or users.default_visibility(u.get("role") or "member"),
            })
        return JSONResponse({
            "ok": True,
            "users": rows,
            "catalog": [s.to_dict() for s in load_services()],
            "modules": users.MODULES,
        }, headers={"Cache-Control": "no-store"})

    @app.put("/api/admin/users/{uid}/visibility")
    async def api_admin_set_visibility(uid: str, request: Request) -> JSONResponse:
        # 2026-11-05：member 也能改**自己**的可见性（个人设置里要能勾选）。
        me, deny = _require_admin(request)
        if deny:
            cur = _current_user(request)
            if cur is None:
                return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
            target = _find_by_id_or_name(uid)
            if target is None or target.get("id") != cur.get("id"):
                return JSONResponse({"ok": False, "error": "只能改自己的显示设置"}, status_code=403)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "error": "body 必须是对象"}, status_code=400)

        vis = body.get("visibility")
        if vis is not None and not isinstance(vis, dict):
            return JSONResponse({"ok": False, "error": "visibility 必须是对象或 null"}, status_code=400)
        if isinstance(vis, dict):
            # 只认这三个键，余下一律丢掉（防脏数据写进账号文件）
            clean = {
                "modules": [m for m in (vis.get("modules") or []) if m in users.MODULES],
                "services": vis.get("services"),
                "ext": vis.get("ext"),
            }
            if clean["services"] is not None:
                clean["services"] = [str(x) for x in clean["services"]][:200]
            if clean["ext"] is not None:
                clean["ext"] = [str(x) for x in clean["ext"]][:200]
            vis = clean

        got = users.set_visibility(uid, vis)
        if got is None:
            return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    @app.post("/api/admin/users/{uid}/copy-from/{other}")
    async def api_admin_copy_visibility(uid: str, other: str, request: Request) -> JSONResponse:
        me, deny = _require_admin(request)
        if deny:
            return deny
        # other 可以是 uid 或用户名；先按 id 找，再按名字找
        src = users.find_user_by_id(other) or users.find_user(other)
        if src is None:
            return JSONResponse({"ok": False, "error": "源用户不存在"}, status_code=404)
        vis = users.visibility_of(src)
        got = users.set_visibility(uid, vis)
        if got is None:
            return JSONResponse({"ok": False, "error": "目标用户不存在"}, status_code=404)
        return JSONResponse({"ok": True, "user": got})

    @app.get("/api/health/services")
    async def service_health(request: Request) -> Response:
        """健康点单独一个接口，避免内网不可达的服务拖慢首屏（见 decisions/0001 风险项）。

        P0（decisions/0085）：未登录不得读到上游清单；登录成员可见，保持首页健康点。
        """
        user = _current_user(request)
        if user is None:
            return JSONResponse(
                {"error": "unauthorized", "hint": "先登录（/login）"},
                status_code=401,
                headers={"Cache-Control": "no-store"},
            )
        try:
            result = await probe_health(settings, health_targets())
        except Exception as exc:  # noqa: BLE001
            return JSONResponse(
                {"ok": False, "error": str(exc), "up": {}},
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse({"ok": True, "up": result}, headers={"Cache-Control": "no-store"})

    # ── 账号与会话（decisions/0011）─────────────────────────────────────

    def _current_user(request: Request) -> dict | None:
        """cookie 优先；没有就试个人令牌（decisions/0030，手机快捷指令用）。

        DB 故障必须原样上抛，由 exception handler 返回 503；不能吞成 None，
        否则「存储坏了」会被误报成「未登录 401」（评审 P2-3）。
        """
        try:
            user = users.from_request(dict(request.cookies))
            if user:
                return user
        except state_db.DatabaseError:
            raise
        except Exception:  # noqa: BLE001 - 会话坏掉就当没登录
            pass
        header = request.headers.get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer":
            try:
                return users.token_user(value.strip())
            except state_db.DatabaseError:
                raise
            except Exception:  # noqa: BLE001 - 令牌文件坏了也不该 500
                return None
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

    def _who(request: Request) -> str | None:
        """当前请求算谁：成员 cookie 优先，其次 MCP_TOKEN。都没带就是 None。"""
        user = _current_user(request)
        if user is not None:
            return str(user.get("id") or user.get("name") or "anon")
        if _check_token(request) is None:
            return "token"
        return None

    @app.get("/api/bootstrap-status")
    async def bootstrap_status() -> dict:
        """账号库是不是空的。空 = 第一次启用，登录页显示「创建管理员」。"""
        return {"has_users": users.count_users() > 0}

    @app.get("/login")
    async def login_page(request: Request) -> object:
        """登录页的短地址：web/ 下是 login.html，这里做个名字上的跳转。

        **必须把 query 原样带过去**：门户的「通过主页登录」会带 `?next=<门户地址>`，
        307 到 /login.html 时丢掉 query 的话，登录完就回不到门户了（2026-11-03）。
        """
        from fastapi.responses import RedirectResponse

        qs = str(request.url.query or "")
        return RedirectResponse("/login.html" + ("?" + qs if qs else ""), status_code=307)

    # PWA（decisions/0025）：manifest 要 application/manifest+json（静态挂载猜不出这个后缀），
    # SW 要 no-cache（否则浏览器按启发式缓存，改了 sw.js 不生效）
    @app.get("/go")
    async def go_page(
        request: Request, url: str = Query(""), name: str = Query(""), sec: int = Query(5)
    ) -> object:
        """外链启动页（decisions/0047）：倒数自动打开目标站，可停住、可立即去。

        外网收藏 / 外网服务全走这里——人先看到「要开去哪儿」，再数 5 秒；
        AI 打开外站也同人一样给这页（倒计时是给扫码登录等动作留时间的）。
        `sec=1..60` 定倒计时长度，默认 5 秒（0047 勘误；2026-11-29 起代码与文案一致，
        页内自动打开走 sec=1 的快版，不双重倒数）。
        只跳 http(s) 外部域名；内网地址 / 纯 IP / 非网页 scheme 一律拒绝。
        """
        import ipaddress
        from urllib.parse import urlparse

        u = urlparse(url or "")
        host = (u.hostname or "").lower()
        looks_lan = (
            host in ("localhost", "") or host.startswith(("127.", "10.", "192.168."))
            or host.endswith((".local", ".lan", ".internal", ".arpa"))
            or (host.startswith("172.") and host.split(".")[:2][-1].isdigit()
                and 16 <= int((host.split(".") + ["0"])[1]) <= 31)
        )
        ip_like = False
        try:
            ipaddress.ip_address(host)
            ip_like = True
        except ValueError:
            pass
        if u.scheme not in ("http", "https") or ip_like or looks_lan:
            return JSONResponse({"error": "bad_url"}, status_code=400)
        safe_url = json.dumps(url).replace("<", "\\u003c")
        try:
            _sec = int(sec)
        except (TypeError, ValueError):
            _sec = 5
        secs = min(60, max(1, _sec))
        shown = (name or host).strip() or host
        return HTMLResponse(
            f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_escape(shown[:40])} · {secs} 秒后打开</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;display:grid;place-items:center;
  background:#0b0e14;color:#e8eaf2;font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif}}
.card{{text-align:center;padding:44px 52px;border-radius:22px;background:#141824;
  border:1px solid rgba(255,255,255,.08);box-shadow:0 20px 60px rgba(0,0,0,.45);max-width:86vw}}
.lg{{width:88px;height:88px;margin:0 auto 18px;border-radius:22px;display:grid;place-items:center;
  font-size:34px;font-weight:700;color:#fff;letter-spacing:1px;
  background:linear-gradient(135deg,#4d6bfe,#7b5cff);box-shadow:0 10px 30px rgba(77,107,254,.3)}}
h1{{margin:0 0 6px;font-size:21px;word-break:break-all}}
.sub{{margin:0 0 24px;color:#8a90a8;font-size:13px;word-break:break-all}}
.cnt{{font-size:62px;font-weight:700;color:#4d6bfe;font-variant-numeric:tabular-nums;line-height:1}}
.hint{{margin-top:10px;color:#8a90a8;font-size:12px}}
.row{{margin-top:22px;display:flex;gap:10px;justify-content:center;flex-wrap:wrap}}
a.g{{display:inline-block;padding:10px 22px;border-radius:13px;font-size:14px;text-decoration:none;
  background:#4d6bfe;color:#fff;font-weight:600}}
a.g:hover{{filter:brightness(1.1)}}
button.st{{padding:10px 22px;border-radius:13px;font-size:14px;cursor:pointer;
  border:1px solid rgba(255,255,255,.14);color:#e8eaf2;background:transparent}}
button.st:hover{{background:rgba(255,255,255,.06)}}
</style></head><body>
<div class="card">
  <div class="lg">{html_escape(shown[:2].upper())}</div>
  <h1>{html_escape(shown[:40])}</h1>
  <p class="sub">{html_escape(url[:120])}</p>
  <div class="cnt" id="n">{secs}</div>
  <div class="hint">秒后自动打开 · 扫码 / 验证码时点「停住」，慢慢来</div>
  <div class="row"><a class="g" href="{html_escape(url)}">立即打开</a>
    <button class="st" onclick="stop()">停住</button></div>
</div>
<script>
const TARGET = {safe_url};
let n = {secs}; let t = null;
const el = document.getElementById('n');
t = setInterval(() => {{
  n--; el.textContent = n > 0 ? n : 'GO';
  if (n <= 0) {{ clearInterval(t); t = null; location.assign(TARGET); }}
}}, 1000);
function stop(){{ if (t) clearInterval(t); t = null; el.textContent = '∞';
  document.querySelector('.hint').textContent = '已停住，点「立即打开」再去。'; }}
</script></body></html>"""
        )

    @app.get("/pub/{slug}")
    @app.get("/pub/{slug}/")
    async def published_page(request: Request, slug: str) -> object:
        """发布页（decisions/0048）：/pub/<slug>/ 直接给磁盘上的单文件 HTML。

        默认要 deck 登录；public=true 时任何人可看（slug 就是分享链接）。
        渲染带 `CSP: sandbox`（没有 allow-same-origin）——发布页在独立源里跑，
        拿不到 deck 的 cookie，也调不了 deck 的 API。
        """
        from fastapi.responses import HTMLResponse as _HTML

        page = pages.get_page(slug)
        if page is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        if not page["public"]:
            user = _current_user(request)
            if user is None and not _check_token(request):
                user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
            if user is None:
                return _denied_user()
        resp = _HTML(content=page["html"])
        resp.headers["Content-Security-Policy"] = (
            "sandbox allow-scripts allow-forms allow-modals allow-popups "
            "allow-popups-to-escape-sandbox allow-downloads"
        )
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "no-cache"
        # 公开分享是产品能力，但不应被搜索引擎索引（decisions/0085）。
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        return resp

    @app.get("/api/pages")
    async def api_pages(request: Request) -> JSONResponse:
        """已发布页清单（登录门）。"""
        user = _current_user(request)
        if user is None and not _check_token(request):
            user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
        if user is None:
            return _denied_user()
        rows = pages.list_pages()
        return JSONResponse({"ok": True, "count": len(rows), "pages": rows})

    # ── 2026-11-12：页面删除 / 回收站 / 恢复（仅 admin）────────────

    def _need_admin(request: Request):
        u = _current_user(request)
        if u is None:
            return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
        if (u.get("role") or "") != "admin":
            return JSONResponse({"ok": False, "error": "仅管理员"}, status_code=403)
        return None

    @app.delete("/api/pages/{slug}")
    async def api_delete_page(slug: str, request: Request) -> Response:
        deny = _need_admin(request)
        if deny:
            return deny
        r = pages.delete_page(slug)
        if r is None:
            return JSONResponse({"ok": False, "error": "页面不存在或 slug 非法"}, status_code=404)
        return JSONResponse({"ok": True, **r})

    @app.get("/api/pages-trash")
    async def api_pages_trash(request: Request) -> Response:
        deny = _need_admin(request)
        if deny:
            return deny
        rows = pages.list_trash()
        return JSONResponse({"ok": True, "count": len(rows), "items": rows},
                            headers={"Cache-Control": "no-store"})

    @app.post("/api/pages-trash/{trashed}/restore")
    async def api_restore_page(trashed: str, request: Request) -> Response:
        deny = _need_admin(request)
        if deny:
            return deny
        r = pages.restore_page(trashed)
        if r is None:
            return JSONResponse({"ok": False, "error": "回收项不存在、格式非法，或同名页面已存在"}, status_code=400)
        return JSONResponse({"ok": True, **r})

    async def _publish_body(request: Request) -> tuple[dict | None, JSONResponse | None]:
        """收发布请求：JSON 或 multipart（file/html 字段），两条都给外部 agent 用。"""
        ctype = (request.headers.get("content-type") or "").lower()
        if "application/json" in ctype:
            try:
                body = await request.json()
            except Exception:
                return None, JSONResponse(
                    {"error": "bad_request", "hint": "JSON 解析失败"}, status_code=400)
            return (body if isinstance(body, dict) else {}), None
        if "multipart/form-data" in ctype or "application/x-www-form-urlencoded" in ctype:
            form = await request.form()
            html = form.get("html")
            if html is None:
                up = form.get("file")
                if up is not None and hasattr(up, "read"):
                    html = (await up.read()).decode("utf-8", "replace")
            return {
                "html": html or "",
                "title": form.get("title") or "",
                "slug": form.get("slug") or "",
                "public": str(form.get("public") or "").lower() in ("1", "true", "yes", "on"),
            }, None
        return None, JSONResponse(
            {"error": "unsupported_media_type",
             "hint": "用 application/json，或 multipart/form-data（字段 file 或 html）"},
            status_code=415)

    @app.post("/api/pages")
    @app.post("/api/publish")
    async def api_publish_page(request: Request) -> JSONResponse:
        """发布 / 覆盖一页（登录或 MCP_TOKEN）。外部 agent 的入口，见 decisions/0048。

        - JSON：`{"title": "...", "slug": "...", "html": "<html>…", "public": false}`
        - 表单：multipart 的 `file`（上传 .html）或 `html` 字段
        只写磁盘、只新建/覆盖，不删任何东西；返回相对 url 与绝对 abs_url。
        """
        user = _current_user(request)
        if user is None and not _check_token(request):
            user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
        if user is None:
            # 发布专用令牌（decisions/0049）：只在这个接口有效，干不了别的
            scheme, _, value = (request.headers.get("authorization") or "").partition(" ")
            if scheme.lower() != "bearer" or not publish_tokens.verify(value.strip()):
                return _denied_user()
            user = {"name": "publish-token", "role": "publish", "bindings": {}, "id": ""}
        body, err = await _publish_body(request)
        if err is not None:
            return err
        body = body or {}
        # P0（decisions/0085）：公开发布只给管理员；成员/发布令牌/普通个人令牌
        # 只能发私有页，且在写盘之前拒绝，绝不覆盖旧页。
        if bool(body.get("public")) and (user.get("role") or "") != "admin":
            return JSONResponse(
                {"error": "forbidden", "hint": "公开发布仅管理员"},
                status_code=403,
            )
        title = str(body.get("title") or "").strip()
        slug = str(body.get("slug") or "").strip().lower() or pages.suggest_slug(title)
        out = pages.publish(
            slug,
            str(body.get("html") or ""),
            title=title,
            public=bool(body.get("public")),
            actor=(user or {}).get("name", ""),
        )
        if not out.get("ok"):
            return JSONResponse(out, status_code=400)
        base = (settings.deck_public or str(request.base_url)).rstrip("/")
        out["abs_url"] = base + out["url"]
        out["hint"] = "把 abs_url 给用户，或让他在首页「我的页面」里点开；要改就同 slug 再发一次。"
        return JSONResponse(out)

    def _token_admin(request: Request) -> dict | None:
        user = _current_user(request)
        if user is None and not _check_token(request):
            user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
        return user

    @app.get("/api/publish-tokens")
    async def api_publish_tokens(request: Request) -> JSONResponse:
        """发布令牌清单（只看元数据，永远不返回明文，decisions/0049）。"""
        user = _token_admin(request)
        if user is None:
            return _denied_user()
        rows = publish_tokens.list_tokens()
        return JSONResponse({"ok": True, "count": len(rows), "tokens": rows})

    @app.post("/api/publish-tokens")
    async def api_publish_token_create(request: Request) -> JSONResponse:
        """生成一枚发布令牌：明文只在这一次响应里出现。"""
        user = _token_admin(request)
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:
            body = {}
        out = publish_tokens.create(str((body or {}).get("label") or ""))
        return JSONResponse(out)

    @app.delete("/api/publish-tokens/{tid}")
    async def api_publish_token_revoke(request: Request, tid: str) -> JSONResponse:
        """吊销一枚（立即失效）。删的是凭据本身，不是内容。"""
        user = _token_admin(request)
        if user is None:
            return _denied_user()
        ok = publish_tokens.revoke(tid)
        return JSONResponse({"ok": ok, **({} if ok else {"error": "没有这枚令牌"})})

    @app.get("/manifest.webmanifest")
    async def webmanifest() -> FileResponse:
        return FileResponse(
            ROOT / "web" / "manifest.webmanifest",
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/sw.js")
    async def service_worker() -> FileResponse:
        return FileResponse(
            ROOT / "web" / "sw.js",
            media_type="application/javascript",
            # 2026-11-05：SW 文件本身绝不能被缓存，否则旧 worker 永远不更新。
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                     "Pragma": "no-cache", "Expires": "0"},
        )

    @app.post("/api/login")
    async def api_login(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        name = str(body.get("name", "")).strip()
        password = str(body.get("password", ""))

        # 防御性 fail-closed：Cookie 拆分后，可写会话只允许在 deck 主入口签发。
        # 当前 nginx 本来没把 /api/login 暴露到 book/ting/pod；这条防的是将来配错。
        if settings.cookie_split and not _is_deck_host(request):
            return JSONResponse(
                {"error": "wrong_host", "hint": "请在 deck 主入口登录"}, status_code=403
            )

        ip = netutil.client_ip(request.scope)
        key = login_key(name, ip)
        allowed, retry_after = login_limiter.check(key)
        if not allowed:
            # 被限流时不验密码、不建首账号，也不区分用户是否存在。
            audit.record(
                "auth.login.blocked",
                {"ip": ip, "name": name[:64]},
                {"ok": False, "reason": "rate_limit", "retry_after": retry_after},
            )
            return JSONResponse(
                {"error": "rate_limited", "retry_after": retry_after},
                status_code=429,
                headers={"Retry-After": str(retry_after), "Cache-Control": "no-store"},
            )

        if users.count_users() == 0:
            # 第一次启用：创建的人自动成为管理员（密码下限按管理员 10 位）
            try:
                user = users.add_user(name, password, role="admin")
            except ValueError as exc:
                return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
            login_limiter.reset(key)
        else:
            user = users.check_login(name, password)
            if user is None:
                login_limiter.consume(key)
                return JSONResponse(
                    {"error": "unauthorized", "hint": "姓名或密码不对"}, status_code=401
                )
            login_limiter.reset(key)

        session = users.make_session(user["id"], users.session_epoch(user))
        sso = users.make_sso_session(user["id"], users.session_epoch(user), settings.sso_ttl)
        saved = users.parse_saved(request.cookies.get(users.SAVED_COOKIE, ""))
        saved = [v for v in saved if users.session_uid(v) != user["id"]] + [session]

        resp = JSONResponse({"ok": True, "user": users.public_view(user)})
        # 两枚 Cookie 的 domain/secure/生命周期统一收敛到 helper（decisions/0085）：
        # deck_session host-only，deck_sso 父域短命只读；`secure` 跟着协议走。
        _issue_session_cookies(resp, request, session, sso)
        # 这台设备记住这个人，之后「谁在用」可以直接切（decisions/0031）。
        # deck_saved 保持 host-only（不放 Domain），只存 v2 aud=session。
        resp.set_cookie(
            users.SAVED_COOKIE,
            ",".join(saved),
            max_age=SESSION_TTL,
            httponly=True,
            secure=_is_https(request.scope),
            samesite="lax",
            path="/",
        )
        return resp

    @app.post("/api/logout")
    async def api_logout(request: Request) -> JSONResponse:
        """退出当前这个人的登录态；设备上记住的其他人还在（decisions/0031）。"""
        current = request.cookies.get(COOKIE_NAME, "")
        uid = users.session_uid(current)
        saved = [v for v in users.parse_saved(request.cookies.get(users.SAVED_COOKIE, "")) if users.session_uid(v) != uid]
        resp = JSONResponse({"ok": True})
        # 2026-11-05: 登出必须真登出。历史上有两份同名 session（host-only 遗留 + 父域），
        # 只删一种，另一份还在 -> 中间件看到「有 CW 会话、没 deck 会话」就自动代登。
        for _dom in (None, _sso_cookie_domain(request)):
            resp.delete_cookie(COOKIE_NAME, path="/", domain=_dom)
            resp.delete_cookie(users.SSO_COOKIE, path="/", domain=_dom)
            resp.delete_cookie("session", path="/", domain=_dom)
        for _n in ("reader_sid", "ts_abs", "ts_user"):
            resp.delete_cookie(_n, path="/")
        # 60 秒内跳过 SSO 自动登录，否则删完 cookie 的同一链里就被拉回去
        resp.set_cookie("deck_logged_out", "1", max_age=60, path="/",
                        httponly=True, samesite="lax", secure=_is_https(request.scope))
        if saved:
            resp.set_cookie(
                users.SAVED_COOKIE, ",".join(saved),
                max_age=SESSION_TTL, httponly=True, secure=_is_https(request.scope),
                samesite="lax", path="/",
            )
        else:
            resp.delete_cookie(users.SAVED_COOKIE, path="/")
        return resp

    @app.post("/api/logout/all")
    async def api_logout_all(request: Request) -> JSONResponse:
        """这台设备上所有人一起退出。"""
        resp = JSONResponse({"ok": True})
        for _dom in (None, _sso_cookie_domain(request)):
            resp.delete_cookie(COOKIE_NAME, path="/", domain=_dom)
            resp.delete_cookie(users.SSO_COOKIE, path="/", domain=_dom)
            resp.delete_cookie("session", path="/", domain=_dom)
        resp.delete_cookie(users.SAVED_COOKIE, path="/")
        for _n in ("reader_sid", "ts_abs", "ts_user"):
            resp.delete_cookie(_n, path="/")
        resp.set_cookie("deck_logged_out", "1", max_age=60, path="/",
                        httponly=True, samesite="lax", secure=_is_https(request.scope))
        return resp

    @app.get("/api/sessions")
    async def api_sessions(request: Request) -> JSONResponse:
        """这台设备上登录过的人（「谁在用」列表，decisions/0031）。

        不需要当前登录态：退出后还要能选人。凭据就是 httponly 的 deck_saved，
        设备上已经存着这些会话——列出名字不增加新的访问能力。
        """
        active = users.session_uid(request.cookies.get(COOKIE_NAME, ""))
        rows = []
        for value in users.parse_saved(request.cookies.get(users.SAVED_COOKIE, "")):
            user = users.find_user_by_id(users.session_uid(value))
            if not user:
                continue
            view = users.public_view(user)
            view["active"] = users.session_uid(value) == active
            rows.append(view)
        return JSONResponse({"sessions": rows})

    @app.post("/api/switch")
    async def api_switch(request: Request) -> JSONResponse:
        """切到这台设备上登录过的另一个成员。没登录过的人切不过去。

        同样不需要当前登录态（退出后直接选人）；白名单就是 deck_saved。
        """
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        want = str((body or {}).get("id") or "")
        for value in users.parse_saved(request.cookies.get(users.SAVED_COOKIE, "")):
            if users.session_uid(value) != want:
                continue
            user = users.find_user_by_id(want)
            if not user or not users.session_ok(user, value):
                continue
            resp = JSONResponse({"ok": True, "user": users.public_view(user)})
            sso = users.make_sso_session(user["id"], users.session_epoch(user), settings.sso_ttl)
            _issue_session_cookies(resp, request, value, sso)
            return resp
        return JSONResponse(
            {"error": "not_saved", "hint": "这个人还没在这台设备上登录过，先点「添加成员」"},
            status_code=404,
        )

    @app.get("/api/me")
    async def api_me(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        # 前端 openApp() 用 ME.vault 判断「这个人有没有这个应用的凭据」：
        # 有才走 /api/handoff 免登票据，没有就直连（=要手输密码）。
        # 这个字段曾漏掉，导致**所有人点卡片都直连**、免登形同虚设（2026-11-03 实测）。
        payload = dict(user)
        payload["vault"] = vault.status(user["id"])
        return JSONResponse({"ok": True, "user": payload})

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

    @app.post("/api/me/password")
    async def api_change_password(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        try:
            users.change_password(str(user["id"]), str(body.get("old") or ""), str(body.get("new") or ""))
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        return JSONResponse({"ok": True})

    # 2026-11-05：个人令牌的生成/撤销 UI 已从「我的账号」弹窗移除（用户要求精简）。
    # **接口保留**（/api/tokens 的增删查）——已有个人 token 仍用于手机快捷指令/脚本鉴权，
    # 删接口会让那些脚本突然失效。只是界面上不再露出。
    @app.get("/api/tokens")
    async def api_tokens(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return JSONResponse({"tokens": users.list_tokens(str(user["id"]))})

    @app.post("/api/tokens")
    async def api_token_create(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:
            body = {}
        try:
            row = users.issue_token(str(user["id"]), str((body or {}).get("label") or ""))
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "token": row["token"], "id": row["id"], "label": row["label"]})

    @app.delete("/api/tokens/{token_id}")
    async def api_token_revoke(token_id: str, request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        ok = users.revoke_token(str(user["id"]), token_id)
        return JSONResponse({"ok": ok}, status_code=200 if ok else 404)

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
            user = users.add_user(
                str(body.get("name", "")),
                str(body.get("password", "")),
                role=str(body.get("role") or "member"),
            )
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
            if password:
                # 管理员重置：会 +1 会话代数，这个人的旧会话全部作废（decisions/0032）
                user = users.reset_password(uid, str(password))
                if user is None:
                    return JSONResponse({"error": "not_found"}, status_code=404)
            user = users.update_user(
                uid,
                password=None,  # 密码只走 reset_password，别绕过代数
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

    # ── 家庭账号：一处建号（2026-11-03）──────────────────────────────
    @app.post("/api/family/add")
    async def api_family_add(request: Request) -> JSONResponse:
        """deck 当账号中心：Emby → ABS → reader 一次开通（CW 那步手点，见 family.py）。"""
        admin = _admin(request)
        if not isinstance(admin, dict):
            return admin
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"error": "bad_request"}, status_code=400)
        from . import family

        try:
            out = await family.provision(
                str((body or {}).get("name", "")),
                role=str((body or {}).get("role") or "member"),
                admin_uid=admin.get("id") or "",
                cw_login=_cw_silent_login,
            )
        except ValueError as exc:
            return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": "failed",
                                 "hint": f"{type(exc).__name__}: {exc}"}, status_code=500)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    @app.post("/api/family/delete/{uid}")
    async def api_family_delete(uid: str, request: Request) -> JSONResponse:
        """按 vault 里记的 remote_uid 反向删。reader / CW 没有删除接口，返回 manual。"""
        admin = _admin(request)
        if not isinstance(admin, dict):
            return admin
        from . import family

        try:
            out = await family.deprovision(uid, admin_uid=admin.get("id") or "")
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"error": "failed",
                                 "hint": f"{type(exc).__name__}: {exc}"}, status_code=500)
        return JSONResponse(out, headers={"Cache-Control": "no-store"})

    @app.get("/api/my-password/{svc}")
    async def api_my_password(svc: str, request: Request) -> JSONResponse:
        """「复制密码」只给本人。管理员的 role 也拿不到别人的——按本人 uid 取。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        cred = vault.get_credential(user["id"], svc)
        if not cred or not cred.get("password"):
            return JSONResponse({"error": "not_bound", "hint": "这个应用还没给你建号"},
                                status_code=404)
        return JSONResponse({"ok": True, "svc": svc, "username": cred.get("username"),
                             "password": cred.get("password")},
                            headers={"Cache-Control": "no-store"})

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

    def _go_page(text: str, link: bool = True, redirect: str = "", secs: int = 2) -> HTMLResponse:
        """提示页。给了 redirect 就一定会自己跳走（fail-open：别让人停在提示页）。"""
        back = '<p><a href="/" style="color:var(--acc,#7cc4ff);text-decoration:none">← 回首页</a></p>' if link else ""
        jump = ""
        if redirect:
            esc = html_escape(redirect, quote=True)
            jump = (
                f'<meta http-equiv="refresh" content="{secs};url={esc}">'
                f'<p style="margin-top:12px"><a href="{esc}" style="color:#7cc4ff;text-decoration:none">'
                f'没反应？点这里继续 →</a></p>'
            )
        return HTMLResponse(
            f'<!doctype html><meta charset="utf-8">{jump}<body style="{_GO_CSS}"><div>{text}{back}</div></body>',
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    def _helper_html(svc: str, then: str, cred: dict) -> str:
        """把「这个人」的会话写进这个域，然后跳进应用。

        页面本身跑在应用域名上（deck 域原住 ABS；其余走 Lucky/前置转发），
        所以脚本能直接写那个域的存储。**怎么写由 sso.py 那张表说了算**：
        localstorage 型写令牌、cookie 型写 cookie、browser_login 型让浏览器
        自己在本域登一次（那种应用的会话绑客户端 IP/UA，服务端换的用不了）。
        令牌只出现在这一跳的 HTML 里（TLS 之下），票据一次一用。
        """
        from . import sso

        js = json.dumps
        spec = sso.get(svc)
        if spec is None:
            return "<!doctype html><meta charset=utf-8><body>不认识这个应用。</body>"
        if spec.kind == "browser_login":
            # 账号密码只在这一跳里出现一次（一次性票据、30 秒、单次用）
            body_js = sso.render(spec.login_js, {
                "username": js(cred.get("username") or ""),
                "password": js(cred.get("password") or ""),
                "then": js(then),
                "session": js(spec.session or "FileStation"),
            })
            # 填表是异步的（要等登录页加载）：失败/超时也要自己跳过去，别停在提示页
            nav = ("setTimeout(function(){try{location.replace(then)}catch(e){}},2500)")
        else:
            values = {
                "token": js(cred.get("token") or ""),
                "username": js(cred.get("username") or ""),
                "password": js(cred.get("password") or ""),
                "server_id": js(cred.get("server_id") or ""),
                "user_id": js(cred.get("token_user_id") or ""),
                "avatar": js(cred.get("avatar") or ""),
                "level": js(cred.get("level") or 2),
                "super_user": js(bool(cred.get("super_user"))),
                "permissions": js(cred.get("permissions") or {}),
                "refresh": js(cred.get("refresh") or ""),
                "extra": js(cred.get("extra") or "{}"),
            }
            body_js = sso.render(spec.inject, values)
            nav = "try{location.replace(then)}catch(e){location.replace('/')}"
        # fail-open：注入脚本万一在国产内置浏览器里抛错（localStorage 被禁、
        # 跨源写入被拦等），绝不能让人停在这一页——always 跳，另加可见兜底链接
        # 与 meta refresh。（2026-11-01 夸克白屏事故）
        esc_then = html_escape(then)
        fallback_link = (
            '<p style="margin-top:14px"><a href="' + esc_then +
            '" style="color:#7cc4ff;text-decoration:none">没反应？点这里直接进入 →</a></p>'
        )
        # 所有类型都给 meta refresh：脚本挂了也不能把人停在「正在进入，稍候…」
        # （2026-11-01 夸克实测：browser_login 的填表脚本失败就是这个症状）
        meta_refresh = '<meta http-equiv="refresh" content="3;url=' + esc_then + '">'
        redirect_js = (
            ";try{" + nav + "}catch(e){try{location.href=then}catch(e2){}}"
            if nav else ""
        )
        return (
            '<!doctype html><meta charset="utf-8"><title>跳转中…</title>'
            + meta_refresh
            + '<pre style="font:13px system-ui;color:#888;margin:24px">正在用你绑定的账号登录…'
            + '失败也会在 3 秒内自动跳到登录页</pre>'
            + fallback_link
            + "<script>(function(){var then=" + js(then) + ";"
            + "try{" + body_js + "}catch(e){}"
            + redirect_js
            + "})();</script>"
        )

    @app.get("/deck-go")
    async def deck_go(request: Request, ticket: str = Query("")) -> HTMLResponse:
        # 预取/预渲染不发真请求、也不消耗票据（与 handoff 的 60s 幂等窗口双保险）
        hint = " ".join(
            str(request.headers.get(h, "")).lower()
            for h in ("sec-purpose", "purpose", "x-purpose", "x-moz")
        )
        if "prefetch" in hint or "preview" in hint or "prerender" in hint:
            return HTMLResponse("", status_code=204, headers={"Cache-Control": "no-store"})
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
            from . import sso as _sso
            spec = _sso.get(svc)
            label = spec.label if spec else svc
            target = (spec.public_url + spec.default_then) if spec else "/"
            return _go_page(
                f"还没绑定 {label}（或绑定的密码已失效）。<br>"
                f"2 秒后跳到它的登录页，登录成功后到 deck 右上角「应用绑定」补绑即可。",
                redirect=target)
        except Exception as exc:  # noqa: BLE001 - 应用侧网络故障别报 500
            from . import sso as _sso
            spec = _sso.get(svc)
            target = (spec.public_url + spec.default_then) if spec else "/"
            return _go_page(
                f"自动登录失败（应用那边暂时联系不上）：{type(exc).__name__}。<br>"
                f"2 秒后直接跳过去，你可以手动登录。", redirect=target)
        return HTMLResponse(
            _helper_html(svc, str(pay.get("then") or ""), cred),
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    def _handoff_url_base(svc: str, request: Request) -> tuple[str, str]:
        """票据要落到哪个域名。（deck 域 = 本请求的 Host；Emby/Calibre 域 = 公网地址）"""
        from . import sso

        spec = sso.get(svc)
        public = (spec.public_url if spec else "") or ""
        # 2026-11-03：abs 以前特殊处理成「用本请求的 Host」（当时 ABS 与 deck 同域）。
        # 现在 ABS 在独立域 audiobook.tinyseven.cc，票据必须落在**它自己的域**，
        # token 才写得进那域的 localStorage。该域的 /deck-go 由 web-front(8412) 透回 deck。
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

    @app.get("/api/dl-auth")
    async def api_dl_auth(request: Request) -> Response:
        """`/dl/` 的 nginx auth_request 专用只读门（decisions/0085）。

        接受 v2 `deck_session`（deck 域）或 v2 `deck_sso`（应用域，父域 Cookie）；
        v1 旧会话不再为下载开门。返回 204/401，不写数据、不签发 Cookie。
        """
        if users.dl_auth_from_request(dict(request.cookies)) is None:
            return Response(status_code=401, headers={"Cache-Control": "no-store"})
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @app.get("/api/whoami")
    async def api_whoami(request: Request) -> Response:
        """给 nginx 的 auth_request 用：永远 200，用响应头 X-User 说"我是谁"。

        - 已登录 → X-User: 用户名（nginx 拿它做 Calibre-Web 的反代登录头）
        - 未登录 → X-User 为空（nginx 注入空值 → CW 走自己的登录页，fail-closed）
        这样即使 deck 挂了，nginx 的 auth_request 读不到头，也只会退化成"要登录"，
        而不是把请求放行成匿名可写。
        """
        user = users.whoami_from_request(dict(request.cookies))
        if user is None:
            # 保留现有 Bearer 本域回退（个人令牌/脚本调 whoami），不扩大权限。
            header = request.headers.get("authorization", "")
            scheme, _, value = header.partition(" ")
            if scheme.lower() == "bearer":
                try:
                    user = users.token_user(value.strip())
                except Exception:  # noqa: BLE001 - 令牌文件坏了也不该 500
                    user = None
        name = (user or {}).get("name") or ""
        # 2026-11-03：除了 nginx 要的 X-User 头，**body 也要给一份 JSON**。
        # 听课/播客门户那侧的反查是 `json.loads(r.read())` 然后找 user/name 字段——
        # 我们以前只回头不给 body，它解析成 {} 就永远拿不到人，于是退回匿名
        # （用户看到的 `local` / 「未登录」就是这么来的）。
        out = JSONResponse(
            {"ok": True, "user": name},
            headers={"X-User": _header_safe(name), "Cache-Control": "no-store"})

        # 评审 H-1：只读凭据（父域 sso / v1）只能展示身份，不能换完整 CW 会话。
        # 只有验签通过、受众为 session、代数和用户都对得上的 host-only v2 会话
        # 才算可写身份；sso/v1 不刷新、不代登。
        raw_session = request.cookies.get(COOKIE_NAME, "")
        claims = users.read_session_claims(raw_session)
        session_user = users.from_request(dict(request.cookies))
        writable = bool(
            session_user
            and claims
            and not claims.legacy
            and claims.aud == "session"
            and claims.uid == session_user.get("id")
        )

        # 只有有效 host-only v2 session 时才滑动刷新父域 sso；只带 sso 不续期。
        if writable:
            domain = _sso_cookie_domain(request)
            if domain:
                out.set_cookie(
                    users.SSO_COOKIE,
                    users.make_sso_session(claims.uid, claims.epoch, settings.sso_ttl),
                    max_age=settings.sso_ttl,
                    domain=domain,
                    httponly=True,
                    secure=_is_https(request.scope),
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
                from . import book_session

                raw = request.headers.get("cookie", "")
                have = book_session._cw_session_of(raw)
                cur = book_session._who_is(raw) if have else ""
                if not (cur and cur.lower() == name.lower()):
                    cred = vault.get_credential((session_user or {}).get("id") or "", "calibre") or {}
                    uname = (cred.get("username") or "").strip()
                    upass = cred.get("password") or ""
                    if uname and upass:
                        sess = book_session._cw_login(uname, upass)
                        if sess:
                            out.set_cookie("session", sess, domain=".tinyseven.cc",
                                           path="/", httponly=True, samesite="lax")
                            out.headers["X-Deck-Session-Fixed"] = "1"
                        else:
                            print("[whoami] CW 登录失败（%s）" % uname, flush=True)
            except Exception as exc:  # noqa: BLE001 - 会话修不好也不能拖垮 whoami
                print("[whoami] 会话检查异常: %s" % exc, flush=True)
        return out

    @app.get("/api/health/sso")
    async def api_health_sso(request: Request) -> JSONResponse:
        """身份链路自检：一次跑完「vault 有凭据 → 能登 CW → reader 认得」，写清断在哪一跳。

        为什么要有这个：过去四轮登录墙都是同一类问题的变体，每次靠人肉翻浏览器
        cookie 面板和容器日志定位。把它做成接口，出问题先看这里。
        """
        out = {"ok": False, "steps": []}
        user = _current_user(request)
        if user is None:
            out["steps"].append({"step": "deck 会话", "ok": False, "hint": "未登录 deck"})
            return JSONResponse(out, status_code=401)
        out["steps"].append({"step": "deck 会话", "ok": True, "detail": user.get("name", "")})

        cred = None
        try:
            cred = vault.get_credential(user["id"], "calibre")
        except Exception:  # noqa: BLE001
            cred = None
        has_cred = bool(cred and cred.get("username") and cred.get("password"))
        out["steps"].append({"step": "应用绑定（calibre）", "ok": has_cred,
                             "hint": "" if has_cred else "到「应用绑定」里绑一次 Calibre-Web"})
        if not has_cred:
            return JSONResponse(out)

        cw = await _cw_silent_login(user["id"])
        out["steps"].append({"step": "服务端登 Calibre-Web", "ok": bool(cw),
                             "hint": "" if cw else "CW 拒绝凭据或连不上，看 deck 日志"})
        if not cw:
            return JSONResponse(out)

        import httpx
        url = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
        try:
            async with make_client(settings, timeout=httpx.Timeout(2.0, connect=1.0),
                                   follow_redirects=False) as client:
                r = await client.get(url, headers={"cookie": "session=" + cw, "accept": "application/json"})
            ok = r.status_code == 200 and bool(r.json().get("authenticated"))
            out["steps"].append({"step": "reader 认这个会话", "ok": ok,
                                 "hint": "" if ok else "reader 与 CW 的 flask_session_key 不一致（挂载的 app.db 是否当前那份）"})
            out["ok"] = ok
        except Exception as exc:  # noqa: BLE001
            out["steps"].append({"step": "reader 可达", "ok": False, "hint": type(exc).__name__})
        return JSONResponse(out)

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
            from . import sso
            from .adapters.base import WriteError

            spec = sso.get(svc)
            if spec is None or not spec.auth:
                raise WriteError("这个应用暂时不能在这里绑定")
            info = await sso.resolve(spec.auth)(settings, username, password)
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
            refresh=info.get("refresh", ""),
            extra=info.get("extra", ""),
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

    @app.get("/api/sso-apps")
    async def api_sso_apps(request: Request) -> JSONResponse:
        """支持免登录的应用清单：页面据此渲染绑定行、识别卡片。

        加一个新应用 = 在 `sso.py` 的表里加一条 + 写个适配器，页面不用改。

        **有登录门**（decisions/0055）：这张表把家里有哪些应用、各自的主机名
        前缀与落点全列出来了，未登录的人不该拿到——那是免费的踩点清单。
        页面侧 `loadSSOApps()` 本来就带 try/catch 兜成空表，登录前拿 401
        不会影响任何渲染。
        """
        from . import sso

        if _current_user(request) is None:
            return _denied_user()
        apps = []
        for a in sso.APPS:
            apps.append({
                "key": a.key,
                "label": a.label,
                "host": a.host,
                "kind": a.kind,
                "prefix": a.then_prefix,
                "default_then": a.default_then,
            })
        return JSONResponse({"ok": True, "apps": apps})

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

    # ── 阅读页的划线与批注（decisions/0070）────────────────────────────
    # 阅读页跑在 book 域名下，跟 deck 不是同一个站；它靠 Calibre 的会话登录。
    # 所以：先用请求带来的 `session` cookie 到 Calibre-Web 验一次（60 秒缓存）；
    # Calibre 门通过后，才用 deck 自己的会话确定「是哪个 deck 用户」。
    # deck cookie 不能单独当鉴权（评审 P0-5）。
    _cal_sess_cache: dict[str, tuple[float, bool, str]] = {}

    async def _calibre_who(request: Request) -> tuple[bool, str]:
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
            from .adapters.calibre import check_session, session_username

            ok = await check_session(settings, token)
            if ok:
                username = await session_username(settings, token)
        except Exception:  # noqa: BLE001 - 校验不了就当没登录
            ok = False
        if len(_cal_sess_cache) > 200:
            _cal_sess_cache.clear()
        _cal_sess_cache[token] = (now, ok, username)
        return ok, username

    async def _calibre_ok(request: Request) -> bool:
        return (await _calibre_who(request))[0]

    async def _annotation_user(request: Request) -> tuple[str | None, str]:
        """批注身份：先过 Calibre 会话门，再解析 deck 用户。

        需求 §6.3 / 决策 0070：用户身份与书库登录二者都要满足。只有 deck cookie
        没有 Calibre 会话时返回 `need-calibre-login`，不读写、不落到共享桶。
        """
        ok, username = await _calibre_who(request)
        if not ok:
            return None, "need-calibre-login"
        user = _current_user(request)
        if user is not None:
            return str(user.get("id") or ""), ""
        if username:
            uid = vault.find_user_by_svc_username("calibre", username)
            if not uid:
                found = users.find_user(username)
                uid = str(found.get("id") or "") if found else None
            if uid:
                return uid, ""
        return None, "need-user-identity"

    @app.get("/api/annotations/{book_id}")
    async def api_annotations_get(book_id: str, request: Request) -> JSONResponse:
        uid, err = await _annotation_user(request)
        if not uid:
            return JSONResponse({"ok": False, "error": err or "need-user-identity"}, status_code=401)
        try:
            items = anns.list_for(uid, book_id)
        except anns.AnnotationError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "items": items})

    @app.put("/api/annotations/{book_id}")
    async def api_annotations_put(book_id: str, request: Request) -> JSONResponse:
        """整本覆盖（前端发当前全集），重复执行结果一样。"""
        if not await _calibre_ok(request):
            return JSONResponse({"ok": False, "error": "need-calibre-login"}, status_code=401)
        # Calibre-Web 的 `session` 也是 Cookie 凭据：非安全方法必须过同源校验，
        # 不能只靠 SameSite（decisions/0085 G6）。Bearer 路径本来就不走这里。
        if not netutil.origin_ok(request.scope):
            return JSONResponse({"ok": False, "error": "csrf_rejected"}, status_code=403)
        uid, err = await _annotation_user(request)
        if not uid:
            return JSONResponse({"ok": False, "error": err or "need-user-identity"}, status_code=401)
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "body 不是 JSON"}, status_code=400)
        items = body.get("items") if isinstance(body, dict) else None
        try:
            saved = anns.replace(uid, book_id, items if isinstance(items, list) else [])
        except anns.AnnotationError as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "count": len(saved)})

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
        # ⚠️ 必须先复制一层：缓存未命中时 get_snapshot 返回的就是缓存里那个
        # 对象本身（snapshot.py 存进去再原样 return），就地改字段会把
        # 「公网口径」写死进缓存，之后所有人（含内网）都只剩几张卡。
        payload = dict(await get_snapshot(force=bool(force), binding=binding_of(user)))
        payload["user"] = user

        # 简报里「N 个内容停在半途」必须等于下面「正在进行」的实际条数。
        # 以前这个 N 是各 adapter 自己报的 in_progress 之和（未完成条目总数），
        # 与按泳道配额裁剪后的展示条数不同源 —— ghost 会看到「3 个」却只有 2 张卡，
        # 而且那 3 里混着别的来源（2026-11-03 用户截图发现）。这里统一以 now_items 为准。
        try:
            from . import inprogress

            now_rows = await inprogress.now_items_cached(
                binding=binding_of(user), limit=12,
                cookie=request.headers.get("cookie", ""),
                uid=user.get("id") or "", is_admin=(user.get("role") == "admin"),
                force=bool(force))
            n_now = len(now_rows)
            brief = dict(payload.get("brief") or {})
            lead = str(brief.get("lead") or "")
            import re as _re

            if n_now:
                lead = _re.sub(r"^\d+ 个内容停在半途。?", f"{n_now} 个内容停在半途。", lead) \
                    if _re.match(r"^\d+ 个内容停在半途", lead) else f"{n_now} 个内容停在半途。" + lead
            else:
                lead = _re.sub(r"^\d+ 个内容停在半途。?", "", lead)
                lead = "你还没有停在半途的内容。" + lead
            brief["lead"] = lead
            brief["in_progress"] = n_now
            payload["brief"] = brief
            # 把这次采集到的「正在进行」一并下发：前端页面本来还要再调一次
            # /api/now，两次独立采集在几秒内可能给出不同条数（缓存时机不同），
            # 于是「简报说 3 个、列表只有 2 条」这种自相矛盾就出现了。
            # 现在两者共用同一份数据（2026-11-03 ghost 首页实测）。
            payload["now"] = now_rows
        except Exception:  # noqa: BLE001 - 简报算不准也不该拖垮首页
            pass
        # 公网入口只给对外放开的那几张卡（decisions/0071）：内网直连看全量，
        # 外面点不到的服务不该出现在外面。
        if _is_public_request(request):
            payload["services"] = [
                s for s in payload["services"] if s.get("external")
            ]
        # 2026-11-05：按 user 的 visibility 裁（admin 全开 / member 按白名单）。
        # 服务端过滤——前端隐藏不算数（F12 就能看见）。
        payload["services"] = _visible_services(payload["services"], user)
        payload["visibility"] = users.visibility_of(user)
        payload["my_links"] = users.my_links_of(user)
        # 2026-11-05：brief（今日简报）默认关闭；关着就别返回那份数据，
        # 也不用再跑那几次全库统计查询（省开销）。
        if "brief" not in (payload["visibility"].get("modules") or []):
            payload.pop("brief", None)
            payload.pop("lead", None)
        # 「问谁」下拉：网关配好了才有这些项（decisions/0023、0024）
        payload["agents"] = hermes_agents.agents() + await octop_chat.agents()
        return JSONResponse(payload)

    @app.get("/api/notifications")
    async def api_notifications(request: Request) -> JSONResponse:
        """页面通知（decisions/0026）：只在页面开着时被轮询，不往站外推。

        事件是服务端巡检落盘的快照，这里只读文件——某个服务挂了也不会拖住它。
        """
        who = _who(request)
        if who is None:
            return _denied_user()
        return JSONResponse(
            {
                "events": watcher.events()[:50],
                "unread": watcher.unread(who),
                "watching": watcher.enabled(),
            }
        )

    @app.post("/api/notifications/read")
    async def api_notifications_read(request: Request) -> JSONResponse:
        who = _who(request)
        if who is None:
            return _denied_user()
        watcher.mark_read(who)
        return JSONResponse({"ok": True})

    def _music_emby_uid(user: dict) -> str:
        """当前 deck 用户对应的 Emby 账号 id（decisions/0077）。

        先看显式绑定 `bindings.emby`；没有就看凭据库里的 Emby 令牌属于谁
        （`.env` 的管理员密钥会被播种成管理员自己的凭据）。
        两个都没有 = 这个人没登录过 Emby，音乐页不给他用。
        """
        bound = str((binding_of(user) or {}).get("emby") or "")
        if bound:
            return bound
        try:
            cred = vault.get_credential(str(user.get("id") or ""), "emby") or {}
            return str(cred.get("token_user_id") or "")
        except Exception:  # noqa: BLE001 - 凭据坏了就当作没绑
            return ""

    # ── 音乐库页面（decisions/0072）──────────────────────────────────
    #
    # 浏览与播放分离：这里只出「看什么」的只读数据，播放仍走 0039/0050
    # 的 /api/player/...（令牌不出后端）。所有字段名由适配器统一，
    # 页面不认识 Emby 的任何原始字段。

    @app.get("/music")
    @app.get("/music.html")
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

    @app.get("/api/music/albums")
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
        return JSONResponse(
            {"ok": True, "items": await emby_media.music_albums(limit, start, sort, _music_emby_uid(user))}
        )

    @app.get("/api/music/artists")
    async def api_music_artists(
        request: Request, limit: int = Query(120, ge=1, le=300)
    ) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return JSONResponse(
            {"ok": True, "items": await emby_media.music_artists(limit, _music_emby_uid(user))}
        )

    @app.get("/api/music/albums/{album_id}")
    async def api_music_album(request: Request, album_id: str) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        row = await emby_media.music_album(album_id, _music_emby_uid(user))
        if row is None:
            return JSONResponse({"ok": False, "error": "专辑不存在或取不到"}, status_code=404)
        return JSONResponse({"ok": True, "album": row})

    @app.get("/api/music/artists/{artist_id}/albums")
    async def api_music_artist_albums(request: Request, artist_id: str) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return JSONResponse(
            {
                "ok": True,
                "items": await emby_media.music_artist_albums(
                    artist_id, user_id=_music_emby_uid(user)
                ),
            }
        )

    @app.get("/api/music/search")
    async def api_music_search(
        request: Request, q: str = Query(""), limit: int = Query(24, ge=1, le=60)
    ) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        rows = (
            await emby_media.music_search(q, limit, _music_emby_uid(user)) if q.strip() else []
        )
        return JSONResponse({"ok": True, "items": rows})

    # 歌单（decisions/0073）：只读磁盘上的 m3u，不新建、不修改。

    @app.get("/api/music/playlists")
    async def api_music_playlists(request: Request) -> JSONResponse:
        if _current_user(request) is None:
            return _denied_user()
        return JSONResponse({"ok": True, "items": music_playlists.scan()})

    @app.get("/api/music/playlists/{name}")
    async def api_music_playlist(request: Request, name: str) -> JSONResponse:
        if _current_user(request) is None:
            return _denied_user()
        path = music_playlists.find(name)
        if path is None:
            return JSONResponse({"ok": False, "error": "找不到这个歌单"}, status_code=404)
        files = music_playlists.entries(path)
        tracks = await emby_media.music_resolve_files(files)
        return JSONResponse(
            {
                "ok": True,
                "name": path.stem,
                "total": len(files),
                "missing": len(files) - len(tracks),
                "tracks": tracks,
            }
        )

    # 收藏与最近播放（decisions/0074）：都只读/只写 deck 本地账。

    @app.get("/api/music/favorites")
    async def api_music_favorites(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return JSONResponse({"ok": True, "items": favorites.listing(user["id"])})

    @app.post("/api/music/favorites")
    async def api_music_favorite_set(request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        ref = str(body.get("ref") or "")
        if not ref:
            return JSONResponse({"ok": False, "error": "缺条目"}, status_code=400)
        return JSONResponse(favorites.set(user["id"], body, bool(body.get("on"))))

    @app.get("/api/music/recent")
    async def api_music_recent(
        request: Request, limit: int = Query(50, ge=1, le=100)
    ) -> JSONResponse:
        """最近播放（decisions/0077）：优先用这个人 Emby 账号的跨设备记录，
        取不到再用状态库里的播放流水（0043/0084）。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        rows = await emby_media.music_recent(_music_emby_uid(user), limit)
        source = "emby"
        if not rows:
            rows = [r for r in plays.tail(limit) if str(r.get("src") or "") == "emby"]
            source = "local"
        return JSONResponse({"ok": True, "items": rows, "source": source})

    @app.get("/api/music/context")
    async def api_music_context(request: Request) -> JSONResponse:
        """当前 deck 用户对应的 Emby 账号（decisions/0077），页面用来显示「是谁的库」。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        uid = _music_emby_uid(user)
        info = await emby_media.music_user(uid)
        return JSONResponse({"ok": True, "bound": bool(uid), "emby": info})

    # ── 页面内播放器（decisions/0039）────────────────────────────────

    # 播放历史与歌词的路由要先登记，挡在通配的 resolve / index 前面
    @app.get("/api/player/history")
    async def api_player_history(request: Request) -> JSONResponse:
        """最近在听（decisions/0043）：deck 本地只读清单。"""
        if _current_user(request) is None:
            return _denied_user()
        return JSONResponse(
            {"ok": True, "items": plays.tail(int(request.query_params.get("limit") or 20))}
        )

    @app.post("/api/player/history")
    async def api_player_history_post(request: Request) -> JSONResponse:
        """页面上报「开播」。登录门在路由上；同条 60 秒内重复上报会自动省掉。"""
        if _current_user(request) is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        row = plays.record(
            {
                "src": str(body.get("src") or ""),
                "ref": str(body.get("ref") or ""),
                "ep": str(body.get("ep") or ""),
                "title": str(body.get("title") or ""),
                "sub": str(body.get("sub") or ""),
            }
        )
        if str(body.get("ref") or ""):
            inprogress.invalidate_now()
            return JSONResponse({"ok": True, "recorded": bool(row)})
        return JSONResponse({"ok": False, "error": "缺条目"}, status_code=400)

    @app.post("/api/player/position")
    async def api_player_position(request: Request) -> JSONResponse:
        """播放位置进 deck 续播账（decisions/0044）：只记本地，不碰外部。"""
        if _current_user(request) is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        result = await player.spot_save(body or {})
        inprogress.invalidate_now()
        return JSONResponse(result)

    @app.get("/api/player/resume")
    async def api_player_resume(request: Request) -> JSONResponse:
        """页面进来问一次：最后播到哪，能不能接上（decisions/0044）。"""
        if _current_user(request) is None:
            return _denied_user()
        return JSONResponse(await player.resume_top())

    @app.get("/api/player/{source}/{ref}/lyrics")
    async def api_player_lyrics(source: str, ref: str, request: Request) -> JSONResponse:
        """歌词（decisions/0042）：Emby 音源内嵌 LRC。没有就回空行。"""
        if _current_user(request) is None:
            return _denied_user()
        return JSONResponse(await player.lyrics(source, ref))

    @app.get("/api/player/{source}/{ref}")
    async def api_player_resolve(source: str, ref: str, request: Request) -> JSONResponse:
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return JSONResponse(
            await player.resolve(source, ref, request.query_params.get("episode", ""))
        )

    @app.get("/api/player/{source}/{ref}/{index}")
    async def api_player_audio(
        source: str, ref: str, index: int, request: Request
    ) -> Response:
        """音频字节流：浏览器带 deck cookie 来，上游令牌只活在服务端。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        return await player.stream(
            source, ref, int(index), request.headers.get("range", "")
        )

    @app.post("/api/player/{source}/{ref}/progress")
    async def api_player_progress(source: str, ref: str, request: Request) -> JSONResponse:
        """播放进度上报；写不回也要说话，别让页面白等。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        result = await player.save(
            source,
            ref,
            body.get("position") or 0.0,
            body.get("duration") or 0.0,
            str(body.get("episode") or ""),
        )
        inprogress.invalidate_now()
        return JSONResponse(result)

    @app.post("/api/agents/chat")
    async def api_agents_chat(request: Request) -> StreamingResponse:
        """和配置里的 Hermes bot 聊（decisions/0023）。

        服务端转 SSE：浏览器拿到 ``data: {"t": "…"}`` 增量，最后一帧 ``{"done":true}``。
        密钥只在这里用，页面永远看不到。
        """
        user = _current_user(request)
        if user is None and not _check_token(request):
            user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
        if user is None:
            return _denied_user()
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "bad_request"}, status_code=400)
        text = str(body.get("text") or "").strip()
        if not text:
            return JSONResponse({"error": "empty"}, status_code=400)
        agent = str(body.get("agent") or "").strip()
        if agent.startswith("octop:"):
            if not octop_chat.configured():
                return JSONResponse({"error": "agent_off"}, status_code=404)
            if not await octop_chat.allowed(agent):
                return JSONResponse({"error": "unknown_agent"}, status_code=400)
        else:
            if not hermes_agents.configured():
                return JSONResponse({"error": "agent_off"}, status_code=404)
            agent = agent or hermes_agents.agents()[0]["key"]
            if not hermes_agents.allowed(agent):
                return JSONResponse({"error": "unknown_agent"}, status_code=400)

        who = user.get("id") or user.get("name") or "anon"
        session_key = f"deck:{who}:{agent}"

        async def gen():
            # 上游可能在跑工具、几十秒才吐第一个字。中间没字节的话代理会掐断，
            # 页面也像死了一样——所以每 10s 发一行 SSE 注释当心跳（decisions/0023）。
            queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

            async def pump() -> None:
                try:
                    source = octop_chat if agent.startswith("octop:") else hermes_agents
                    async for piece in source.chat_stream(agent, text, session_key):
                        await queue.put(("t", piece))
                    await queue.put(("done", ""))
                except (hermes_agents.AgentError, octop_chat.OctopError) as exc:
                    await queue.put(("error", str(exc)))
                except Exception as exc:  # noqa: BLE001 - 网络抖动也要让人看到一句话
                    await queue.put(("error", f"网关没回话（{type(exc).__name__}）"))

            task = asyncio.create_task(pump())
            yield 'data: {"start": true}\n\n'
            try:
                while True:
                    try:
                        kind, value = await asyncio.wait_for(queue.get(), timeout=10)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
                        continue
                    if kind == "t":
                        yield "data: " + json.dumps({"t": value}, ensure_ascii=False) + "\n\n"
                    elif kind == "done":
                        yield 'data: {"done": true}\n\n'
                        return
                    else:
                        yield "data: " + json.dumps({"error": value}, ensure_ascii=False) + "\n\n"
                        return
            finally:
                task.cancel()

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )



    @app.get("/api/music")
    async def api_music(request: Request) -> JSONResponse:
        """音乐页数据（2026-11-05）：用本人 Emby token 读音乐库。

        filter=recent（默认）：最近播放的歌曲，按 LastPlayedDate 倒序。
        filter=albums：专辑列表，按最近添加倒序。
        返回字段刻意精简（一屏 24 条），封面走 Emby 的 Images/Primary 缩略。
        """
        user = _current_user(request)
        if user is None:
            return _denied_user()
        import httpx   # 本文件惯例：httpx 在函数内局部导入
        st = settings
        uid = (binding_of(user) or {}).get("emby") or st.emby_user
        if not (st.emby_url and st.emby_key and uid):
            return JSONResponse({"ok": False, "error": "Emby 未配置"}, status_code=200)
        flt = str(request.query_params.get("filter") or "recent")
        is_album = flt == "albums"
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
            async with make_client(settings, timeout=httpx.Timeout(8.0, connect=2.0),
                                   follow_redirects=False) as client:
                r = await client.get(url, params=params, headers={"X-Emby-Token": st.emby_key})
                data = r.json() if r.status_code == 200 else {}
        except Exception as exc:  # noqa: BLE001
            return JSONResponse({"ok": False, "error": "取不到音乐库：%s" % type(exc).__name__}, status_code=200)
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
        return JSONResponse({"ok": True, "filter": flt, "total": data.get("TotalRecordCount") or len(rows),
                             "items": rows}, headers={"Cache-Control": "no-store"})
    @app.get("/api/library")
    async def api_library(request: Request) -> JSONResponse:
        """听课 / 播客两栏的**全库**列表（2026-11-05：这两栏不止在途，库里有的都要）。

        分页：?lane=course|podcast&offset=0&limit=24。在途的置顶并带进度。
        """
        user = _current_user(request)
        if user is None:
            return _denied_user()
        lane = str(request.query_params.get("lane") or "course")
        if lane not in ("course", "podcast"):
            return JSONResponse({"error": "bad_request"}, status_code=400)
        try:
            offset = max(0, int(request.query_params.get("offset") or 0))
            limit = min(60, max(1, int(request.query_params.get("limit") or 24)))
        except ValueError:
            offset, limit = 0, 24
        data = await inprogress.library_items(lane, offset=offset, limit=limit)
        return JSONResponse({"ok": True, **data}, headers={"Cache-Control": "no-store"})
    @app.get("/api/now")
    async def api_now(request: Request, force: int = Query(0, ge=0, le=1)) -> JSONResponse:
        """「正在进行的」（decisions/0045）：页内账 + 服务正账 + 下载中的合一。

        首页不再调它（deck 已下发同一份）；脚本/旧客户端仍可用。
        默认走 12 秒 SWR（decisions/0085），`?force=1` 显式绕过。
        """
        user = _current_user(request)
        if user is None:
            return _denied_user()
        items = await inprogress.now_items_cached(
            binding=binding_of(user), cookie=request.headers.get("cookie", ""),
            uid=user.get("id") or "", is_admin=(user.get("role") == "admin"),
            force=bool(force))
        # no-store：这一格随时在变（进度/最近播放）。浏览器缓存旧响应会造成
        # 「明明改成 1 条了，页面上还是 2 条」的假象（2026-11-03 实际踩到）。
        return JSONResponse({"ok": True, "items": items},
                            headers={"Cache-Control": "no-store"})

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
        engine = str(body.get("engine") or "auto")  # auto / deck / agent，调试对比用
        try:
            result = await ask(
                text,
                binding=binding_of(user),
                user_name=user.get("name", ""),
                engine=engine if engine in ("auto", "deck", "agent") else "auto",
            )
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
        if isinstance(result, dict) and result.get("error") == "forbidden":
            return JSONResponse(result, status_code=403)
        inprogress.invalidate_now()
        return JSONResponse(result)

    if mcp_app is not None and token:
        log.info("MCP streamable HTTP enabled at /mcp")
    else:
        log.info("MCP HTTP disabled (set MCP_TOKEN to enable)")
    # 始终安装：未启用时 `/mcp` 明确 404，而不是落到静态目录的 405。
    app.add_middleware(McpHttpMiddleware, mcp_app=mcp_app, token=token)

    # HTML 不缓存：前端是单文件随代码走，别让浏览器拿旧 JS 渲染新后端的数据
    class _NoCacheHtml:
        def __init__(self, app: ASGIApp) -> None:
            self.app = app

        async def __call__(self, scope, receive, send) -> None:
            _path = scope.get("path", "")
            if scope.get("type") == "http" and (
                _path in ("/", "/index.html", "/login.html", "/music")
                or _path.startswith(("/js/", "/css/"))
            ):
                async def _send(message) -> None:
                    if message.get("type") == "http.response.start":
                        headers = MutableHeaders(scope=message)
                        headers["Cache-Control"] = "no-cache"
                    await send(message)

                await self.app(scope, receive, _send)
            else:
                await self.app(scope, receive, send)

    app.add_middleware(_NoCacheHtml)

    # 安全头（decisions/0055）。放在最外层：静态文件、/go、/deck-go、/api/* 都要戴。
    # 两条纪律：**不覆盖路由自己设过的头**（/pub 的 sandbox CSP 是 0048 定的，
    # _go_page 的 no-referrer 是 0012 定的），**不给反代出去的第三方应用戴**
    # （/audiobookshelf 是 ABS 自己的页面）。
    class _SecurityHeaders:
        def __init__(self, app: ASGIApp) -> None:
            self.app = app

        async def __call__(self, scope, receive, send) -> None:
            path = scope.get("path", "")
            if scope.get("type") != "http" or path.startswith(_NO_SEC_HEADERS):
                await self.app(scope, receive, send)
                return
            https = _is_https(scope)
            # 入站合法 request id 可回显（排障链路用）；否则生成一个；响应时 setdefault
            # 不覆盖路由自己设的值（与 CSP 的约定一致）。
            incoming = ""
            for key, value in scope.get("headers", []):
                if key.lower() == b"x-request-id":
                    incoming = value.decode("latin-1")
                    break
            request_id = incoming if _REQUEST_ID_RE.fullmatch(incoming) else secrets.token_hex(16)

            async def _send(message) -> None:
                if message.get("type") == "http.response.start":
                    h = MutableHeaders(scope=message)
                    h.setdefault(
                        "Content-Security-Policy",
                        _CSP_INDEX if path in ("/", "/index.html") else _CSP,
                    )
                    h.setdefault("X-Request-Id", request_id)
                    h.setdefault("X-Content-Type-Options", "nosniff")
                    h.setdefault("X-Frame-Options", "DENY")
                    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
                    h.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
                    # HSTS 只在真的 TLS 上发：LAN 里还有 http://<nas-ip>:9100 的用法，
                    # 明文响应上的 HSTS 浏览器本来就忽略，发了只是误导排查。
                    if https:
                        h.setdefault("Strict-Transport-Security", _HSTS)
                await send(message)

            await self.app(scope, receive, _send)

    # 音乐页必须有 Emby 身份（decisions/0077）
    class _MusicGate:
        def __init__(self, app: ASGIApp) -> None:
            self.app = app

        async def __call__(self, scope, receive, send) -> None:
            if scope.get("type") == "http":
                path = scope.get("path", "")
                if path.startswith("/api/music/") and path != "/api/music/context":
                    user = _current_user(Request(scope, receive))
                    if user is None:
                        resp = _denied_user()
                    else:
                        resp = (
                            None
                            if _music_emby_uid(user)
                            else JSONResponse(
                                {"ok": False, "error": "emby_not_bound",
                                 "hint": "请先用 Emby 账号登录后再听"},
                                status_code=403,
                            )
                        )
                    if resp is not None:
                        await resp(scope, receive, send)
                        return
            await self.app(scope, receive, send)

    # P0（decisions/0085）：请求体上限在内、CSRF 在外——跨源请求先 403，不读大 body。
    app.add_middleware(BodyLimitMiddleware)
    app.add_middleware(CsrfMiddleware)
    app.add_middleware(_MusicGate)
    app.add_middleware(_SecurityHeaders)

    web_dir = ROOT / "web"
    if web_dir.exists():
        app.mount("/", StaticFiles(directory=str(web_dir), html=True), name="web")

    return app


app = create_app()


def run() -> None:
    uvicorn.run(app, host="0.0.0.0", port=settings.port, log_level="info")


if __name__ == "__main__":
    run()
