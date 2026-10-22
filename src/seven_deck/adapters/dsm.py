"""DSM 系应用（File Station 等）的代登录与验会话。

实测（recon）：DSM 的应用各走各的端口（File Station → 7071，纯 HTTP；
DSM 的 API 口 → 5001，HTTPS）。登录是 SYNO 的老接口：

    GET /webapi/entry.cgi?api=SYNO.API.Auth&version=7&method=login
        &account=…&passwd=…&session=FileStation&format=sid

成功返回 `{"data": {"sid": …, "device_id": …}}`。

**但**：拿到的 sid 直接调 FileStation 的 API 会报 102/103（会话对不上），
所以免登录走「浏览器侧登录」那一条路（见 sso.py 里的 `browser_login`）：
让浏览器自己在本域调一次 `format=cookie` 的登录，浏览器就把 sid/did 收下了。

这里的 `authenticate` 只用来**验账号口令对不对**（登录成功即算对）。
"""

from __future__ import annotations

from typing import Any

from .base import AuthError, WriteError, make_client

#: DSM 各应用对应的端口（File Station 7071；其它应用在 services.yaml 的 Lucky 规则里）
DEFAULT_PORTS = {"filestation": 7071}


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """验一下 DSM 的账号口令（顺带拿到 sid，用不上但能证明口令对）。"""
    base = getattr(st, "dsm_url", "")
    if not base:
        raise WriteError("未配置 DSM_URL")
    try:
        async with make_client(st) as client:
            resp = await client.get(
                f"{base}/webapi/entry.cgi",
                params={
                    "api": "SYNO.API.Auth",
                    "version": "7",
                    "method": "login",
                    "account": username,
                    "passwd": password,
                    "session": "FileStation",
                    "format": "sid",
                },
            )
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 DSM：{type(exc).__name__}: {exc}") from exc
    if resp.status_code != 200:
        raise WriteError(f"DSM 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("DSM 登录响应不是 JSON") from exc
    if not data.get("success", False):
        code = ((data.get("error") or {}).get("code"))
        if code == 101:
            raise AuthError("DSM 用户名或密码不对")
        raise AuthError(f"DSM 拒绝了这次登录（错误码 {code}）")
    sid = (data.get("data") or {}).get("sid") or ""
    return {"token": sid, "user_id": username, "server_id": ""}


async def check_session(st: object, token: str, user_id: str = "") -> bool:
    """这份 sid 还活着吗：带它列一次会话目录。"""
    base = getattr(st, "dsm_url", "")
    if not (base and token):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{base}/webapi/entry.cgi",
            params={"api": "SYNO.API.Auth", "version": "7", "method": "list"},
            cookies={"sid": token},
        )
    try:
        return bool(resp.json().get("success"))
    except Exception:  # noqa: BLE001
        return False
