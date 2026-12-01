"""Lucky 的代登录与验会话。

实测（recon，浏览器里挂钩子看 `lucky_Login-*.js` 真实发出的请求）：
登录是 ``POST /api/login``，请求体是**大写字段**：

    {"Account": "…", "Password": "…", "TwoFA": ""}

（写成小写 username/password 的话，Lucky 服务端把账号当成空，一律回
“IncorrectAccountOrPassword”——0017 那轮就说不对口令的原因在这。）
成功回 ``{"ret": 0, "token": "<JWT>"}``；前端存进 storage 包装（键 "token"，
实际落在 localStorage["lucky"] 里）。后续请求带请求头 ``Lucky-Admin-Token``。
开了两步验证需要另发一次性码——那种情况直接说清楚。
"""

from __future__ import annotations

from typing import Any

from .base import AuthError, WriteError, make_client

LOGIN_PATH = "/api/login"
CHECK_HEADER = "Lucky-Admin-Token"


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 Lucky，返回它的令牌。"""
    url = getattr(st, "lucky_url", "")
    if not url:
        raise WriteError("未配置 LUCKY_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(
                f"{url}{LOGIN_PATH}",
                json={"Account": username, "Password": password, "TwoFA": ""},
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
        raise AuthError(f"Lucky 拒绝了这次登录：{msg or '账号或密码不对'}")
    token = data.get("token") or ""
    if not token:
        raise WriteError("Lucky 登录响应里没有令牌")
    return {"token": token, "user_id": username, "server_id": ""}


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这个令牌还认不认：带 Lucky-Admin-Token 头读一次配置，200 即有效。"""
    url = getattr(st, "lucky_url", "")
    if not (url and token):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{url}/api/baseconfigure",
            headers={CHECK_HEADER: token},
        )
    return resp.status_code == 200
