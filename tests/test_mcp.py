from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from seven_deck import mcp_tools
from seven_deck.main import create_app
from seven_deck.mcp_tools import build_mcp_server

PAYLOAD = {
    "brief": {
        "generated_at": "2026-10-20T15:00:00+08:00",
        "headline": "4 / 4 个数据源在线",
        "lead": "24 个内容停在半途。",
        "items": [],
        "degraded": [],
    },
    "resume": [
        {
            "source": "emby",
            "kind": "video",
            "title": "测试剧集",
            "subtitle": "S01E02",
            "progress": 0.25,
            "deep_link": "https://emby.example/item/1",
        }
    ],
    "services": [],
    "meta": {
        "sources": [{"name": "Emby", "ok": True, "items": 1, "error": None}],
        "cached": False,
    },
}


def _fake_snapshot(calls: list[bool]):
    async def fake(force: bool = False, binding=None):
        calls.append(force)
        payload = {**PAYLOAD, "meta": {**PAYLOAD["meta"], "cached": not force and bool(calls[:-1])}}
        return payload

    return fake


def test_mcp_requires_bearer_token():
    client = TestClient(create_app(mcp_token="s3cret"))
    with client:
        assert client.post("/mcp", json={}).status_code == 401
        assert client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer wrong"}
        ).status_code == 401
        assert client.post(
            "/mcp", json={}, headers={"Authorization": "Basic s3cret"}
        ).status_code == 401
        # 身份校验通过后由 MCP 协议自己决定状态码，但不应再是 401
        assert client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer s3cret"}
        ).status_code != 401
        # 尾斜杠同样按同一个路径处理
        assert client.post(
            "/mcp/", json={}, headers={"Authorization": "Bearer s3cret"}
        ).status_code != 401


def test_mcp_absent_when_token_unset():
    client = TestClient(create_app(mcp_token=""))
    with client:
        assert client.post("/mcp", json={}).status_code == 404


READ_TOOLS = {
    "get_brief",
    "list_resume",
    "list_services",
    "check_health",
    "get_deck",
    "search_library",
    "recent_writes",
    "list_bookmarks",
    "list_reminders",
    "search_downloads",
    "search_music",
    "list_stacks",
    "list_pages",
}
#: 本地数据的写（提醒）：会改东西但不破坏、也不碰外部服务（decisions/0029）
LOCAL_WRITE_TOOLS = {"add_reminder", "play_music"}
WRITE_TOOLS = {
    "set_emby_progress",
    "mark_emby_watched",
    "mark_emby_favorite",
    "set_torrent_paused",
    "add_bookmark",
    "edit_bookmark",
    "delete_bookmark",
    "sync_library_index",
    "add_download",
    "add_stack",
    "publish_page",
}


def test_mcp_tools_are_read_only():
    server = build_mcp_server()
    tools = asyncio.run(server.list_tools())
    names = {t.name for t in tools}
    assert READ_TOOLS <= names
    assert WRITE_TOOLS <= names
    for tool in tools:
        assert tool.annotations is not None
        assert tool.description, f"{tool.name} 缺少描述"
        if tool.name in LOCAL_WRITE_TOOLS:
            assert tool.annotations.read_only_hint is False
            assert tool.annotations.destructive_hint is False
            assert tool.annotations.idempotent_hint is False
        elif tool.name in WRITE_TOOLS:
            # 写工具必须自报「会改东西」，客户端才能先问用户
            assert tool.annotations.read_only_hint is False
            assert tool.annotations.destructive_hint is True
            assert tool.annotations.idempotent_hint is True
        else:
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False


def test_search_library_tool_returns_hits(monkeypatch):
    async def fake_search(query: str, limit: int = 10, source: str | None = None, mode: str = "auto"):
        return {
            "ok": True,
            "query": query,
            "count": 1,
            "limit_per_source": limit,
            "hits": [
                {
                    "source": "calibre",
                    "kind": "book",
                    "title": "三体全集",
                    "subtitle": "刘慈欣",
                    "deep_link": "https://book.example/book/44",
                    "year": None,
                }
            ],
            "errors": [],
        }

    monkeypatch.setattr(mcp_tools, "search_all", fake_search)

    result = asyncio.run(build_mcp_server().call_tool("search_library", {"query": "三体"}))
    data = result.structured_content

    assert data["ok"] is True
    assert data["hits"][0]["title"] == "三体全集"


def test_list_resume_tool_passes_through_cards(monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(mcp_tools, "get_snapshot", _fake_snapshot(calls))

    result = asyncio.run(build_mcp_server().call_tool("list_resume", {}))

    assert result.is_error is False
    data = result.structured_content
    assert data["ok"] is True
    assert data["count"] == 1
    assert data["items"][0]["deep_link"] == "https://emby.example/item/1"


def test_get_brief_tool_reports_cache(monkeypatch):
    calls: list[bool] = []
    monkeypatch.setattr(mcp_tools, "get_snapshot", _fake_snapshot(calls))

    server = build_mcp_server()
    first = asyncio.run(server.call_tool("get_brief", {}))
    second = asyncio.run(server.call_tool("get_brief", {}))

    assert first.structured_content["cached"] is False
    assert second.structured_content["cached"] is True


def test_check_health_tool_uses_display_names(monkeypatch):
    async def fake_probe(_settings, targets):
        return {sid: sid != "calibre" for sid in targets}

    monkeypatch.setattr(mcp_tools, "probe_health", fake_probe)

    result = asyncio.run(build_mcp_server().call_tool("check_health", {}))
    data = result.structured_content

    assert data["ok"] is True
    # 显示名以 services.yaml 为唯一事实源（不是测试里写死「Emby」）：
    # 2026-11-29 起 emby 的显示名是「视频」、calibre 是「家庭书库」（0083）。
    # 同时守住「显示名不许撞 key」——同名两条会互相覆盖探测结果。
    from seven_deck.registry import load_services

    names = {c.id: c.name for c in load_services()}
    assert len(set(names.values())) == len(names), f"显示名有重复，探测结果会互相覆盖：{names}"
    assert data["up"][names["emby"]] is True
    assert data["up"][names["calibre"]] is False
    assert "在线" in data["summary"]


def test_get_deck_tool_survives_snapshot_failure(monkeypatch):
    async def boom(force: bool = False, binding=None):
        raise RuntimeError("registry missing")

    monkeypatch.setattr(mcp_tools, "get_snapshot", boom)

    result = asyncio.run(build_mcp_server().call_tool("get_deck", {}))
    data = result.structured_content

    assert data["ok"] is False
    assert "registry missing" in data["error"]
