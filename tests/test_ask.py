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
    async def fake_snapshot(force=False):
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
    result = asyncio.run(ask_mod.ask("现在什么状态？"))
    assert result["ok"] is True
    assert "4 / 4" in result["reply"]
    assert "621 部电影" in result["reply"]
    assert result["pending"] is None


def test_ask_write_intent_only_previews(monkeypatch):
    calls = []

    async def fake_mark(item_id, watched, apply=False):
        calls.append((item_id, watched, apply))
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

    result = asyncio.run(ask_mod.ask("把 黑客帝国 标记为已看"))
    assert calls == [("37875", True, False)], "预览阶段不能真的写"
    assert result["pending"], "应该给出一个确认令牌"
    assert "确认要改吗" in result["reply"]

    # 确认后才写
    confirmed = asyncio.run(ask_mod.confirm(result["pending"]))
    assert calls[-1] == ("37875", True, True)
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
    result = asyncio.run(ask_mod.ask("把 黑客帝国 标记为已看"))
    assert result["pending"] is None
    assert "好几条" in result["reply"]


def test_ask_unknown_says_so(monkeypatch):
    result = asyncio.run(ask_mod.ask("你好啊"))
    assert "没听懂" in result["reply"]


def test_ask_endpoint_needs_token():
    client = TestClient(create_app(mcp_token="s3cret"))
    with client:
        assert client.post("/api/ask", json={"text": "现在什么状态？"}).status_code == 401
        assert client.post(
            "/api/ask", json={"text": "现在什么状态？"}, headers={"Authorization": "Bearer s3cret"}
        ).status_code == 200


def test_ask_endpoint_absent_without_token():
    client = TestClient(create_app(mcp_token=""))
    with client:
        assert client.post("/api/ask", json={"text": "hi"}).status_code == 404
