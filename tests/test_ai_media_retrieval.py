# -*- coding: utf-8 -*-
"""AI 媒体问答（decisions/0091）：资源卡标题/类型/来源/链接，ABS 深链不串库。"""

from __future__ import annotations

import asyncio

from seven_deck import ask
from seven_deck.adapters import abs as abs_mod
from seven_deck.config import settings
from seven_deck.models import SearchHit


def _raw(kind_title: str) -> dict:
    return {
        "libraryItem": {
            "id": "li-1",
            "media": {"metadata": {"title": kind_title, "authorName": "作者"}},
        }
    }


def test_abs_book_and_podcast_links_go_to_their_portals(monkeypatch):
    monkeypatch.setattr(settings, "abs_public", "https://abs.example", raising=False)
    monkeypatch.setattr(settings, "ting_public", "https://abs.example/ting", raising=False)
    monkeypatch.setattr(settings, "pod_public", "https://abs.example/pod", raising=False)
    book = abs_mod.search_hit(_raw("一本书"), "book", "https://abs.example")
    pod = abs_mod.search_hit(_raw("一档播客"), "podcast", "https://abs.example")
    assert book is not None and pod is not None
    assert book.media_type == "book"
    assert book.deep_link == "https://abs.example/ting/#/item/li-1"
    assert pod.media_type == "podcast"
    assert pod.deep_link == "https://abs.example/pod/#/show/li-1"


def test_search_cards_carry_kind_and_source(monkeypatch):
    async def fake_search_all(query, limit=10, source=None, mode="auto"):
        return {
            "ok": True,
            "query": query,
            "count": 3,
            "hits": [
                SearchHit("emby", "video", "电影", "sub", "https://emby.example/web/x", id="1").to_dict(),
                SearchHit("abs", "audio", "有声书", "sub", "https://abs.example/ting/#/item/2", id="2").to_dict(),
                SearchHit("calibre", "book", "电子书", "sub", "https://book.example/book/3", id="3").to_dict(),
            ],
            "errors": [],
        }

    monkeypatch.setattr(ask, "search_all", fake_search_all)
    reply, cards = asyncio.run(ask._reply_search_cards("随便"))
    assert len(cards) == 3
    assert [c["source"] for c in cards] == ["emby", "abs", "calibre"]
    assert [c["kind"] for c in cards] == ["video", "audio", "book"]
    assert [c["source_label"] for c in cards] == ["Emby", "ABS", "Calibre"]
    for card in cards:
        for field in ("title", "kind", "source", "source_label", "deep_link"):
            assert card[field], card
    assert "电影" in reply


def test_no_result_says_so_and_has_no_cards(monkeypatch):
    async def empty(query, limit=10):
        return {"ok": True, "query": query, "count": 0, "hits": [], "errors": []}

    monkeypatch.setattr(ask, "search_all", empty)
    reply, cards = asyncio.run(ask._reply_search_cards("不存在的东西"))
    assert cards == []
    assert "没搜到" in reply


def test_semantic_podcast_without_portal_links_to_pod(monkeypatch):
    """未配置 POD_PUBLIC_URL 时，语义播客结果也不能落到 ting/item（P3-4）。"""
    from seven_deck import search as search_mod
    from seven_deck.adapters import weknora

    async def fake_kbs(st):
        return [{"id": "dk", "name": weknora.DECK_KB_NAME}]

    async def fake_semantic(st, query, limit, ids):
        return [{
            "knowledge_id": "k1",
            "score": 0.9,
            "title": "deck-item::abs::li-1::一档播客",
            "media_type": "podcast",
        }]

    monkeypatch.setattr(settings, "pod_public", "", raising=False)
    monkeypatch.setattr(settings, "ting_public", "", raising=False)
    monkeypatch.setattr(settings, "abs_public", "https://abs.example", raising=False)
    monkeypatch.setattr(settings, "abs_url", "http://abs.internal", raising=False)
    monkeypatch.setattr(weknora, "list_knowledge_bases", fake_kbs)
    monkeypatch.setattr(weknora, "semantic_search", fake_semantic)

    hits, _note = asyncio.run(search_mod.search_semantic("播客", 5))
    assert len(hits) == 1
    assert hits[0].deep_link == "https://abs.example/pod/#/show/li-1"
