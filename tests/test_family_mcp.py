"""家庭 MCP 端点、工具白名单与身份（decisions/0098）。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from seven_deck import db, users
from seven_deck.config import settings
from seven_deck.main import create_app
from seven_deck.mcp_family import build_family_mcp_server
from seven_deck.models import CatalogRecord
from seven_deck.repository import media_catalog as repo
from seven_deck.services import family_tokens

NOW = "2026-12-07T00:00:00+08:00"

EXPECTED = {
    "search_family_media",
    "get_family_media",
    "get_my_listening_progress",
    "update_my_listening_progress",
    "list_my_shelf",
    "update_my_shelf",
    "list_my_music_favorites",
    "set_my_music_favorite",
    "get_my_notes",
    "set_my_note",
}


def _ctx(token: str) -> SimpleNamespace:
    return SimpleNamespace(headers={"authorization": f"Bearer {token}"})


@pytest.fixture()
def member():
    user = users.add_user("alice", "password123")
    with db.write_tx() as con:
        repo.upsert_record(
            con,
            CatalogRecord(
                source="emby", source_item_id="123", kind="movie", title="肖申克的救赎",
                year=1994, deep_link="https://emby.example/web/index.html?appstart=item-123",
                contributors=({"role": "director", "name": "弗兰克·德拉邦特"},),
            ),
            NOW,
        )
        repo.write_sync_state(con, "emby", now=NOW, ok=True, counts={})
    token = family_tokens.issue("alice", "octop:alice")["token"]
    return user["id"], token


def test_tools_list_is_exactly_ten_and_read_only_family():
    server = build_family_mcp_server()
    tools = asyncio.run(server.list_tools())
    assert {t.name for t in tools} == EXPECTED
    assert len(tools) == 10
    for tool in tools:
        assert tool.description
        assert tool.annotations is not None
        assert not any(
            bad in tool.name
            for bad in ("sync", "delete", "download", "add_stack", "publish", "torrent", "emby")
        )
    family_reads = {"search_family_media", "get_family_media"}
    for tool in tools:
        if tool.name in family_reads:
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.idempotent_hint is True


def test_tool_schema_has_no_identity_parameters():
    server = build_family_mcp_server()
    for tool in asyncio.run(server.list_tools()):
        props = set((tool.input_schema or {}).get("properties", {}))
        assert not props & {
            "user_id", "actor", "owner", "as_user", "uid", "account_id", "member_id", "username"
        }, tool.name


def test_family_endpoint_disabled_returns_404(monkeypatch):
    monkeypatch.setattr(settings, "family_mcp_enabled", False)
    client = TestClient(create_app(mcp_token=""))
    with client:
        assert client.post("/mcp/family", json={}).status_code == 404


def test_family_endpoint_requires_fmcp(monkeypatch):
    monkeypatch.setattr(settings, "family_mcp_enabled", True)
    client = TestClient(create_app(mcp_token="admin-token"))
    with client:
        assert client.post("/mcp/family", json={}).status_code == 401
        assert client.post(
            "/mcp/family", json={}, headers={"Authorization": "Bearer admin-token"}
        ).status_code == 401
        assert client.post(
            "/mcp/family", json={}, headers={"Authorization": "Bearer wrong"}
        ).status_code == 401
        # 管理员端点不认 fmcp_（即使同值）
        assert client.post(
            "/mcp", json={}, headers={"Authorization": "Bearer fmcp_whatever"}
        ).status_code == 401


def test_family_tool_call_uses_current_identity(member, monkeypatch):
    uid, token = member
    monkeypatch.setattr(settings, "weknora_url", "")
    from seven_deck.mcp_family import tool_list_my_shelf, tool_search_family_media

    got = asyncio.run(tool_search_family_media(_ctx(token), query="肖申克"))
    assert got["ok"] is True and got["scope"] == "family"
    assert got["items"][0]["catalog_id"] == "emby:movie:123"
    assert "source_item_id" not in got["items"][0]

    shelf = asyncio.run(tool_list_my_shelf(_ctx(token)))
    assert shelf["ok"] is True and shelf["count"] == 0


def test_tool_without_token_is_unauthorized():
    from seven_deck.mcp_family import tool_get_family_media

    got = asyncio.run(tool_get_family_media(SimpleNamespace(headers={}), "emby:movie:123"))
    assert got["ok"] is False
    assert got["error"]["code"] == "unauthorized"


def test_unknown_catalog_id_returns_not_found(member):
    _, token = member
    from seven_deck.mcp_family import tool_get_family_media

    got = asyncio.run(tool_get_family_media(_ctx(token), "emby:movie:none"))
    assert got["ok"] is False
    assert got["error"]["code"] == "not_found"


def test_revoked_token_rejected(member):
    _, token = member
    from seven_deck.mcp_family import tool_list_my_shelf

    family_tokens.revoke("alice", token and family_tokens.listing("alice")[0]["token_id"])
    got = asyncio.run(tool_list_my_shelf(_ctx(token)))
    assert got["error"]["code"] == "unauthorized"


def _sse_payload(resp) -> dict:
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            return json.loads(line[len("data: "):])
    return resp.json()


def _init_family_session(client, token: str) -> str:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    init = client.post("/mcp/family", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26", "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0"},
        },
    })
    assert init.status_code == 200, init.text
    session = init.headers.get("mcp-session-id") or ""
    assert session
    client.post("/mcp/family", headers={**headers, "Mcp-Session-Id": session}, json={
        "jsonrpc": "2.0", "method": "notifications/initialized",
    })
    return session


def _family_rpc(client, token: str, session: str, payload: dict) -> dict:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Mcp-Session-Id": session,
    }
    resp = client.post("/mcp/family", headers=headers, json=payload)
    assert resp.status_code == 200, resp.text
    return _sse_payload(resp)


def test_streamable_http_ab_tokens_are_isolated(member, monkeypatch):
    """真实 Streamable HTTP 走一遍：A/B 两个 fmcp_ 令牌不串个人数据。"""
    from seven_deck.services import media_catalog as svc

    uid, token_a = member
    users.add_user("bob", "password123")
    token_b = family_tokens.issue("bob", "octop:bob")["token"]
    svc.update_my_shelf(uid, "emby:movie:123", "in_progress", "看到一半")
    monkeypatch.setattr(settings, "family_mcp_enabled", True)

    client = TestClient(create_app(mcp_token="admin-token"))
    with client:
        session_a = _init_family_session(client, token_a)
        session_b = _init_family_session(client, token_b)
        result_a = _family_rpc(client, token_a, session_a, {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "list_my_shelf", "arguments": {}},
        })
        result_b = _family_rpc(client, token_b, session_b, {
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "list_my_shelf", "arguments": {}},
        })
        family_b = _family_rpc(client, token_b, session_b, {
            "jsonrpc": "2.0", "id": 4, "method": "tools/call",
            "params": {"name": "search_family_media", "arguments": {"query": "肖申克"}},
        })

    def payload_text(result: dict) -> dict:
        content = result["result"]["content"]
        return json.loads(next(c["text"] for c in content if c.get("type") == "text"))

    shelf_a = payload_text(result_a)
    shelf_b = payload_text(result_b)
    shared_b = payload_text(family_b)
    assert shelf_a["count"] == 1 and shelf_a["items"][0]["title"] == "肖申克的救赎"
    assert shelf_b["count"] == 0
    # 家庭层对任意账号可见
    assert shared_b["count"] == 1 and shared_b["scope"] == "family"


# ── 第四轮评审返工：SDK 校验前的稳定错误信封（P2-1） ─────────────────


def test_streamable_http_invalid_arguments_and_unknown_tool_envelopes(member, monkeypatch):
    """非法类型/缺必填/未知工具/超范围 limit 都不能漏 Pydantic 原文。"""
    _, token = member
    monkeypatch.setattr(settings, "family_mcp_enabled", True)
    monkeypatch.setattr(settings, "weknora_url", "")
    monkeypatch.setattr(settings, "weknora_api_key", "")
    client = TestClient(create_app(mcp_token="admin-token"))
    cases = [
        ("search_family_media", {"query": "肖申克", "year_from": "x"}, "invalid_argument"),
        ("update_my_shelf", {"catalog_id": "emby:movie:123"}, "invalid_argument"),
        ("search_family_media", {"query": "肖申克", "limit": 999}, "invalid_argument"),
        ("no_such_tool", {}, "not_found"),
        ("get_family_media", {"catalog_id": "emby:movie:none"}, "not_found"),
    ]
    with client:
        session = _init_family_session(client, token)
        for index, (name, arguments, code) in enumerate(cases, start=10):
            result = _family_rpc(client, token, session, {
                "jsonrpc": "2.0", "id": index, "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            })["result"]
            env = json.loads(next(
                c["text"] for c in result["content"] if c.get("type") == "text"
            ))
            assert result["isError"] is True, (name, result)
            assert result["structuredContent"] == env
            assert env["ok"] is False and env["scope"] == "family"
            assert env["error"]["code"] == code, (name, env)
            # 稳定信封不得回显 Pydantic/原始输入值/内部路径。
            text = json.dumps(env, ensure_ascii=False)
            assert "pydantic" not in text.lower()
            assert "Input should be" not in text
            assert "for further information" not in text.lower()
            assert "Unknown tool" not in text
