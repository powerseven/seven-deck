from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlparse
from html import escape as html_escape

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp

from . import proxy as abs_proxy
from . import users, vault, handoff as sso
from . import bookmarks as bm
from . import summaries as sums
from . import watcher
from .adapters import hermes_agents, octop_chat
from .adapters.abs import AbsAdapter
from .adapters.emby import EmbyAdapter
from .ask import ask, confirm
from .config import ROOT, settings
from .mcp_http import McpHttpMiddleware
from .mcp_tools import build_mcp_server
from . import player
from . import plays
from . import inprogress
from . import pages
from . import publish_tokens
from .probe import probe_health
from .registry import health_targets
from .snapshot import get_snapshot
from .users import COOKIE_NAME, SESSION_TTL, binding_of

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

#: 这些路径**不戴 deck 的安全头**：`/audiobookshelf/...` 是 ABS 自己的页面，
#: deck 只做同域转发（0012）。替第三方应用定 CSP，只会把它弄坏——
#: 它的资源形状不由我们说了算。
_NO_SEC_HEADERS = ("/audiobookshelf",)


def _public_hosts() -> set[str]:
    """配置里写明的公网域名（小写、去端口）。这些域名只能从 Lucky 的 TLS 进。

    每次调用现算，不缓存：测试会改 `settings.*_public`，缓存会让改完不生效。
    """
    urls = (
        settings.deck_public,
        settings.emby_public,
        settings.abs_public,
        settings.mp_public,
        settings.calibre_public,
    )
    hosts = set()
    for url in urls:
        if not url.startswith("https://"):
            continue
        hosts.add(url[len("https://"):].split("/")[0].split(":")[0].lower())
    return hosts


def _is_https(scope_or_headers) -> bool:
    """这次请求走没走 TLS。

    判错的代价不对称：LAN 上还有 `http://<nas-ip>:9100` 的用法，给明文请求发
    `secure` cookie 等于**当场把人登不出去**，所以宁可漏判成明文。

    两个来源，**按这个顺序**（decisions/0056，2026-10-26 部署后实测改的）：

    1. ASGI 的 `scheme` 是 https —— 直连场景，最硬；
    2. 请求的 `Host` 是配置里写明的公网域名 —— 那些域名只能从 Lucky 的 7777
       用 TLS 进来，所以「Host 对了」就说明穿过了 TLS。

    `X-Forwarded-Proto` 只作最后一条参考，**不再当真凭据**：实测 Lucky 终结
    TLS 后根本不往上游传这个头；而 deck 在应用域名下还要过一层 nginx，
    那一层会按自己收到的 http 老老实实写成 `http`。只认它的话，HSTS 和
    `Secure` 在公网上永远不出现（首日部署就是这么漏的）。
    """
    if isinstance(scope_or_headers, dict):
        if scope_or_headers.get("scheme") == "https":
            return True
        pairs = scope_or_headers.get("headers") or []
    else:
        pairs = scope_or_headers
    host = ""
    forwarded = ""
    for key, value in pairs:
        if key == b"host" and not host:
            host = value.decode("latin-1").strip().lower().split(":")[0]
        elif key == b"x-forwarded-proto" and not forwarded:
            forwarded = value.decode("latin-1").split(",")[0].strip().lower()
    if host and host in _public_hosts():
        return True
    return forwarded == "https"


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
        for seed, label in ((vault.seed_calibre, "Calibre-Web"), (vault.seed_moviepilot, "MoviePilot"), (vault.seed_kavita, "Kavita")):
            try:
                seeded = await seed()
                if seeded:
                    log.info("vault: %s 已播种 %s", label, ",".join(seeded))
            except Exception as exc:  # noqa: BLE001 - 播种失败不能挡住整站
                log.warning("vault %s seed failed: %s", label, exc)
        # 主动巡检（decisions/0026）：一个进程里跑，不引 cron；挂了只影响铃铛
        watch_task = asyncio.create_task(watcher.loop(settings)) if watcher.enabled() else None
        try:
            if mcp_manager is None:
                yield
            else:
                async with mcp_manager.run():
                    yield
        finally:
            if watch_task is not None:
                watch_task.cancel()
                try:
                    await watch_task
                except (asyncio.CancelledError, Exception):  # noqa: BLE001 - 收摊时不报错
                    pass
            # ABS 代管的常驻连接池随进程收摊（decisions/0012）
            await abs_proxy.close_client()

    app = FastAPI(
        title="七小站",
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
        """cookie 优先；没有就试个人令牌（decisions/0030，手机快捷指令用）。"""
        try:
            user = users.from_request(dict(request.cookies))
            if user:
                return user
        except Exception:  # noqa: BLE001 - 会话坏掉就当没登录
            pass
        header = request.headers.get("authorization", "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer":
            try:
                return users.token_user(value.strip())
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
    async def login_page() -> object:
        """登录页的短地址：web/ 下是 login.html，这里做个名字上的跳转。"""
        from fastapi.responses import RedirectResponse

        return RedirectResponse("/login.html", status_code=307)

    # PWA（decisions/0025）：manifest 要 application/manifest+json（静态挂载猜不出这个后缀），
    # SW 要 no-cache（否则浏览器按启发式缓存，改了 sw.js 不生效）
    @app.get("/go")
    async def go_page(
        request: Request, url: str = Query(""), name: str = Query(""), sec: int = Query(5)
    ) -> object:
        """外链启动页（decisions/0047）：倒数自动打开目标站，可停住、可立即去。

        外网收藏 / 外网服务全走这里——人先看到「要开去哪儿」，再数 5 秒；
        AI 打开外站也同人一样给这页（倒计时是给扫码登录等动作留时间的）。
        `sec=1..60` 定倒计时长度（页内自动打开走 sec=1 的快版，不双重倒数）。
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
            headers={"Cache-Control": "no-cache"},
        )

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

        session = users.make_session(user["id"], users.session_epoch(user))
        saved = users.parse_saved(request.cookies.get(users.SAVED_COOKIE, ""))
        saved = [v for v in saved if users.session_uid(v) != user["id"]] + [session]

        resp = JSONResponse({"ok": True, "user": user})
        # `secure` 跟着这次请求的协议走，不写死（decisions/0055）：
        # 公网是 https（Lucky 终结 TLS，靠 X-Forwarded-Proto 认），
        # LAN 上还有 http://<nas-ip>:9100——写死 True 会把那条路当场登不出去。
        secure = _is_https(request.scope)
        resp.set_cookie(
            COOKIE_NAME,
            session,
            max_age=SESSION_TTL,
            httponly=True,
            secure=secure,
            samesite="lax",
            path="/",
        )
        # 这台设备记住这个人，之后「谁在用」可以直接切（decisions/0031）
        resp.set_cookie(
            users.SAVED_COOKIE,
            ",".join(saved),
            max_age=SESSION_TTL,
            httponly=True,
            secure=secure,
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
        resp.delete_cookie(COOKIE_NAME, path="/")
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
    async def api_logout_all() -> JSONResponse:
        """这台设备上所有人一起退出。"""
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE_NAME, path="/")
        resp.delete_cookie(users.SAVED_COOKIE, path="/")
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
            resp.set_cookie(
                COOKIE_NAME, value,
                max_age=SESSION_TTL, httponly=True, secure=_is_https(request.scope),
                samesite="lax", path="/",
            )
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
            nav = ""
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
        from . import sso

        spec = sso.get(svc)
        public = (spec.public_url if spec else "") or ""
        if svc == "abs":
            host = request.headers.get("host", "")
            proto = request.headers.get("x-forwarded-proto", "https").split(",")[0].strip()
            return f"{proto}://{host}", host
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
        return JSONResponse(await player.spot_save(body or {}))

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
        return JSONResponse(
            await player.save(
                source,
                ref,
                body.get("position") or 0.0,
                body.get("duration") or 0.0,
                str(body.get("episode") or ""),
            )
        )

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

    @app.get("/api/now")
    async def api_now(request: Request) -> JSONResponse:
        """「正在进行的」（decisions/0045）：页内账 + 服务正账 + 下载中的合一。"""
        user = _current_user(request)
        if user is None:
            return _denied_user()
        items = await inprogress.now_items(binding=binding_of(user))
        return JSONResponse({"ok": True, "items": items})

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
            if scope.get("type") == "http" and scope.get("path") in ("/", "/index.html", "/login.html"):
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

            async def _send(message) -> None:
                if message.get("type") == "http.response.start":
                    h = MutableHeaders(scope=message)
                    h.setdefault("Content-Security-Policy", _CSP)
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
