"""Dockge 的代登录与验会话。

实测（recon，容器 `dockge` 的服务端源码 `backend/socket-handlers/main-socket-handler.ts`）：

- Dockge **没有 REST 登录口**（`/api/auth/login` 404），登录走 socket.io：
  ``socket.on("login", async (data, callback)`` —— **第一个参数是对象**
  ``{username, password, token}``，第二个是回调；成功回调
  ``{ok: true, token: "<JWT>"}``。
- 登录成功后前端把 JWT 存进 ``storage()``（remember 决定 localStorage 还是
  sessionStorage），键都是 ``"token"``；重连时 emit ``loginByToken``（token, callback）。

所以服务端代登录要自己说 socket.io 的轮询协议（engine.io v4）：
握手 ``0{...}`` → 连命名空间 ``40`` → 带确认号发事件 ``42<ack>[...]`` →
收确认 ``43<ack>[...]``。用 httpx 就能说，不引入任何新依赖。
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from .base import AuthError, WriteError, make_client

SOCKET_PATH = "/socket.io/"

EIO_PARAMS = {"EIO": "4", "transport": "polling"}
_TXT = {"Content-Type": "text/plain"}


def _packets(text: str) -> list[str]:
    """engine.io v4 轮询的多包分隔符是记录分隔符 ``\\x1e``。"""
    return [p for p in text.split("\x1e") if p]


def _handshake_sid(text: str) -> str:
    for pkt in _packets(text):
        if pkt.startswith("0"):
            hs = json.loads(pkt[1:])
            sid = hs.get("sid", "")
            if sid:
                return sid
    raise WriteError("Dockge socket.io 握手失败（没拿到 sid）")


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 Dockge：说一次 socket.io 的 login，成功返回它的 JWT。"""
    url = getattr(st, "dockge_url", "")
    if not url:
        raise WriteError("未配置 DOCKGE_URL")
    try:
        async with make_client(st, timeout=httpx_timeout_for_socket()) as c:
            # ① 握手，拿 engine.io 的 sid
            r = await c.get(f"{url}{SOCKET_PATH}", params=EIO_PARAMS)
            r.raise_for_status()
            sid = _handshake_sid(r.text)
            q = dict(EIO_PARAMS, sid=sid)
            # ② 连默认命名空间（"40"），排掉服务器的 connect 确认
            await c.post(f"{url}{SOCKET_PATH}", params=q, content="40", headers=_TXT)
            await c.get(f"{url}{SOCKET_PATH}", params=q)
            # ③ emit login（对象形状，见模块注释），带确认号 1 → "421"
            payload = json.dumps(
                ["login", {"username": username, "password": password, "token": ""}],
                ensure_ascii=False,
            )
            await c.post(f"{url}{SOCKET_PATH}", params=q, content=f"421{payload}", headers=_TXT)
            # ④ 轮询等确认 "431[result]"
            for _ in range(2):
                rr = await c.get(f"{url}{SOCKET_PATH}", params=q)
                for pkt in _packets(rr.text):
                    if pkt.startswith("431"):
                        res = (json.loads(pkt[3:]) or [None])[0]
                        if res and res.get("ok"):
                            token = res.get("token") or ""
                            if not token:
                                raise WriteError("Dockge 登录成功但没返回令牌")
                            return {"token": token, "user_id": username, "server_id": ""}
                        if res and res.get("tokenRequired"):
                            raise AuthError("Dockge 这个账号开了两步验证，deck 代不了")
                        if res and res.get("ok") is False:
                            raise AuthError(f"Dockge 用户名或密码不对（{res.get('msg') or '登录失败'}）")
                        if res is None:
                            continue
    except AuthError:
        raise
    except WriteError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Dockge：{type(exc).__name__}: {exc}") from exc
    raise WriteError("Dockge 登录没等到确认（协议没走完）")


def httpx_timeout_for_socket() -> httpx.Timeout:
    """socket.io 轮询一包最多挂 8 秒，整个流程别超过 25 秒。"""
    return httpx.Timeout(8.0, connect=4.0)


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这份 JWT 还认不认：emit loginByToken，确认 ok 即有效。"""
    url = getattr(st, "dockge_url", "")
    if not (url and token):
        return False
    try:
        async with make_client(st) as c:
            r = await c.get(f"{url}{SOCKET_PATH}", params=EIO_PARAMS)
            sid = _handshake_sid(r.text)
            q = dict(EIO_PARAMS, sid=sid)
            await c.post(f"{url}{SOCKET_PATH}", params=q, content="40", headers=_TXT)
            await c.get(f"{url}{SOCKET_PATH}", params=q)
            payload = json.dumps(["loginByToken", token], ensure_ascii=False)
            await c.post(f"{url}{SOCKET_PATH}", params=q, content=f"421{payload}", headers=_TXT)
            for _ in range(2):
                rr = await c.get(f"{url}{SOCKET_PATH}", params=q)
                for pkt in _packets(rr.text):
                    if pkt.startswith("431"):
                        res = (json.loads(pkt[3:]) or [None])[0]
                        return bool(res and res.get("ok"))
    except Exception:  # noqa: BLE001 - 抖动按「未知」处理
        return True
    return False
