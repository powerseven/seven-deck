"""WeKnora 的代登录与验会话。

实测（recon，拨号 + 前端 chunk）：
- 登录是 ``POST /api/v1/auth/login``，请求体 ``{email, password}``；
- 哑凭据回 401 ``{"success":false,"message":"Invalid email or password","memberships":null}``；
- 成功回 ``{success:true, token:"<jwt>", refresh_token, user}``
  （前端登录视窗按 ``b.user && b.token`` 收下，用户名其实是邮箱）；
- 前端存 ``localStorage["weknora_token"]``（刷新令牌在 ``weknora_refresh_token``）。
"""

from __future__ import annotations

from typing import Any

import httpx

from .base import AuthError, WriteError, make_client

LOGIN_PATH = "/api/v1/auth/login"


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 WeKnora（登录名是邮箱），返回它的令牌与刷新令牌。"""
    url = getattr(st, "weknora_url", "")
    if not url:
        raise WriteError("未配置 WEKNORA_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(f"{url}{LOGIN_PATH}", json={"email": username, "password": password})
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 WeKnora：{type(exc).__name__}: {exc}") from exc
    if resp.status_code in (400, 401):
        # 400 是字段校验（登录名必须是邮箱）；401 是真凭据错了
        if resp.status_code == 400:
            raise AuthError("WeKnora 的登录名必须是**邮箱**，请填邮箱再试")
        raise AuthError("WeKnora 的邮箱或密码不对（登录名填邮箱）")
    if resp.status_code != 200:
        raise WriteError(f"WeKnora 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("WeKnora 登录响应不是 JSON") from exc
    if not data.get("success", True):
        raise AuthError(f"WeKnora 拒绝了这次登录：{data.get('message') or '登录失败'}")
    token = (data.get("token") or "").removeprefix("Bearer ").strip()
    if not token:
        raise WriteError("WeKnora 登录响应里没有令牌")
    refresh = data.get("refresh_token") or ""
    user = data.get("user") or {}
    return {"token": token, "user_id": user.get("id") or username, "server_id": "", "refresh": refresh}


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这份 JWT 还认不认：带它读一次自己（refreshFromAuthMe 走的同一条路）。"""
    url = getattr(st, "weknora_url", "")
    if not (url and token):
        return False
    try:
        async with make_client(st) as client:
            resp = await client.get(
                f"{url}/api/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
    except Exception:  # noqa: BLE001 - 抖动按「未知」处理
        return True
    return resp.status_code == 200
