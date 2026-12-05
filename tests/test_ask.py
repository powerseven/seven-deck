from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from seven_deck import ask as ask_mod
from seven_deck.main import create_app


def test_parse_intent_reads():
    assert ask_mod.parse_intent("现在什么状态？")["kind"] == "brief"
    assert ask_mod.parse_intent("今天简报")["kind"] == "brief"
    assert ask_mod.parse_intent("我上次看到哪了")["kind"] == "resume"
    assert ask_mod.parse_intent("有哪些服务")["kind"] == "services"
    assert ask_mod.parse_intent("谁挂了")["kind"] == "health"
    assert ask_mod.parse_intent("刚才改过什么")["kind"] == "writes"
    assert ask_mod.parse_intent("")["kind"] == "empty"
    assert ask_mod.parse_intent("你好啊")["kind"] == "unknown"


def test_parse_intent_search():
    i = ask_mod.parse_intent("搜一下 三体")
    assert i["kind"] == "search"
    assert i["query"] == "三体"
    assert ask_mod.parse_intent("有没有 黑客帝国")["query"] == "黑客帝国"


def test_parse_intent_writes():
    i = ask_mod.parse_intent("把 黑客帝国 标记为已看")
    assert i["kind"] == "mark_watched"
    assert i["target"] == "黑客帝国"
    assert i["watched"] is True

    i = ask_mod.parse_intent("把 黑客帝国 标记为未看")
    assert i["watched"] is False

    i = ask_mod.parse_intent("收藏 黑客帝国")
    assert i["kind"] == "mark_favorite"
    assert i["favorite"] is True

    i = ask_mod.parse_intent("取消收藏 黑客帝国")
    assert i["favorite"] is False

    i = ask_mod.parse_intent("把 第2期 看到 40 分钟")
    assert i["kind"] == "set_progress"
    assert i["seconds"] == 2400
    assert i["target"] == "第2期"

    i = ask_mod.parse_intent("把 第2期 进度设为 90 秒")
    assert i["kind"] == "set_progress"
    assert i["seconds"] == 90


def _fake_search(hits):
    async def fake(query, limit=10, source=None):
        return {"ok": True, "query": query, "count": len(hits), "hits": hits, "errors": []}

    return fake


def test_ask_read_intent_uses_snapshot(monkeypatch):
    async def fake_snapshot(force=False, binding=None):
        return {
            "brief": {
                "headline": "4 / 4 个数据源在线",
                "lead": "30 个内容停在半途。",
                "items": [{"text": "影音库：621 部电影"}],
                "degraded": [],
            },
            "resume": [],
            "services": [],
            "meta": {"sources": [], "cached": False},
        }

    monkeypatch.setattr(ask_mod, "get_snapshot", fake_snapshot)
    result = asyncio.run(ask_mod.ask_rules("现在什么状态？"))
    assert result["ok"] is True
    assert "4 / 4" in result["reply"]
    assert "621 部电影" in result["reply"]
    assert result["pending"] is None


def test_ask_write_intent_only_previews(monkeypatch):
    calls = []

    async def fake_mark(item_id, watched, apply=False, emby_user=None, actor="", chain="", step=0):
        calls.append((item_id, watched, apply, emby_user, actor))
        return {
            "ok": True,
            "applied": apply,
            "before": {"played": False},
            "after": {"played": watched},
        }

    monkeypatch.setattr(ask_mod, "search_all", _fake_search([
        {"source": "emby", "kind": "video", "title": "黑客帝国", "subtitle": "电影", "id": "37875"}
    ]))
    monkeypatch.setattr(ask_mod, "mark_emby_watched", fake_mark)

    result = asyncio.run(ask_mod.ask_rules("把 黑客帝国 标记为已看"))
    assert calls == [("37875", True, False, None, "")], "预览阶段不能真的写"
    assert result["pending"], "应该给出一个确认令牌"
    assert "确认要改吗" in result["reply"]

    # 确认后才写
    confirmed = asyncio.run(ask_mod.confirm(result["pending"]))
    assert calls[-1] == ("37875", True, True, None, "")
    assert confirmed["ok"] is True
    assert "改好了" in confirmed["reply"]

    # 令牌一次性
    again = asyncio.run(ask_mod.confirm(result["pending"]))
    assert again["ok"] is False


def test_ask_write_intent_lists_candidates(monkeypatch):
    monkeypatch.setattr(ask_mod, "search_all", _fake_search([
        {"source": "emby", "kind": "video", "title": "黑客帝国", "subtitle": "电影", "id": "1"},
        {"source": "emby", "kind": "video", "title": "黑客帝国3", "subtitle": "电影", "id": "2"},
    ]))
    result = asyncio.run(ask_mod.ask_rules("把 黑客帝国 标记为已看"))
    assert result["pending"] is None
    assert "好几条" in result["reply"]


def test_ask_unknown_says_so(monkeypatch):
    result = asyncio.run(ask_mod.ask_rules("你好啊"))
    assert "没听懂" in result["reply"]


def test_ask_endpoint_needs_token(monkeypatch):
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)
    client = TestClient(create_app(mcp_token="s3cret"))
    with client:
        assert client.post("/api/ask", json={"text": "你好啊"}).status_code == 401
        assert client.post(
            "/api/ask", json={"text": "你好啊"}, headers={"Authorization": "Bearer s3cret"}
        ).status_code == 200


def test_ask_endpoint_requires_login_or_token():
    client = TestClient(create_app(mcp_token=""))
    with client:
        assert client.post("/api/ask", json={"text": "hi"}).status_code == 401


# ── LLM 那一路 ──────────────────────────────────────────────────────────

class _FakeServer:
    """假的 MCP 服务：记录调用，返回预设结果。"""

    def __init__(self, results=None):
        self.results = results or {}
        self.calls: list[tuple] = []

    async def list_tools(self):
        import types

        return [
            types.SimpleNamespace(
                name="get_brief",
                description="读今日简报",
                input_schema={"type": "object", "properties": {}},
            )
        ]

    async def call_tool(self, name, args):
        import types

        self.calls.append((name, args))
        return types.SimpleNamespace(
            structured_content=self.results.get(name, {"ok": True}),
            is_error=False,
            content=[],
        )


def test_dispatcher_uses_rules_when_llm_disabled(monkeypatch):
    async def fake_snapshot(force=False, binding=None):
        return {
            "brief": {"headline": "4 / 4 个数据源在线", "lead": "", "items": [], "degraded": []},
            "resume": [],
            "services": [],
            "meta": {"sources": [], "cached": False},
        }

    monkeypatch.setattr(ask_mod, "get_snapshot", fake_snapshot)
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)
    result = asyncio.run(ask_mod.ask("现在什么状态？"))
    assert result["ok"] is True
    assert "4 / 4" in result["reply"]


def test_dispatcher_falls_back_to_rules_when_llm_breaks(monkeypatch):
    """规则认不出的说法才叫 LLM；LLM 挂了就退回规则层的「没听懂」。"""

    async def boom(messages, tools=None, timeout=90.0):
        raise ask_mod.LLMError("凭证过期了")

    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", boom)
    result = asyncio.run(ask_mod.ask("帮我随便聊聊人生"))
    assert result["ok"] is True
    assert "AI 暂时用不了" in result["reply"]
    assert "没听懂" in result["reply"]


def test_known_intent_skips_llm(monkeypatch):
    """常见说法走规则层（快），不叫 LLM。"""
    called = []

    async def fake_chat(messages, tools=None, timeout=90.0):
        called.append(1)
        return {"choices": [{"message": {"content": "不该走到这"}}]}

    async def fake_snapshot(force=False, binding=None):
        return {
            "brief": {"headline": "4 / 4 个数据源在线", "lead": "", "items": [], "degraded": []},
            "resume": [],
            "services": [],
            "meta": {"sources": [], "cached": False},
        }

    monkeypatch.setattr(ask_mod, "get_snapshot", fake_snapshot)
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)
    result = asyncio.run(ask_mod.ask("现在什么状态？"))
    assert "4 / 4" in result["reply"]
    assert called == [], "常见说法不该叫 LLM"


def test_llm_path_runs_tool_then_answers(monkeypatch):
    from seven_deck import mcp_tools

    server = _FakeServer({"get_brief": {"ok": True, "headline": "4 / 4 个数据源在线"}})
    monkeypatch.setattr(ask_mod, "build_mcp_server", lambda: server)

    calls = []
    tool_calls: list[tuple[str, dict]] = []

    async def fake_brief(force_refresh=False, binding=None):
        tool_calls.append(("get_brief", binding))
        return {"ok": True, "headline": "4 / 4 个数据源在线"}

    monkeypatch.setattr(mcp_tools, "tool_get_brief", fake_brief)

    async def fake_chat(messages, tools=None, timeout=90.0):
        calls.append(messages)
        if len(calls) == 1:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "get_brief", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ]
            }
        return {"choices": [{"message": {"role": "assistant", "content": "一切正常。"}}]}

    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)

    result = asyncio.run(ask_mod.ask_llm("NAS 怎么样？"))
    assert result["reply"] == "一切正常。"
    assert tool_calls == [("get_brief", None)]


def test_llm_write_tool_only_previews(monkeypatch):
    """模型调写工具时，也只能拿到预览 + 待确认令牌，不能直接写。"""
    applied = []

    async def fake_mark(item_id, watched, apply=False, emby_user=None, actor="", chain="", step=0):
        applied.append((item_id, watched, apply))
        return {
            "ok": True,
            "applied": apply,
            "before": {"played": False},
            "after": {"played": watched},
            "item": {"id": item_id, "name": "黑客帝国3"},
        }

    from seven_deck import mcp_tools

    server = _FakeServer()
    monkeypatch.setattr(ask_mod, "build_mcp_server", lambda: server)
    monkeypatch.setattr(mcp_tools, "mark_emby_watched", fake_mark)

    async def fake_chat(messages, tools=None, timeout=90.0):
        if len(messages) == 2:
            return {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "mark_emby_watched",
                                        "arguments": '{"item_id": "37689", "watched": true}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
        return {"choices": [{"message": {"role": "assistant", "content": "点确认执行就生效。"}}]}

    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)
    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)

    result = asyncio.run(ask_mod.ask_llm("把 37689 标记为已看"))
    assert applied == [("37689", True, False)], "写工具只能预览"
    assert result["pending"], "应该给出待确认令牌"


# ── 任务链（decisions/0027）─────────────────────────────────────────

def test_chain_confirm_runs_steps_in_order(monkeypatch):
    from seven_deck.writes import WriteError

    calls: list[tuple] = []

    async def fake_mark(item_id, watched, apply=False, emby_user=None, actor="", chain="", step=0):
        calls.append(("watch", item_id, watched, apply, chain, step))
        return {"ok": True, "applied": apply, "before": {"played": False}, "after": {"played": watched}}

    async def fake_pause(torrent_hash, paused, apply=False, actor="", chain="", step=0):
        calls.append(("pause", torrent_hash, paused, apply, chain, step))
        return {"ok": True, "applied": apply, "before": {"state": "uploading"}, "after": {"state": "stopped"}}

    monkeypatch.setattr(ask_mod, "mark_emby_watched", fake_mark)
    monkeypatch.setattr(ask_mod, "set_torrent_paused", fake_pause)

    token = ask_mod._store_pending(
        [
            {"tool": "mark_emby_watched", "args": {"item_id": "e1", "watched": True}, "summary": "标记已看"},
            {"tool": "set_torrent_paused", "args": {"torrent_hash": "abc123", "paused": True}, "summary": "暂停种子"},
        ],
        "标记已看；暂停种子",
        user="七七",
    )
    out = asyncio.run(ask_mod.confirm(token, user_name="七七"))
    assert out["ok"] is True
    assert "2 步都改好了" in out["reply"]

    # 顺序 + 同一条 chain + step 从 1 开始 + 全部 apply=True
    assert [c[0] for c in calls] == ["watch", "pause"]
    assert all(c[3] is True for c in calls)
    assert calls[0][4] == calls[1][4] and calls[0][4], "同一条链共用 chain id"
    assert [calls[0][5], calls[1][5]] == [1, 2]

    # 令牌一次性
    assert asyncio.run(ask_mod.confirm(token, user_name="七七"))["ok"] is False


def test_chain_stops_at_failure_and_reports_partial(monkeypatch):
    from seven_deck.writes import WriteError

    applied: list[str] = []

    async def fake_mark(item_id, watched, apply=False, emby_user=None, actor="", chain="", step=0):
        applied.append(item_id)
        return {"ok": True, "applied": apply, "before": {"played": False}, "after": {"played": True}}

    async def fake_pause(torrent_hash, paused, apply=False, actor="", chain="", step=0):
        raise WriteError("qBittorrent 登录失败")

    monkeypatch.setattr(ask_mod, "mark_emby_watched", fake_mark)
    monkeypatch.setattr(ask_mod, "set_torrent_paused", fake_pause)

    token = ask_mod._store_pending(
        [
            {"tool": "mark_emby_watched", "args": {"item_id": "e1", "watched": True}, "summary": "标记已看"},
            {"tool": "set_torrent_paused", "args": {"torrent_hash": "abc", "paused": True}, "summary": "暂停种子"},
        ],
        "两步",
        user="七七",
    )
    out = asyncio.run(ask_mod.confirm(token, user_name="七七"))
    assert out["ok"] is False
    assert "做到第 2 步停下了" in out["reply"]
    assert "已经生效的" in out["reply"]
    assert "后面的步骤没有执行" in out["reply"]
    assert applied == ["e1"]  # 第二步没有执行


def test_llm_multiple_writes_merge_into_one_confirm(monkeypatch):
    """模型一轮点出两个写工具 → 页面只出现一个 pending，确认后一起执行。"""
    from seven_deck.writes import WriteError

    from seven_deck import mcp_tools

    applied: list[str] = []

    async def fake_mark(item_id, watched, apply=False, emby_user=None, actor="", chain="", step=0):
        applied.append(("watch", item_id, apply))
        return {"ok": True, "applied": apply, "before": {"played": False}, "after": {"played": True}, "item": {"name": "x"}}

    async def fake_fav(item_id, favorite, apply=False, emby_user=None, actor="", chain="", step=0):
        applied.append(("fav", item_id, apply))
        return {"ok": True, "applied": apply, "before": {"favorite": False}, "after": {"favorite": True}, "item": {"name": "x"}}

    monkeypatch.setattr(mcp_tools, "mark_emby_watched", fake_mark)
    monkeypatch.setattr(mcp_tools, "mark_emby_favorite", fake_fav)
    monkeypatch.setattr(ask_mod, "mark_emby_watched", fake_mark)
    monkeypatch.setattr(ask_mod, "mark_emby_favorite", fake_fav)

    server = _FakeServer()
    monkeypatch.setattr(ask_mod, "build_mcp_server", lambda: server)
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: True)

    async def fake_chat(messages, tools=None, timeout=90.0):
        if len(messages) == 2:
            return {
                "choices": [{"message": {
                    "role": "assistant", "content": "",
                    "tool_calls": [
                        {"id": "c1", "type": "function", "function": {
                            "name": "mark_emby_watched", "arguments": '{"item_id":"e1","watched":true}'}},
                        {"id": "c2", "type": "function", "function": {
                            "name": "mark_emby_favorite", "arguments": '{"item_id":"e1","favorite":true}'}},
                    ],
                }}]
            }
        return {"choices": [{"message": {"role": "assistant", "content": "两件事一起，点头就做。"}}]}

    monkeypatch.setattr(ask_mod, "llm_chat", fake_chat)

    out = asyncio.run(ask_mod.ask_llm("把 e1 标记已看并收藏"))
    assert out["pending"]
    item = ask_mod.peek_pending(out["pending"])
    assert len(item["steps"]) == 2, "两个写操作合成一条链"
    assert all(s["tool"] in ("mark_emby_watched", "mark_emby_favorite") for s in item["steps"])

    # 预览阶段一次都没写
    assert all(a[2] is False for a in applied)

    # 确认后两步都写，共用一个 chain
    done = asyncio.run(ask_mod.confirm(out["pending"], user_name=""))
    assert done["ok"] is True
    writes = [a for a in applied if a[2] is True]  # 只数真的写入，预览不算
    assert [a[:2] for a in writes] == [("watch", "e1"), ("fav", "e1")]
