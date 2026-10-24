"""长期偏好交给默认 agent（decisions/0034）。

deck 不自己再建一套长期记忆：默认 bot 自己有 memories/（USER.md / MEMORY.md），
deck 只负责把话转过去、把答案带回来。
"""

from __future__ import annotations

import asyncio

from seven_deck import ask as ask_mod
from seven_deck import config
from seven_deck.adapters import hermes_agents


def test_no_default_agent_is_explained(monkeypatch):
    monkeypatch.setattr(config.settings, "default_agent", "")
    out = asyncio.run(ask_mod.ask_rules("记住 我不吃香菜", user_name="七七"))
    assert "DEFAULT_AGENT" in out["reply"]
    assert out["pending"] is None


def test_remember_forwards_to_agent(monkeypatch):
    seen: dict = {}

    async def fake_once(agent, text, session_key):
        seen.update(agent=agent, text=text, key=session_key)
        return "已写入 USER.md。"

    monkeypatch.setattr(config.settings, "default_agent", "plato")
    monkeypatch.setattr(hermes_agents, "allowed", lambda a: a == "plato")
    monkeypatch.setattr(hermes_agents, "chat_once", fake_once)

    out = asyncio.run(ask_mod.ask_rules("记住：我不吃香菜", user_name="七七"))
    assert seen["agent"] == "plato"
    assert seen["key"] == "deck:七七:memory"
    assert "七七" in seen["text"] and "不吃香菜" in seen["text"]
    assert "记下了" in out["reply"]


def test_preferences_asks_agent(monkeypatch):
    async def fake_once(agent, text, session_key):
        assert "只列成员「七七」" in text
        return "· 不吃香菜"

    monkeypatch.setattr(config.settings, "default_agent", "plato")
    monkeypatch.setattr(hermes_agents, "allowed", lambda a: True)
    monkeypatch.setattr(hermes_agents, "chat_once", fake_once)

    out = asyncio.run(ask_mod.ask_rules("我的偏好", user_name="七七"))
    assert "不吃香菜" in out["reply"]


def test_agent_failure_does_not_break_page(monkeypatch):
    async def boom(agent, text, session_key):
        raise hermes_agents.AgentError("网关不认这把钥匙")

    monkeypatch.setattr(config.settings, "default_agent", "plato")
    monkeypatch.setattr(hermes_agents, "allowed", lambda a: True)
    monkeypatch.setattr(hermes_agents, "chat_once", boom)

    out = asyncio.run(ask_mod.ask_rules("记住 我不吃香菜", user_name="七七"))
    assert out["ok"] is True
    assert "记忆先放不下" in out["reply"]
