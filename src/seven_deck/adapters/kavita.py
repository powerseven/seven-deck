"""Kavita 的代登录与验会话（decisions/0063）。

实测（recon/kavita.md，2026-10-29）：登录是 `POST /api/Account/login`，
请求体 `{username, password}`，成功返回**整个 User 对象**
（token / refreshToken / roles / preferences / ageRestriction …）。
前端把它整包存进 `localStorage["kavita-user"]`（UI/Web 的
`account.service.ts`：`userKey = 'kavita-user'`，`setCurrentUser` 写
`JSON.stringify(getPersistableUser(user))`，只剥 authKeys），
另存 `kavita-lastlogin` = 用户名。刷新令牌到期前前端自己续
（refreshToken 接口），所以 refreshToken 也要一起注入。

验会话：带 Bearer 读 `GET /api/Library`，204 = 有效、401 = 失效
（实测：不带令牌 401，带有效令牌 204）。
"""

from __future__ import annotations

import json
from typing import Any

from .base import AuthError, WriteError, make_client

LOGIN_PATH = "/api/Account/login"
STORAGE_KEY = "kavita-user"

#: 注入 kavita-user 时不该带的东西：token/refreshToken 由帮手页用占位符
#: 现取现写（保证和凭据库里的最新值一致）；authKeys 是长期密钥，客户端也不存。
_DROP_FROM_EXTRA = ("token", "refreshToken", "authKeys")


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 Kavita，返回它的 JWT 与整包用户信息。"""
    url = getattr(st, "kavita_url", "")
    if not url:
        raise WriteError("未配置 KAVITA_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(
                f"{url}{LOGIN_PATH}",
                json={"username": username, "password": password},
            )
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Kavita：{type(exc).__name__}: {exc}") from exc
    if resp.status_code == 401:
        raise AuthError("Kavita 用户名或密码不对")
    if resp.status_code != 200:
        raise WriteError(f"Kavita 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("Kavita 登录响应不是 JSON") from exc
    token = data.get("token") or ""
    if not token:
        raise WriteError("Kavita 登录响应里没有令牌")
    user = {k: v for k, v in data.items() if k not in _DROP_FROM_EXTRA}
    return {
        "token": token,
        "refresh": data.get("refreshToken") or "",
        "user_id": str(data.get("id") or ""),
        "username": data.get("username") or username,
        # 注入时写进 kavita-user 的那包（preferences/roles/id …）
        "extra": json.dumps(user, ensure_ascii=False),
    }


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这个 JWT 还认不认：带它读一次自己的书库，204/200 即有效。"""
    url = getattr(st, "kavita_url", "")
    if not (url and token):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{url}/api/Library",
            headers={"Authorization": f"Bearer {token}"},
        )
    return resp.status_code in (200, 204)
