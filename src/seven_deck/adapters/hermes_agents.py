"""Hermes 网关上的 bot 对话（decisions/0023）。

网页这边不经过 webui 的登录态，直接用网关自己的 OpenAI 兼容服务：

- ``POST /p/<profile>/v1/chat/completions``，``Authorization: Bearer <API_SERVER_KEY>``；
- ``X-Hermes-Session-Key`` 把会话分桶——飞书那条链路有它自己的键，网页这边
  用 ``deck:<用户>:<bot>``，两边历史不串（实测：同一键第二句能答出第一句说过的数字）；
- ``stream: true`` 回 SSE，增量在 ``choices[0].delta.content``；
  ``reasoning_content`` 是思考流，不上屏。

网关没有「列出有哪些 profile」的接口（只有 ``/p/<名字>`` 路由本身），
所以 bot 清单只来自配置：``HERMES_AGENT`` / ``HERMES_AGENT_LABEL``。
密钥只在服务端使用，绝不随页面下发。
"""

from __future__ import annotations

import json
from typing import AsyncIterator
from urllib.parse import quote

import httpx

from ..config import settings
from .base import make_client

#: 给 bot 的展示偏好（decisions/0023）。实测网关会把客户端 system 消息一起算进去：
#: 不加时 bot 习惯写散文，加了之后「多个数据项」会自己用表格。不能编数据凑格式。
_STYLE_HINT = (
    "回答里有多个数据项（两个以上、可比）时，用 Markdown 表格呈现，表头写清单位；"
    "单条结论直接说。不要为了凑格式编造数据。"
    "用户想「打开某个网站」时：你的运行环境没有浏览器，永远不要说装 Chromium；"
    "给这条格式的启动页链接，点了就是倒数 10 秒自动打开目标站："
    "https://deck.tinyseven.cc:7777/go?url=<URL编码的网址>&name=<站名>"
)

#: 网关冷启动要加载系统提示与工具，首包可能十几秒；读超时给足，写/连不拖
_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=30.0, pool=10.0)


class AgentError(RuntimeError):
    """网关没配好，或 bot 回了个错。页面只显示一句话，不摊细节。"""


def configured() -> bool:
    return bool(agents())


def agents() -> list[dict[str, str]]:
    """可用的 bot 清单（decisions/0024）。

    ``HERMES_AGENTS=family=家庭理财,plato=柏拉图``；没配这个就退回旧的两个
    单值（``HERMES_AGENT``/``HERMES_AGENT_LABEL``），保证老 .env 不改也能跑。
    网关没有「列 profile」的接口，所以清单只能来自配置。
    """
    if not (settings.hermes_gateway_url and settings.hermes_api_key):
        return []
    out: list[dict[str, str]] = []
    for part in (settings.hermes_agents or "").split(","):
        part = part.strip()
        if not part:
            continue
        key, _, label = part.partition("=")
        key = key.strip()
        if key:
            out.append({"key": key, "label": label.strip() or key})
    if not out and settings.hermes_agent:
        agent = settings.hermes_agent
        out.append({"key": agent, "label": settings.hermes_agent_label or agent})
    return out


def describe() -> dict[str, str]:
    """兼容旧调用：第一个 bot（单值时代的形状）。"""
    found = agents()
    return found[0] if found else {}


def allowed(agent: str) -> bool:
    """只放行配置里列出的 profile——别让页面拿任意名字去戳网关。"""
    return any(a["key"] == agent for a in agents())


async def chat_once(agent: str, text: str, session_key: str) -> str:
    """收完整段回答（内部仍走流式，只是不在中途吐给页面）。"""
    parts: list[str] = []
    async for piece in chat_stream(agent, text, session_key):
        parts.append(piece)
    return "".join(parts).strip()


async def chat_stream(agent: str, text: str, session_key: str) -> AsyncIterator[str]:
    """按块吐回复文本。调用方负责把块转成 SSE 给浏览器。"""
    if not configured():
        raise AgentError("Hermes 网关还没配好")
    if not allowed(agent):
        raise AgentError(f"没有名为 {agent} 的 bot")
    url = f"{settings.hermes_gateway_url}/p/{quote(agent)}/v1/chat/completions"
    payload = {
        "model": agent,
        "messages": [
            {"role": "system", "content": _STYLE_HINT},
            {"role": "user", "content": text},
        ],
        "stream": True,
    }
    headers = {
        "Authorization": f"Bearer {settings.hermes_api_key}",
        # 会话隔离：同一用户 + 同一 bot 连续对话；与飞书互不影响
        "X-Hermes-Session-Key": session_key,
        "Accept": "text/event-stream",
    }
    async with make_client(settings, timeout=_TIMEOUT, follow_redirects=False) as client:
        async with client.stream("POST", url, json=payload, headers=headers) as resp:
            if resp.status_code == 401:
                raise AgentError("网关不认这把钥匙（HERMES_API_KEY）")
            if resp.status_code == 404:
                raise AgentError(f"网关没有名为 {agent} 的 bot")
            if resp.status_code != 200:
                body = (await resp.aread()).decode("utf-8", "replace")[:200]
                raise AgentError(f"网关返回 HTTP {resp.status_code}：{body}")
            async for raw in resp.aiter_lines():
                line = raw.strip()
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                choices = obj.get("choices") or []
                if not choices:
                    continue
                piece = (choices[0].get("delta") or {}).get("content")
                if piece:
                    yield piece
