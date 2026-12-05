"""Audiobookshelf 在 deck 域名下的原生代管（decisions/0012）。

免登录的落点问题：应用的会话存在它自己域名的 localStorage 里，
deck 想替「已登录的人」注入会话，就必须**在同一个域上**见面。
ABS 的 web 和 API 本来就住在自己的子路径 `/audiobookshelf/` 下
（RouterBasePath，recon 实测），把同一条路径接到 deck 域名下就无需
任何改写：`deck 域/audiobookshelf/*` → 内网 ABS 的 `/audiobookshelf/*`。

这个模块管两件事：
1. HTTP 逐字节流转发（封面、音频 range 请求、`Range: bytes=…` 照搬）。
2. socket.io 的 WebSocket 转发（ABS 实时进度靠它；轮询模式走 HTTP 转发）。

规矩（decisions/0085 起）：进上游之前**先验 deck 登录**，只认 host-only 的
v2 `deck_session`；转发前剥掉 deck 自有 Cookie，ABS 的 Bearer 原样透传。
上游自己的身份判断仍归 ABS；deck 注入 token 只发生在 /deck-go 那一跳（handoff.py）。
"""

from __future__ import annotations

import asyncio
import logging

import httpx
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.websockets import WebSocket

from . import netutil

# 跳一跳就不该搬的逐跳头；host 由 httpx 重算，Response 不回传 transfer-encoding
_HOP_REQ = {"host", "content-length", "connection", "keep-alive", "transfer-encoding", "te", "upgrade"}
_HOP_RESP = {"content-length", "connection", "keep-alive", "transfer-encoding"}
#: deck 自己的凭据，禁止流向 ABS，也禁止从 ABS 流回浏览器。
_DECK_COOKIES = netutil.DECK_COOKIE_NAMES

log = logging.getLogger(__name__)

_client: httpx.AsyncClient | None = None


def _upstream_base() -> str:
    from .config import settings

    return settings.abs_url


def shared_client() -> httpx.AsyncClient:
    """一条常驻通道：读超时无限（音频要长流），连接超时照旧短。"""
    global _client
    if _client is None:
        from .config import settings

        _client = httpx.AsyncClient(
            verify=settings.verify_tls,
            timeout=httpx.Timeout(8.0, connect=4.0, read=None, write=None, pool=None),
        )
    return _client


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _proxy_user(request: Request) -> dict | None:
    """代理门：只认 host-only v2 `deck_session`；不认 Bearer、sso 或 v1。"""
    from . import users as _users

    return _users.from_request(dict(request.cookies))


def _strip_deck_cookies(cookie_header: str) -> str:
    """从 Cookie 头删掉 deck_*，其余（ABS 自己的）原样保留。"""
    return netutil.strip_deck_cookies(cookie_header)


def _strip_deck_set_cookie(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """上游想 Set-Cookie 覆盖 deck 凭据的，一律丢掉。"""
    out: list[tuple[bytes, bytes]] = []
    for key, value in headers:
        if key.lower() == b"set-cookie":
            name = value.decode("latin-1").split("=", 1)[0].strip().lower()
            if name in _DECK_COOKIES:
                continue
        out.append((key, value))
    return out


async def _ws_deny(ws: WebSocket) -> None:
    """先 accept 再 close(1008)：ASGI 在 accept 前 close 只能表达 HTTP 403。"""
    try:
        await ws.accept()
        await ws.close(code=1008)
    except Exception:  # noqa: BLE001 - 已经在收场了
        pass


async def forward(request: Request) -> Response:
    """HTTP 转发：先验 deck 登录，再照搬路径/方法/头/体（剥掉 deck 凭据）。"""
    if _proxy_user(request) is None:
        return JSONResponse(
            {"error": "unauthorized", "hint": "先登录（/login）"},
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
    base = _upstream_base()
    url = f"{base}{request.url.path}"
    if request.url.query:
        url += "?" + request.url.query
    headers: dict[str, str] = {}
    for k, v in request.headers.items():
        lower = k.lower()
        if lower in _HOP_REQ:
            continue
        if lower == "cookie":
            stripped = _strip_deck_cookies(v)
            if stripped:
                headers[k] = stripped
            continue
        headers[k] = v
    body = await request.body()
    client = shared_client()
    req = client.build_request(
        request.method, url, headers=headers, content=body or None
    )
    try:
        resp = await client.send(req, stream=True)
    except httpx.HTTPError as exc:
        log.warning("abs proxy %s %s: %s", request.method, request.url.path, type(exc).__name__)
        return Response(f"Audiobookshelf 连不上：{type(exc).__name__}", status_code=502)
    out = [
        (k.lower().encode("latin-1"), v.encode("latin-1", "ignore"))
        # multi_items() 而不是 items()：httpx 会把多条 Set-Cookie 用逗号并成一条，
        # 那样按名字清洗会误删 ABS 自己的 Cookie。
        for k, v in resp.headers.multi_items()
        if k.lower() not in _HOP_RESP
    ]
    out = _strip_deck_set_cookie(out)

    async def _pull():
        try:
            async for chunk in resp.aiter_raw():
                yield chunk
        finally:
            await resp.aclose()

    return StreamingResponse(
        content=_pull(),
        status_code=resp.status_code,
        headers=Headers(raw=out),
    )


async def forward_ws(ws: WebSocket) -> None:
    """socket.io WS 转发：先验 deck 登录 + 同源 Origin，失败以 1008 关闭。

    两步都在建立上游连接之前；鉴权失败不触达 ABS（decisions/0085）。
    """
    if _proxy_user_ws(ws) is None or not netutil.origin_ok(ws.scope):
        await _ws_deny(ws)
        return
    base = _upstream_base()
    scheme = "wss" if base.startswith("https") else "ws"
    host = base.split("://", 1)[1]
    target = f"{scheme}://{host}{ws.url.path}"
    if ws.url.query:
        target += "?" + ws.url.query
    try:
        import websockets

        async with websockets.connect(target, open_timeout=5) as upstream:
            await ws.accept()
            await _pump(ws, upstream)
    except Exception:  # noqa: BLE001 - 任何一路断了就收场
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass


def _proxy_user_ws(ws: WebSocket) -> dict | None:
    from . import users as _users

    return _users.from_request(dict(ws.cookies))


async def _pump(ws: WebSocket, upstream) -> None:
    """双向搬运，任何一侧断都退出。socket.io 帧是 text/bytes 都有可能。"""

    async def c2u():
        try:
            while True:
                msg = await ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    break
                if "text" in msg and msg["text"] is not None:
                    await upstream.send(msg["text"])
                elif "bytes" in msg and msg["bytes"] is not None:
                    await upstream.send(msg["bytes"])
        except Exception:  # noqa: BLE001
            pass

    async def u2c():
        try:
            async for msg in upstream:
                if isinstance(msg, str):
                    await ws.send_text(msg)
                else:
                    await ws.send_bytes(msg)
        except Exception:  # noqa: BLE001
            pass

    try:
        await asyncio.gather(c2u(), u2c())
    finally:
        try:
            await upstream.close()
        except Exception:  # noqa: BLE001 - 都已经在收场了
            pass


def mount(app) -> None:
    """把 ABS 的路径接到 deck 域名下。HTTP 与 WS 各一条；socket.io 根路径也给条路。"""
    supported = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"}

    @app.api_route("/audiobookshelf/{rest:path}", methods=list(supported))
    async def _abs_rest(request: Request) -> Response:  # pragma: no cover - 部署面才有真网
        return await forward(request)

    @app.api_route("/audiobookshelf", methods=list(supported))
    async def _abs_root(request: Request) -> Response:  # pragma: no cover
        return await forward(request)

    @app.websocket("/audiobookshelf/socket.io/{rest:path}")
    async def _abs_ws_sub(ws: WebSocket) -> None:  # pragma: no cover
        await forward_ws(ws)

    @app.websocket("/socket.io/{rest:path}")
    async def _abs_ws_root(ws: WebSocket) -> None:  # pragma: no cover
        await forward_ws(ws)
