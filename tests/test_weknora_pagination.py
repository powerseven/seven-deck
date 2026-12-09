"""WeKnora 文档列表分页的 fail-closed 自检（评审 P2-3）。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from seven_deck.adapters import weknora
from seven_deck.adapters.base import WriteError


def _st() -> SimpleNamespace:
    return SimpleNamespace(
        weknora_url="http://weknora.test", weknora_api_key="sk-test",
        weknora_user="", weknora_pass="", verify_tls=False,
    )


def _patch(monkeypatch, handler):
    monkeypatch.setattr(
        weknora, "make_client",
        lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw),
    )


def _doc(i: int) -> dict:
    return {
        "id": f"k{i}", "title": f"deck-item::emby::{i}::片{i}",
        "parse_status": "completed", "metadata": {"content": f"正文{i}"},
    }


def test_pagination_200_per_page_reaches_total(monkeypatch):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        calls.append(page)
        start = (page - 1) * 200
        rows = [_doc(i) for i in range(start, min(start + 200, 450))]
        return httpx.Response(200, json={
            "data": rows,
            "meta": {"total": 450, "page_size": 200},
        })

    _patch(monkeypatch, handler)
    docs = asyncio.run(weknora.kb_documents(_st(), "dk"))
    assert len(docs) == 450
    assert calls == [1, 2, 3]


def test_pagination_honours_server_page_size(monkeypatch):
    """服务端把 200 自降为 50：必须按 meta.page_size 翻完，不能只拿第一页。"""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        calls.append(page)
        start = (page - 1) * 50
        rows = [_doc(i) for i in range(start, min(start + 50, 120))]
        return httpx.Response(200, json={
            "data": rows,
            "meta": {"total": 120, "page_size": 50},
        })

    _patch(monkeypatch, handler)
    docs = asyncio.run(weknora.kb_documents(_st(), "dk"))
    assert len(docs) == 120
    assert calls == [1, 2, 3]


def test_pagination_without_total_stops_on_short_page(monkeypatch):
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        calls.append(page)
        start = (page - 1) * 200
        rows = [_doc(i) for i in range(start, min(start + 200, 230))]
        return httpx.Response(200, json={"data": rows, "meta": {}})

    _patch(monkeypatch, handler)
    docs = asyncio.run(weknora.kb_documents(_st(), "dk"))
    assert len(docs) == 230
    assert calls == [1, 2]


def test_total_zero_is_not_treated_as_exhausted(monkeypatch):
    """total=0 是未知，不是到底：继续翻到空页。"""
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        calls.append(page)
        start = (page - 1) * 200
        rows = [_doc(i) for i in range(start, min(start + 200, 210))]
        return httpx.Response(200, json={
            "data": rows, "meta": {"total": 0, "page_size": 200},
        })

    _patch(monkeypatch, handler)
    docs = asyncio.run(weknora.kb_documents(_st(), "dk"))
    assert len(docs) == 210
    # total=0 不可作为终点：第二页是短页仍继续，直到空页。
    assert calls == [1, 2, 3]


def test_repeated_page_fails_closed(monkeypatch):
    """服务端忽略 page 参数时不能把重复页当全量，必须抛错。"""

    def handler(request: httpx.Request) -> httpx.Response:
        rows = [_doc(i) for i in range(10)]
        return httpx.Response(200, json={
            "data": rows, "meta": {"total": 100, "page_size": 10},
        })

    _patch(monkeypatch, handler)
    with pytest.raises(WriteError):
        asyncio.run(weknora.kb_documents(_st(), "dk"))


def test_partial_list_fails_closed(monkeypatch):
    """服务端声明 total=100 却只回一页就空，必须抛错而不是静默返回半截。"""

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        rows = [_doc(i) for i in range(90)] if page == 1 else []
        return httpx.Response(200, json={
            "data": rows, "meta": {"total": 100, "page_size": 200},
        })

    _patch(monkeypatch, handler)
    with pytest.raises(WriteError):
        asyncio.run(weknora.kb_documents(_st(), "dk"))
