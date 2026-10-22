"""Lucky 的代登录与验会话。

实测（recon，前端 `static/js/lucky_Login-*.js`）：登录是
`POST /api/login`，请求体 `{username, password, token: "", type: "", twoFA: ""}`，
成功回 `{"ret": 0, "token": "<JWT>"}`；前端把它存进 `localStorage["lucky"]`
这个 JSON 里的 `token` 字段（前端有个 storage 包装，键都塞在 "lucky" 下）。

开了两步验证（2FA）时返回 ret=13，需要额外的一次性码——那种情况直接说清楚。
"""

from __future__ import annotations

from typing import Any

from .base import AuthError, WriteError, make_client

LOGIN_PATH = "/api/login"


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 Lucky，返回它的令牌。"""
    url = getattr(st, "lucky_url", "")
    if not url:
        raise WriteError("未配置 LUCKY_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(
                f"{url}{LOGIN_PATH}",
                json={"username": username, "password": password, "token": "", "type": "", "twoFA": ""},
            )
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Lucky：{type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise WriteError(f"Lucky 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("Lucky 登录响应不是 JSON") from exc
    ret = data.get("ret")
    msg = str(data.get("msg") or "")
    if ret == 13:
        raise AuthError("Lucky 这个账号开了两步验证，deck 代不了（请在应用里自己登）")
    if ret != 0:
        raise AuthError(f"Lucky 拒绝了这次登录：{msg or '用户名或密码不对'}")
    token = data.get("token") or ""
    if not token:
        raise WriteError("Lucky 登录响应里没有令牌")
    return {"token": token, "user_id": username, "server_id": ""}


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这个令牌还认不认：带它读一次版本信息，200 即有效。"""
    url = getattr(st, "lucky_url", "")
    if not (url and token):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{url}/version",
            headers={"Authorization": f"Bearer {token}"},
        )
    return resp.status_code == 200
