"""Octop 专家对话（decisions/0036）：登录、列专家、WS 帧解析、会话线程。"""

from __future__ import annotations

import asyncio
import json

import pytest

from seven_deck import config
from seven_deck.adapters import octop_chat


@pytest.fixture(autouse=True)
def wired(monkeypatch):
    monkeypatch.setattr(config.settings, "octop_url", "http://octop.local:8088")
    monkeypatch.setattr(config.settings, "octop_user", "deck")
    monkeypatch.setattr(config.settings, "octop_password", "pw")
    octop_chat._token.update(value="", exp=0.0)
    octop_chat._threads.clear()
    yield


def test_agents_mapping(monkeypatch):
    async def fake_login():
        return "tk"

    async def fake_fetch(token):
        assert token == "tk"
        return [{"agent_id": "BBFZTK", "name": "Deck 助手"}]

    monkeypatch.setattr(octop_chat, "_login", fake_login)
    monkeypatch.setattr(octop_chat, "_fetch_agents", fake_fetch)

    rows = asyncio.run(octop_chat.agents())
    assert rows == [{"key": "octop:BBFZTK", "label": "Octop · Deck 助手"}]
    assert asyncio.run(octop_chat.allowed("octop:BBFZTK")) is True
    assert asyncio.run(octop_chat.allowed("octop:NOPE")) is False
    assert asyncio.run(octop_chat.allowed("family")) is False


def test_agents_swallow_errors(monkeypatch):
    async def boom():
        raise octop_chat.OctopError("down")

    monkeypatch.setattr(octop_chat, "_login", boom)
    assert asyncio.run(octop_chat.agents()) == []


def test_chat_stream_parses_tokens_and_keeps_thread(monkeypatch):
    sent: list[dict] = []
    urls: list[str] = []

    class FakeWS:
        def __init__(self, frames):
            self.frames = list(frames)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def send(self, raw):
            sent.append(json.loads(raw))

        async def recv(self):
            return self.frames.pop(0)

    def connect(frames):
        def _c(url):
            urls.append(url)
            return FakeWS(frames)

        return _c

    async def fake_login():
        return "tk"

    monkeypatch.setattr(octop_chat, "_login", fake_login)

    frames = [
        json.dumps({"type": "turn.started", "thread_id": "thr_1"}),
        json.dumps({"type": "token", "content": "你"}),
        json.dumps({"type": "token", "content": "好"}),
        json.dumps({"type": "done", "thread_id": "thr_1"}),
    ]
    monkeypatch.setattr(octop_chat, "_connect", connect(frames))

    async def run():
        return [p async for p in octop_chat.chat_stream("octop:BBFZTK", "你好", "deck:u1:octop:BBFZTK")]

    assert asyncio.run(run()) == ["你", "好"]
    assert urls and "ws://octop.local:8088/api/agents/BBFZTK/chat/ws?token=tk" == urls[0]
    assert sent[0] == {"type": "user_turn", "text": "你好"}
    assert octop_chat._threads["deck:u1:octop:BBFZTK"] == "thr_1"

    # 第二轮要带上 thread_id
    sent.clear()
    monkeypatch.setattr(
        octop_chat,
        "_connect",
        connect([json.dumps({"type": "token", "content": "嗯"}), json.dumps({"type": "done"})]),
    )
    asyncio.run(run())
    assert sent[0]["thread_id"] == "thr_1"


def test_error_frame_raises(monkeypatch):
    class FakeWS:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def send(self, raw):
            pass

        async def recv(self):
            return json.dumps({"type": "error", "message": "agent crashed"})

    async def fake_login():
        return "tk"

    monkeypatch.setattr(octop_chat, "_login", fake_login)
    monkeypatch.setattr(octop_chat, "_connect", lambda url: FakeWS())

    async def run():
        return [p async for p in octop_chat.chat_stream("octop:X", "hi", "k")]

    with pytest.raises(octop_chat.OctopError, match="agent crashed"):
        asyncio.run(run())
