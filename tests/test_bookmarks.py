# -*- coding: utf-8 -*-
"""外网收藏 + AI 摘要（decisions/0015）。

不打真网：抓页面用 httpx 的 MockTransport，模型改写用假的。
"""

from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from seven_deck import bookmarks, summaries, users
from seven_deck.main import create_app


@pytest.fixture(autouse=True)
def isolated_bookmarks(tmp_path, monkeypatch):
    monkeypatch.setattr(bookmarks, "_FILE", tmp_path / "bookmarks.json")
    monkeypatch.setattr(summaries, "_FILE", tmp_path / "summaries.json")
    monkeypatch.setattr(users, "_USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(users, "_SESSION_FILE", tmp_path / "session.key")
    users.add_user("kiwi", "pass123456")
    yield


@pytest.fixture()
def client():
    c = TestClient(create_app(mcp_token=""))
    with c:
        c.post("/api/login", json={"name": "kiwi", "password": "pass123456"})
        yield c


# ── 存盘与校验 ──────────────────────────────────────────────────────────

def test_add_update_delete_bookmark():
    uid = users.find_user("kiwi")["id"]
    item = bookmarks.add(uid, "少数派", "https://sspai.com/", "科技媒体")
    assert item["name"] == "少数派" and item["builtin"] is False
    assert bookmarks.get(uid, item["id"])["url"] == "https://sspai.com/"

    bookmarks.update(uid, item["id"], name="少数派 Matrix")
    assert bookmarks.get(uid, item["id"])["name"] == "少数派 Matrix"

    assert bookmarks.delete(uid, item["id"]) is True
    assert bookmarks.delete(uid, item["id"]) is False
    assert bookmarks.get(uid, item["id"]) is None


def test_bookmark_url_must_be_public_scheme():
    uid = users.find_user("kiwi")["id"]
    for bad in ("ftp://x.com", "javascript:alert(1)", "", "not a url", "/relative"):
        with pytest.raises(bookmarks.BookmarkError):
            bookmarks.add(uid, "x", bad)
    with pytest.raises(bookmarks.BookmarkError):
        bookmarks.add(uid, "", "https://ok.com/")
    with pytest.raises(bookmarks.BookmarkError):
        bookmarks.add(uid, "x" * 100, "https://ok.com/")


def test_bookmarks_are_per_user():
    a = users.find_user("kiwi")["id"]
    b = users.add_user("melon", "pass123456")["id"]
    bookmarks.add(a, "我的", "https://a.example/")
    assert len(bookmarks.mine(a)) == 1
    assert bookmarks.mine(b) == []          # 别人的收藏我看不到
    assert bookmarks.get(b, "nope") is None


def test_builtin_bookmarks_come_from_services_yaml():
    items = bookmarks.builtin()
    assert items, "services.yaml 里应该有「外网」组"
    assert all(i["builtin"] for i in items)
    assert all(i["url"].startswith("http") for i in items)
    # 内置条目删不掉（它们属于 services.yaml）
    uid = users.find_user("kiwi")["id"]
    assert bookmarks.delete(uid, items[0]["id"]) is False


# ── 摘要：抓事实 + 模型改写 + 缓存 ────────────────────────────────────

def _mock_transport(html: str, status: int = 200):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=html.encode("utf-8"),
                              headers={"content-type": "text/html; charset=utf-8"})
    return httpx.MockTransport(handler)


@pytest.fixture()
def public_dns(monkeypatch):
    """测试里不做真 DNS 解析（公网判定与 IPv4 解析都直接放行）。"""

    async def ok(host: str) -> bool:
        return True

    async def keep(url: str):
        from urllib.parse import urlparse

        p = urlparse(url)
        return url, p.hostname or "", p.port or 80

    monkeypatch.setattr(summaries, "_host_is_public", ok)
    monkeypatch.setattr(summaries, "_ipv4_endpoint", keep)


def test_summarize_fetches_title_and_uses_llm(monkeypatch, public_dns):
    html = "<html><head><title>少数派 - 科技媒体</title>" \
           "<meta name='description' content='高质量科技媒体与效率工具'></head><body>x</body></html>"

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        return real_client(transport=_mock_transport(html))

    monkeypatch.setattr(summaries.httpx, "AsyncClient", fake_client)

    async def fake_rewrite(name, url, title, desc):
        return "科技媒体与效率工具"

    monkeypatch.setattr(summaries, "_rewrite", fake_rewrite)

    row = asyncio_run(summaries.summarize("少数派", "https://sspai.com/"))
    assert row["summary"] == "科技媒体与效率工具"
    assert row["source"] == "llm"
    assert row["title"] == "少数派 - 科技媒体"
    # 第二次走缓存，不再抓
    again = asyncio_run(summaries.summarize("少数派", "https://sspai.com/"))
    assert again["cached"] is True


def test_summarize_falls_back_to_site_text(monkeypatch, public_dns):
    html = "<html><head><title>只有标题的站</title></head><body></body></html>"

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        return real_client(transport=_mock_transport(html))

    monkeypatch.setattr(summaries.httpx, "AsyncClient", fake_client)

    async def no_rewrite(*a, **k):
        return ""

    monkeypatch.setattr(summaries, "_rewrite", no_rewrite)

    row = asyncio_run(summaries.summarize("某站", "https://x.example/"))
    assert row["summary"] == "只有标题的站"
    assert row["source"] == "title"


def test_summary_refuses_private_addresses(monkeypatch):
    """内网/回环地址一律不抓（否则就是给外人开门看内网）。"""

    def boom(*args, **kwargs):
        raise AssertionError("不该发起抓取")

    monkeypatch.setattr(summaries.httpx, "AsyncClient", boom)
    for bad in ("http://127.0.0.1:9100/api/health", "http://192.168.31.231:8396/",
                "http://localhost/", "http://169.254.169.254/"):
        row = asyncio_run(summaries.summarize("内网", bad))
        assert row["source"] == "error"
        assert "内网" in row["error"] or "只抓" in row["error"]


# ── 页面接口 ────────────────────────────────────────────────────────────

def test_api_bookmarks_crud(client):
    r = client.get("/api/bookmarks")
    assert r.status_code == 200
    assert r.json()["bookmarks"], "内置默认应该在列表里"

    r2 = client.post("/api/bookmarks", json={"name": "少数派", "url": "https://sspai.com/", "desc": "科技"})
    assert r2.status_code == 200
    bid = r2.json()["bookmark"]["id"]

    r3 = client.patch(f"/api/bookmarks/{bid}", json={"name": "少数派 Matrix"})
    assert r3.status_code == 200 and r3.json()["bookmark"]["name"] == "少数派 Matrix"

    assert client.delete(f"/api/bookmarks/{bid}").status_code == 200
    assert client.delete(f"/api/bookmarks/{bid}").status_code == 404
    assert client.post("/api/bookmarks", json={"name": "x", "url": "ftp://a.com"}).status_code == 400


def test_api_summary_returns_text(client, monkeypatch, public_dns):
    html = "<html><head><title>测试站</title></head></html>"

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        return real_client(transport=_mock_transport(html))

    monkeypatch.setattr(summaries.httpx, "AsyncClient", fake_client)

    async def no_rewrite(*a, **k):
        return ""

    monkeypatch.setattr(summaries, "_rewrite", no_rewrite)
    r = client.post("/api/summary", json={"url": "https://x.example/", "name": "x"})
    assert r.status_code == 200
    assert r.json()["summary"]["summary"] == "测试站"


def test_api_summary_refuses_private_address(client, monkeypatch):
    """内网地址要在发请求之前就被拒（400），不是抓失败。"""

    def boom(*args, **kwargs):
        raise AssertionError("不该发起抓取")

    monkeypatch.setattr(summaries.httpx, "AsyncClient", boom)
    r = client.post("/api/summary", json={"url": "http://192.168.31.231:8396/", "name": "内网"})
    assert r.status_code == 400
    assert "内网" in r.json()["hint"]


def test_api_bookmarks_needs_login():
    c = TestClient(create_app(mcp_token=""))
    with c:
        assert c.get("/api/bookmarks").status_code == 401
        assert c.post("/api/bookmarks", json={"name": "a", "url": "https://a.com/"}).status_code == 401


# ── MCP 工具 ────────────────────────────────────────────────────────────

def test_mcp_bookmark_tools_preview_then_apply():
    from seven_deck.mcp_tools import tool_add_bookmark, tool_delete_bookmark, tool_list_bookmarks

    preview = asyncio_run(tool_add_bookmark(name="少数派", url="https://sspai.com/"))
    assert preview["preview"] is True
    assert preview["after"]["name"] == "少数派"
    assert not bookmarks.mine(users.find_user("kiwi")["id"])   # 预览不写

    done = asyncio_run(tool_add_bookmark(name="少数派", url="https://sspai.com/", apply=True))
    assert done["ok"] is True and done["bookmark"]["name"] == "少数派"

    listed = asyncio_run(tool_list_bookmarks())
    assert listed["count"] >= 1

    bid = done["bookmark"]["id"]
    pre_del = asyncio_run(tool_delete_bookmark(bookmark_id=bid))
    assert pre_del["preview"] is True
    assert bookmarks.get(users.find_user("kiwi")["id"], bid) is not None

    real_del = asyncio_run(tool_delete_bookmark(bookmark_id=bid, apply=True))
    assert real_del["ok"] is True
    assert bookmarks.get(users.find_user("kiwi")["id"], bid) is None


def asyncio_run(coro):
    import asyncio

    return asyncio.run(coro)
