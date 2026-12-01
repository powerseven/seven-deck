"""Octop 的代登录与验会话。

实测（recon，浏览器里挂钩子 + 拨号）：
- 登录是 ``POST /api/auth/login``，请求体 ``{username,password}``
  （滑块验证通过时多一个 ``captcha_token``）；
- 回包 ``{"access_token": "…"}``；前端存 ``localStorage["auth_token"]``，
  后续请求带 ``X-Octop-Access-Token`` 头。
- 注意：Octop 开了**滑块验证码**（``/api/auth/captcha`` 回
  ``{"provider":"slider"}``）。哑凭据实测：带不带 captcha_token 都回
  AUTH_FAILED——说明服务端校验的顺序在密码之后；如果真机代登录被
  验证码拦下，会得到下面的 CAPTCHA 提示（这时只能浏览器里自己登）。
"""

from __future__ import annotations

from typing import Any

import httpx

from .base import AuthError, WriteError, make_client

LOGIN_PATH = "/api/auth/login"


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 Octop，返回它的 access_token。"""
    url = getattr(st, "octop_url", "")
    if not url:
        raise WriteError("未配置 OCTOP_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(f"{url}{LOGIN_PATH}", json={"username": username, "password": password})
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Octop：{type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        code = ""
        msg = ""
        try:
            err = resp.json().get("error") or {}
            code = str(err.get("code") or "")
            msg = str(err.get("message") or "")
        except Exception:  # noqa: BLE001
            pass
        if "CAPTCHA" in code.upper():
            raise AuthError("Octop 这次要滑块验证码，deck 代不了；请在 Octop 自己的页面登一次后重试")
        if resp.status_code == 401:
            raise AuthError(f"Octop 账号或密码不对（{code or 'AUTH'}）")
        raise WriteError(f"Octop 登录返回 HTTP {resp.status_code}（{code or msg or '未知'}）")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("Octop 登录响应不是 JSON") from exc
    token = data.get("access_token") or data.get("token") or ""
    if not token:
        raise WriteError("Octop 登录响应里没有令牌")
    return {"token": token, "user_id": username, "server_id": ""}


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这个令牌还认不认：带 X-Octop-Access-Token 头读一次状态。"""
    url = getattr(st, "octop_url", "")
    if not (url and token):
        return False
    try:
        async with make_client(st) as client:
            resp = await client.get(
                f"{url}/api/auth/status",
                headers={"X-Octop-Access-Token": token},
            )
    except Exception:  # noqa: BLE001 - 抖动按「未知」处理
        return True
    return resp.status_code == 200
