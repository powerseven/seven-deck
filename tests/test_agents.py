# -*- coding: utf-8 -*-
"""Hermes 网关的 bot 对话（decisions/0023）。

不打真网：SSE 回放网关的真实形状（含 reasoning_content 与 [DONE]）。
验两件事：请求形状对不对（profile 前缀、会话键、Bearer），
以及页面拿到的 SSE 帧能不能拼回原文。
"""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from seven_deck import config
from seven_deck.adapters import hermes_agents
from seven_deck.main import create_app


def _sse(*chunks: dict) -> bytes:
    out = ""
    for c in chunks:
        out += "data: " + json.dumps(c, ensure_ascii=False) + "\n\n"
    return (out + "data: [DONE]\n\n").encode("utf-8")


@pytest.fixture()
def wired(monkeypatch):
    """把网关地址/钥匙/bot 配好（只改内存里的 settings）。"""
    monkeypatch.setattr(config.settings, "hermes_gateway_url", "http://gateway.test:8642")
    monkeypatch.setattr(config.settings, "hermes_api_key", "k-test")
    monkeypatch.setattr(config.settings, "hermes_agents", "")
    monkeypatch.setattr(config.settings, "hermes_agent", "family")
    monkeypatch.setattr(config.settings, "hermes_agent_label", "家庭理财")
    return config.settings


def test_describe_only_when_configured(monkeypatch):
    monkeypatch.setattr(config.settings, "hermes_gateway_url", "")
    monkeypatch.setattr(config.settings, "hermes_api_key", "")
    monkeypatch.setattr(config.settings, "hermes_agent", "")
    monkeypatch.setattr(config.settings, "hermes_agents", "")
    assert hermes_agents.agents() == []
    assert hermes_agents.describe() == {}
    assert hermes_agents.configured() is False


def test_describe_shape(wired):
    assert hermes_agents.describe() == {"key": "family", "label": "家庭理财"}


def test_agents_list_and_allowlist(wired, monkeypatch):
    monkeypatch.setattr(config.settings, "hermes_agents", "family=家庭理财, plato=柏拉图")
    assert hermes_agents.agents() == [
        {"key": "family", "label": "家庭理财"},
        {"key": "plato", "label": "柏拉图"},
    ]
    assert hermes_agents.allowed("plato") is True
    assert hermes_agents.allowed("nope") is False


def test_chat_stream_request_shape_and_content(wired, monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["session"] = request.headers.get("x-hermes-session-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=_sse(
                {"choices": [{"index": 0, "delta": {"role": "assistant"}}]},
                # 思考流不上屏
                {"choices": [{"index": 0, "delta": {"reasoning_content": "想想…"}}]},
                {"choices": [{"index": 0, "delta": {"content": "本月"}}]},
                {"choices": [{"index": 0, "delta": {"content": "还行"}}]},
            ),
        )

    real = httpx.AsyncClient

    def factory(**kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(**kwargs)

    monkeypatch.setattr(hermes_agents.httpx, "AsyncClient", factory)

    async def run():
        return [p async for p in hermes_agents.chat_stream("family", "这个月花超了吗？", "deck:u1:family")]

    pieces = asyncio.run(run())
    assert pieces == ["本月", "还行"]
    assert seen["url"] == "http://gateway.test:8642/p/family/v1/chat/completions"
    assert seen["auth"] == "Bearer k-test"
    assert seen["session"] == "deck:u1:family"
    assert seen["body"]["model"] == "family"
    assert seen["body"]["stream"] is True
    # 展示偏好随请求走：多条数据要出表格（decisions/0023 追加段）
    assert seen["body"]["messages"][0]["role"] == "system"
    assert "Markdown 表格" in seen["body"]["messages"][0]["content"]
    assert seen["body"]["messages"][-1] == {"role": "user", "content": "这个月花超了吗？"}


def test_chat_stream_maps_404_to_agent_error(wired, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="no such profile")

    real = httpx.AsyncClient

    def factory(**kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real(**kwargs)

    monkeypatch.setattr(hermes_agents.httpx, "AsyncClient", factory)

    async def run():
        async for _ in hermes_agents.chat_stream("family", "hi", "deck:u1:family"):
            pass

    with pytest.raises(hermes_agents.AgentError):
        asyncio.run(run())


def test_agents_chat_streams_sse_frames(wired, monkeypatch):
    async def fake_stream(agent: str, text: str, session_key: str):
        assert agent == "family"
        assert text == "这个月花超了吗？"
        assert session_key == "deck:token:family"
        for piece in ("本月", "还行"):
            yield piece

    monkeypatch.setattr(hermes_agents, "chat_stream", fake_stream)
    client = TestClient(create_app(mcp_token="s3cret"))
    r = client.post(
        "/api/agents/chat",
        json={"text": "这个月花超了吗？"},
        headers={"Authorization": "Bearer s3cret"},
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    frames = [line[5:].strip() for line in r.text.splitlines() if line.startswith("data:")]
    got = [json.loads(f) for f in frames]
    assert "".join(x.get("t", "") for x in got) == "本月还行"
    assert got[-1] == {"done": True}


def test_agents_chat_404_when_unconfigured(monkeypatch):
    monkeypatch.setattr(config.settings, "hermes_gateway_url", "")
    client = TestClient(create_app(mcp_token="s3cret"))
    r = client.post(
        "/api/agents/chat",
        json={"text": "hi"},
        headers={"Authorization": "Bearer s3cret"},
    )
    assert r.status_code == 404


def test_agents_chat_rejects_unknown_agent(wired, monkeypatch):
    monkeypatch.setattr(config.settings, "hermes_agents", "family=家庭理财,plato=柏拉图")
    client = TestClient(create_app(mcp_token="s3cret"))
    r = client.post(
        "/api/agents/chat",
        json={"text": "hi", "agent": "root-shell"},
        headers={"Authorization": "Bearer s3cret"},
    )
    assert r.status_code == 400


def test_agents_chat_routes_to_selected_agent(wired, monkeypatch):
    monkeypatch.setattr(config.settings, "hermes_agents", "family=家庭理财,plato=柏拉图")
    seen: dict = {}

    async def fake_stream(agent: str, text: str, session_key: str):
        seen.update(agent=agent, key=session_key)
        yield "好"

    monkeypatch.setattr(hermes_agents, "chat_stream", fake_stream)
    client = TestClient(create_app(mcp_token="s3cret"))
    r = client.post(
        "/api/agents/chat",
        json={"text": "你好", "agent": "plato"},
        headers={"Authorization": "Bearer s3cret"},
    )
    assert r.status_code == 200
    assert seen == {"agent": "plato", "key": "deck:token:plato"}
