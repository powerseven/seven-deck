"""自然语言搜索：剥外壳、零命中后按关键词再搜（decisions/0096）。"""

from __future__ import annotations

import asyncio

from seven_deck import ask as ask_mod

HIT = {
    "source": "emby",
    "kind": "video",
    "title": "辛德勒的名单",
    "subtitle": "电影",
    "deep_link": "https://emby.example/web/index.html#!/item?id=1",
    "id": "1",
    "image_url": "",
}


def _fake_search(calls: list[str], hits_by_query: dict[str, list[dict]]):
    async def fake(query, limit=10, source=None, mode="auto"):
        calls.append(query)
        hits = hits_by_query.get(query, [])
        return {
            "ok": True,
            "query": query,
            "count": len(hits),
            "hits": hits,
            "errors": [],
        }

    return fake


def test_natural_search_extracts_core_keyword():
    intent = ask_mod.parse_intent("关于二战的电影")
    assert intent["kind"] == "search"
    assert intent["soft"] is True
    # 单 query 契约不变：整句仍是 query，关键词放在旁边
    assert intent["query"] == "关于二战的电影"
    assert intent["keywords"] == ["二战"]


def test_keyword_extraction_keeps_multi_char_terms():
    keywords = ask_mod.search_keywords("赛博朋克风格的科幻电影")
    assert "赛博朋克" in keywords
    assert "科幻" in keywords
    assert all(len(k) >= 2 for k in keywords), "不要把专名切成单字"


def test_explicit_search_query_is_untouched():
    intent = ask_mod.parse_intent("搜一下 三体")
    assert intent["kind"] == "search"
    assert intent["query"] == "三体"
    assert intent["keywords"] == []


def test_natural_search_retries_with_keyword_and_returns_cards(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        ask_mod, "search_all", _fake_search(calls, {"二战": [HIT]})
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules("关于二战的电影"))

    assert calls[0] == "关于二战的电影"
    assert "二战" in calls, "整句零命中后必须用提取出的关键词再搜一次"
    assert out["cards"] and out["cards"][0]["title"] == "辛德勒的名单"
    assert HIT["deep_link"] in out["reply"]


def test_whole_sentence_hit_does_not_search_again(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(
        ask_mod, "search_all", _fake_search(calls, {"关于二战的电影": [HIT]})
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules("关于二战的电影"))

    assert calls == ["关于二战的电影"], "整句命中就返回，不做多余的第二次搜索"
    assert out["cards"]


def test_soft_miss_without_llm_suggests_a_shorter_keyword(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(ask_mod, "search_all", _fake_search(calls, {}))
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules("关于二战的电影"))

    assert "没搜到" in out["reply"]
    assert "搜 二战" in out["reply"], "LLM 不可用时也要给出可操作的建议"
    assert out["cards"] == []


def test_llm_prompt_asks_for_short_search_terms():
    assert "不要把整句当 SearchTerm" in ask_mod.LLM_SYSTEM
    assert "search_library" in ask_mod.LLM_SYSTEM
