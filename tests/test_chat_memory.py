"""对话记忆（decisions/0033）：追问能接上，按人隔离，能清空。"""

from __future__ import annotations

import asyncio

from seven_deck import ask as ask_mod
from seven_deck import chatlog


def test_recent_and_cap():
    for i in range(60):
        chatlog.append("七七", "user", f"q{i}")
        chatlog.append("七七", "assistant", f"a{i}")
    rows = chatlog.recent("七七", limit=100)
    assert len(rows) == 40  # MAX_ROWS
    assert rows[-1] == {"role": "assistant", "content": "a59"}


def test_per_user_isolation():
    chatlog.append("七七", "user", "我喜欢悬疑")
    chatlog.append("kiwi", "user", "我喜欢纪录片")
    assert chatlog.recent("七七")[0]["content"] == "我喜欢悬疑"
    assert chatlog.recent("kiwi")[0]["content"] == "我喜欢纪录片"


def test_clear():
    chatlog.append("七七", "user", "hi")
    assert chatlog.clear("七七") is True
    assert chatlog.recent("七七") == []
    assert chatlog.clear("七七") is False


def test_llm_sees_history(monkeypatch):
    chatlog.append("七七", "user", "我最喜欢的颜色是绿色")
    chatlog.append("七七", "assistant", "记住了，绿色。")

    seen: list[list[dict]] = []

    async def fake_chat(messages, tools=None, timeout=90.0):
        seen.append(messages)
        return {"choices": [{"message": {"role": "assistant", "content": "绿色。"}}]}

    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)
    monkeypatch.setattr(ask_mod, "build_mcp_server", lambda: _NoTools())

    asyncio.run(ask_mod.ask_llm("我最喜欢什么颜色？", user_name="七七"))
    first = seen[0]
    assert first[0]["role"] == "system"
    assert first[1:3] == [
        {"role": "user", "content": "我最喜欢的颜色是绿色"},
        {"role": "assistant", "content": "记住了，绿色。"},
    ]
    assert first[-1]["role"] == "user"


def test_llm_does_not_see_other_user_history(monkeypatch):
    chatlog.append("七七", "user", "秘密")

    seen: list[list[dict]] = []

    async def fake_chat(messages, tools=None, timeout=90.0):
        seen.append(messages)
        return {"choices": [{"message": {"role": "assistant", "content": "嗯"}}]}

    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)
    monkeypatch.setattr(ask_mod, "build_mcp_server", lambda: _NoTools())

    asyncio.run(ask_mod.ask_llm("在吗", user_name="kiwi"))
    assert all(m.get("content") != "秘密" for m in seen[0])


def test_reset_topic_clears_memory():
    chatlog.append("七七", "user", "旧话题")
    out = asyncio.run(ask_mod.ask_rules("新话题", user_name="七七"))
    assert "不记着了" in out["reply"]
    assert chatlog.recent("七七") == []


def test_ask_remembers_rule_answers():
    asyncio.run(ask_mod.ask("我的提醒", user_name="七七"))
    rows = chatlog.recent("七七")
    assert rows[0]["role"] == "user" and rows[0]["content"] == "我的提醒"
    assert rows[1]["role"] == "assistant" and "提醒" in rows[1]["content"]


class _NoTools:
    async def list_tools(self):
        return []

    async def call_tool(self, name, args):  # pragma: no cover - 这个用例不该调工具
        raise AssertionError("unexpected tool call")
