"""开放问题交给 agent（decisions/0037）：可切换、失败能退回。"""

from __future__ import annotations

import asyncio

from seven_deck import ask as ask_mod
from seven_deck import config
from seven_deck.adapters import octop_chat


def _feed(monkeypatch, agent="octop:BBFZTK"):
    monkeypatch.setattr(config.settings, "ask_agent", agent)


def test_unknown_goes_to_agent(monkeypatch):
    _feed(monkeypatch)
    seen: dict = {}

    async def fake_stream(key, text, session_key):
        seen.update(key=key, text=text, session=session_key)
        yield "这是"
        yield " agent 的答案。"

    monkeypatch.setattr(octop_chat, "chat_stream", fake_stream)
    out = asyncio.run(ask_mod.ask("帮我分析一下这周该看什么", user_name="七七"))
    assert out["reply"] == "这是 agent 的答案。"
    assert out["via"] == "octop:BBFZTK"
    assert seen["session"] == "deck:七七:octop:BBFZTK"


def test_agent_failure_falls_back_to_llm(monkeypatch):
    _feed(monkeypatch)

    async def boom(key, text, session_key):
        raise octop_chat.OctopError("down")
        yield  # pragma: no cover

    async def fake_chat(messages, tools=None, timeout=90.0):
        return {"choices": [{"message": {"role": "assistant", "content": "LLM 兜底"}}]}

    monkeypatch.setattr(octop_chat, "chat_stream", boom)
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)
    monkeypatch.setattr(ask_mod, "build_mcp_server", lambda: _NoTools())

    out = asyncio.run(ask_mod.ask("随便问点什么", user_name="七七"))
    assert out["reply"] == "LLM 兜底"


def test_engine_deck_skips_agent(monkeypatch):
    _feed(monkeypatch)
    called = {"agent": False}

    async def fake_stream(key, text, session_key):
        called["agent"] = True
        yield "不该用我"

    async def fake_chat(messages, tools=None, timeout=90.0):
        return {"choices": [{"message": {"role": "assistant", "content": "deck LLM"}}]}

    monkeypatch.setattr(octop_chat, "chat_stream", fake_stream)
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)
    monkeypatch.setattr(ask_mod, "build_mcp_server", lambda: _NoTools())

    out = asyncio.run(ask_mod.ask("对比用", user_name="七七", engine="deck"))
    assert out["reply"] == "deck LLM"
    assert called["agent"] is False


def test_rules_never_go_to_agent(monkeypatch):
    _feed(monkeypatch)
    called = {"agent": False}

    async def fake_stream(key, text, session_key):
        called["agent"] = True
        yield "x"

    monkeypatch.setattr(octop_chat, "chat_stream", fake_stream)
    out = asyncio.run(ask_mod.ask("10 分钟后提醒我 关火", user_name="七七"))
    assert "提醒你" in out["reply"]
    assert called["agent"] is False


class _NoTools:
    async def list_tools(self):
        return []

    async def call_tool(self, name, args):  # pragma: no cover
        raise AssertionError("unexpected tool call")


def test_data_questions_stay_with_deck(monkeypatch):
    """「多少种子」这类问题 agent 看不到数据，必须留给带工具的 deck（0037）。"""
    _feed(monkeypatch)
    called = {"agent": False}

    async def fake_stream(key, text, session_key):
        called["agent"] = True
        yield "不该用我"

    async def fake_chat(messages, tools=None, timeout=90.0):
        return {"choices": [{"message": {"role": "assistant", "content": "deck 数出来是 307"}}]}

    monkeypatch.setattr(octop_chat, "chat_stream", fake_stream)
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)
    monkeypatch.setattr(ask_mod, "build_mcp_server", lambda: _NoTools())

    out = asyncio.run(ask_mod.ask("我们 NAS 上现在有多少个种子？", user_name="七七"))
    assert called["agent"] is False
    assert "307" in out["reply"]


def test_count_question_is_not_treated_as_search():
    from seven_deck import ask as m

    assert m.parse_intent("Emby 里现在一共多少部电影？")["kind"] == "unknown"
    assert m.parse_intent("找 黑客帝国")["kind"] == "search"


def test_pick_number_is_deterministic_preview(monkeypatch):
    """「第 4 个」直接出预览，不靠模型猜（decisions/0038）。"""
    from seven_deck import ask as m

    async def fake_add(index, apply=False, actor=""):
        assert index == 4 and apply is False
        return {"ok": True, "after": {"标题": "X", "体积": "29.5 GB", "站点": "馒头", "做种": 19}}

    import seven_deck.mcp_tools as tools

    monkeypatch.setattr(tools, "tool_add_download", fake_add)
    out = asyncio.run(m.ask_rules("第 4 个", user_name="七七"))
    assert out["pending"], "要给出确认令牌"
    assert "29.5 GB" in out["reply"]
