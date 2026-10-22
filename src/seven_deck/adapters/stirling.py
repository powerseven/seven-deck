"""Stirling PDF 的代登录与验会话。

实测（recon，前端 `assets/index-*.js`）：登录是
`POST /api/v1/auth/login`，请求体 `{username, password, mfaCode}`，
返回 `{"session": {"access_token": "..."}}`；前端把它存进
`localStorage["stirling_jwt"]`。

注意：**username 填的是账号的邮箱**（前端传的是 e.email）。
"""

from __future__ import annotations

from typing import Any

from .base import AuthError, WriteError, make_client

LOGIN_PATH = "/api/v1/auth/login"
STORAGE_KEY = "stirling_jwt"


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 Stirling PDF，返回它的 JWT。"""
    url = getattr(st, "pdf_url", "")
    if not url:
        raise WriteError("未配置 PDF_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(
                f"{url}{LOGIN_PATH}",
                json={"username": username, "password": password, "mfaCode": ""},
            )
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Stirling PDF：{type(exc).__name__}: {exc}") from exc
    if resp.status_code == 401:
        raise AuthError("Stirling PDF 用户名（邮箱）或密码不对")
    if resp.status_code != 200:
        raise WriteError(f"Stirling PDF 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("Stirling PDF 登录响应不是 JSON") from exc
    token = ((data.get("session") or {}).get("access_token")) or data.get("access_token") or ""
    if not token:
        raise WriteError("Stirling PDF 登录响应里没有令牌")
    return {"token": token, "user_id": username, "server_id": ""}


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这个 JWT 还认不认：带它读一次自己，200 即有效。"""
    url = getattr(st, "pdf_url", "")
    if not (url and token):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{url}/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
    return resp.status_code == 200
