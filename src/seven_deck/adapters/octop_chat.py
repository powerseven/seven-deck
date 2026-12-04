"""Octop 专家对话（decisions/0036）。

Octop 和 Hermes 不是一个协议：

- 登录：`POST /api/auth/login` → JWT（`access_token` + `expires_in`）；
- 列专家：`GET /api/agents`（普通用户看到自己的 + 共享的）；
- 对话：**WebSocket** `/api/agents/{id}/chat/ws?token=…`，
  发 `{"type":"user_turn","text":…}`，正文在 `{"type":"token","content":…}`，
  `{"type":"done"}` 结束并带回 `thread_id`。

deck 用的是一个**专用账号**（`OCTOP_USER`，普通角色）和它自己名下的专家，
不是管理员账号——所以它改不了 Octop 的用户和别人的专家。
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, AsyncIterator
from urllib.parse import quote

import httpx
import websockets

from ..config import settings
from .base import make_client

#: 登录令牌缓存（Octop 的 token 有 TTL，提前 60 秒换新的）
_token: dict[str, Any] = {"value": "", "exp": 0.0}
#: 会话键 → thread_id：同一个人的同一段对话接着聊
_threads: dict[str, str] = {}


class OctopError(RuntimeError):
    """Octop 侧失败（登录、协议或专家报错）。"""


def configured() -> bool:
    return bool(settings.octop_url and settings.octop_user and settings.octop_password)


def _ws_base() -> str:
    base = settings.octop_url.rstrip("/")
    if base.startswith("https://"):
        return "wss://" + base[len("https://"):]
    if base.startswith("http://"):
        return "ws://" + base[len("http://"):]
    return "ws://" + base


async def _login() -> str:
    now = time.time()
    if _token["value"] and float(_token["exp"]) > now:
        return str(_token["value"])
    async with make_client(settings, timeout=10.0, follow_redirects=False) as client:
        resp = await client.post(
            f"{settings.octop_url}/api/auth/login",
            json={"username": settings.octop_user, "password": settings.octop_password},
        )
    if resp.status_code != 200:
        raise OctopError(f"Octop 登录失败（{resp.status_code}）")
    data = resp.json()
    ttl = int(data.get("expires_in") or 3600)
    _token["value"] = data.get("access_token") or ""
    _token["exp"] = now + max(60, ttl - 60)
    if not _token["value"]:
        raise OctopError("Octop 没回令牌")
    return str(_token["value"])


async def _fetch_agents(token: str) -> list[dict[str, Any]]:
    async with make_client(settings, timeout=10.0, follow_redirects=False) as client:
        resp = await client.get(
            f"{settings.octop_url}/api/agents",
            headers={"Authorization": f"Bearer {token}"},
        )
    if resp.status_code != 200:
        raise OctopError(f"Octop 列专家失败（{resp.status_code}）")
    rows = resp.json()
    return rows if isinstance(rows, list) else []


async def agents() -> list[dict[str, str]]:
    """给页面「问谁」下拉用。失败就当没有，不影响 Hermes 那几项。"""
    if not configured():
        return []
    try:
        rows = await _fetch_agents(await _login())
    except Exception:  # noqa: BLE001 - 一个服务挂了不能拖垮整页
        return []
    out: list[dict[str, str]] = []
    for row in rows:
        aid = str(row.get("agent_id") or "")
        if aid:
            out.append({"key": f"octop:{aid}", "label": f"Octop · {row.get('name') or aid}"})
    return out


async def allowed(key: str) -> bool:
    """只放行「当前账号看得见的专家」。"""
    if not configured() or not key.startswith("octop:"):
        return False
    return any(a["key"] == key for a in await agents())


def _connect(url: str):
    """单独包一层，方便测试替换（真实实现就是 websockets.connect）。"""
    return websockets.connect(url, max_size=8_000_000, open_timeout=15.0, ping_interval=20.0)


async def chat_stream(key: str, text: str, session_key: str) -> AsyncIterator[str]:
    """把 Octop 的 token 帧转成一个纯文本流。"""
    if not configured():
        raise OctopError("Octop 还没配好")
    agent_id = key.split(":", 1)[1] if ":" in key else key
    token = await _login()
    url = f"{_ws_base()}/api/agents/{quote(agent_id)}/chat/ws?token={quote(token)}"
    payload: dict[str, Any] = {"type": "user_turn", "text": text}
    thread_id = _threads.get(session_key)
    if thread_id:
        payload["thread_id"] = thread_id

    try:
        async with _connect(url) as ws:
            await ws.send(json.dumps(payload))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=300))
                kind = msg.get("type")
                if kind == "token":
                    piece = msg.get("content") or ""
                    if piece:
                        yield str(piece)
                elif kind == "error":
                    raise OctopError(str(msg.get("message") or "Octop 报错"))
                elif kind == "done":
                    tid = str(msg.get("thread_id") or "")
                    if tid:
                        _threads[session_key] = tid
                    return
    except OctopError:
        raise
    except asyncio.TimeoutError as exc:
        raise OctopError("Octop 超过 5 分钟没回话") from exc
    except Exception as exc:  # noqa: BLE001 - 连接/协议错误统一成一句人话
        raise OctopError(f"连不上 Octop（{type(exc).__name__}）") from exc
