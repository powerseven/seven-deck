"""MoviePilot 的代登录与验会话（decisions/0016）。

MoviePilot 的登录态存在**浏览器**里，形状是从它自己的前端代码里抄来的
（实测，不是猜的）：

    localStorage["auth"] = {"token": "<JWT>", "remember": true, "originalPath": null}

那个 JWT 由服务端签发：表单 POST `/api/v1/login/access-token`
（`username` + `password`）→ 返回 `access_token`（也带 `user_name` /
`user_id` / `super_user`）。前端把它塞进 Pinia 的 `auth` store，那个 store
开了 `persist`，所以就是 localStorage 里那个键。

注意两点：
- 端点是 `access-token`（**连字符**），前缀是 `/login` 不是 `/user`；
- 开了二次验证的账号会回 401 并带 `X-MFA-Required` 头——那种情况我们
  直接说「要二次验证」，不猜。
"""

from __future__ import annotations

from typing import Any

from .base import AuthError, WriteError, make_client

#: 端点（实测：前缀 /login + 路径 access-token）
TOKEN_PATH = "/api/v1/login/access-token"


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """替成员登录 MoviePilot，返回一份可直接注入浏览器的令牌。"""
    url = getattr(st, "mp_url", "")
    if not url:
        raise WriteError("未配置 MP_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(
                f"{url}{TOKEN_PATH}",
                data={"username": username, "password": password},
            )
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 MoviePilot：{type(exc).__name__}: {exc}") from exc
    if resp.status_code == 401:
        if resp.headers.get("X-MFA-Required"):
            raise AuthError("MoviePilot 这个账号开了二次验证，deck 代不了（请在应用里自己登）")
        raise AuthError("MoviePilot 用户名或密码不对")
    if resp.status_code != 200:
        raise WriteError(f"MoviePilot 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("MoviePilot 登录响应不是 JSON") from exc
    token = data.get("access_token") or ""
    if not token:
        raise WriteError("MoviePilot 登录响应里没有令牌")
    return {
        "token": token,
        "user_id": str(data.get("user_id") or ""),
        "server_id": "",
    }


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这个令牌还认不认：带它读一次当前用户，200 即有效。网络异常上抛。"""
    url = getattr(st, "mp_url", "")
    if not (url and token):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{url}/api/v1/user/current",
            headers={"Authorization": f"Bearer {token}"},
        )
    return resp.status_code == 200
