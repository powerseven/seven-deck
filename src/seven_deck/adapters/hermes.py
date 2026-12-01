"""Hermes 的代登录与验会话。

实测（recon，浏览器挂钩子 + 前端 chunk `auth-*.js`）：
- 登录是 ``POST /api/auth/login``，请求体 ``{username, password}``；
- 通不过回 401 ``{"error":"Invalid username or password"}``；
- 成功回 ``{token, userId, theme}``（前端在登录页 ``Q(a.token)`` 收下）；
- 令牌存 ``localStorage["hermes_api_key"]``，后续请求
  ``Authorization: Bearer <token>``；界面落到 ``/hermes/chat``。
"""

from __future__ import annotations

from typing import Any

import httpx

from .base import AuthError, WriteError, make_client

LOGIN_PATH = "/api/auth/login"


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 Hermes，返回它的令牌。"""
    url = getattr(st, "hermes_url", "")
    if not url:
        raise WriteError("未配置 HERMES_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(f"{url}{LOGIN_PATH}", json={"username": username, "password": password})
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Hermes：{type(exc).__name__}: {exc}") from exc
    if resp.status_code in (429, 503):
        raise AuthError("Hermes 限流中（次数过多了），稍后再试")
    if resp.status_code == 401:
        raise AuthError("Hermes 用户名或密码不对")
    if resp.status_code != 200:
        raise WriteError(f"Hermes 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("Hermes 登录响应不是 JSON") from exc
    token = data.get("token") or ""
    if not token:
        raise WriteError("Hermes 登录响应里没有令牌")
    return {"token": token, "user_id": str(data.get("userId") or username), "server_id": ""}


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这个令牌还认不认：带 Bearer 读一次自己。"""
    url = getattr(st, "hermes_url", "")
    if not (url and token):
        return False
    try:
        async with make_client(st) as client:
            resp = await client.get(
                f"{url}/api/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
    except Exception:  # noqa: BLE001 - 抖动按「未知」处理
        return True
    return resp.status_code == 200
