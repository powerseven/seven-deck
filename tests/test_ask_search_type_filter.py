"""搜索带上媒体类型：「二战的电影」只出电影，不拿播客/有声书凑数（decisions/0097）。"""

from __future__ import annotations

import asyncio

import pytest

from seven_deck import ask as ask_mod

VIDEO = {
    "source": "emby",
    "kind": "video",
    "title": "辛德勒的名单",
    "subtitle": "电影",
    "deep_link": "https://emby.example/web/index.html#!/item?id=1",
    "id": "1",
    "image_url": "",
}
AUDIO = {
    "source": "abs",
    "kind": "audio",
    "title": "环球地理",
    "subtitle": "播客",
    "media_type": "podcast",
    "deep_link": "https://ting.example/pod/#/show/2",
    "id": "2",
    "image_url": "",
}
BOOK = {
    "source": "calibre",
    "kind": "book",
    "title": "二战全史",
    "subtitle": "某作者",
    "deep_link": "https://book.example/book/3",
    "id": "3",
    "image_url": "",
}
MUSIC = {
    "source": "emby",
    "kind": "audio",
    "title": "二战歌曲集",
    "subtitle": "专辑 · 某乐队",
    "deep_link": "https://emby.example/web/index.html#!/item?id=4",
    "id": "4",
    "image_url": "",
}


def _fake_search(calls: list[dict], hits_by_query: dict[str, list[dict]]):
    async def fake(query, limit=10, source=None, mode="auto"):
        calls.append({"query": query, "source": source})
        hits = hits_by_query.get(query, [])
        return {
            "ok": True,
            "query": query,
            "count": len(hits),
            "hits": hits,
            "errors": [],
        }

    return fake


@pytest.mark.parametrize("text", ["二战的电影", "关于二战的电影"])
def test_parse_intent_keeps_keyword_and_media_type(text):
    intent = ask_mod.parse_intent(text)
    assert intent["kind"] == "search"
    assert intent["media_type"] == "video"
    assert intent["keywords"] == ["二战"], "类型识别不能把关键词提取挤掉"


def test_parse_intent_media_type_words():
    assert ask_mod.parse_intent("二战的书")["media_type"] == "book"
    assert ask_mod.parse_intent("关于二战的小说")["media_type"] == "book"
    assert ask_mod.parse_intent("二战的有声书")["media_type"] == "audio"
    assert ask_mod.parse_intent("二战的播客")["media_type"] == "audio"
    assert ask_mod.parse_intent("二战的音乐")["media_type"] == "music"
    assert ask_mod.parse_intent("搜一下 三体")["media_type"] is None


def test_media_type_detection_does_not_mistake_adjectives_for_audio():
    assert ask_mod.search_media_type("推荐点好听的") is None
    assert ask_mod.search_media_type("听点二战的故事") == "audio"


@pytest.mark.parametrize("text", ["二战的电影", "关于二战的电影"])
def test_movie_search_drops_audio_and_book(monkeypatch, text):
    calls: list[dict] = []
    monkeypatch.setattr(
        ask_mod,
        "search_all",
        _fake_search(
            calls,
            {
                text: [AUDIO, BOOK],
                "二战": [AUDIO, VIDEO, BOOK],
            },
        ),
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules(text))

    # 整句先搜，零个电影命中后用关键词「二战」再搜；两次都限定在 Emby
    assert calls[0]["query"] == text
    assert calls[0]["source"] == "emby"
    assert {"query": "二战", "source": "emby"} in calls
    assert [c["title"] for c in out["cards"]] == ["辛德勒的名单"]
    assert "/pod/" not in out["reply"]
    assert "环球地理" not in out["reply"]


def test_audio_search_keeps_only_audio(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(
        ask_mod,
        "search_all",
        _fake_search(calls, {"二战的播客": [VIDEO, AUDIO, BOOK]}),
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules("二战的播客"))

    assert calls[0]["source"] == "abs"
    assert [c["title"] for c in out["cards"]] == ["环球地理"]
    assert "辛德勒的名单" not in out["reply"]
    assert "二战全史" not in out["reply"]


def test_book_search_keeps_only_book(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(
        ask_mod,
        "search_all",
        _fake_search(calls, {"二战的书": [VIDEO, AUDIO, BOOK]}),
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules("二战的书"))

    assert calls[0]["source"] == "calibre"
    assert [c["title"] for c in out["cards"]] == ["二战全史"]
    assert "环球地理" not in out["reply"]


def test_music_search_stays_in_emby_music(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(
        ask_mod,
        "search_all",
        _fake_search(calls, {"二战的音乐": [VIDEO, MUSIC, AUDIO]}),
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules("二战的音乐"))

    assert calls[0]["source"] == "emby"
    assert [c["title"] for c in out["cards"]] == ["二战歌曲集"]
    assert "辛德勒的名单" not in out["reply"]
    assert "环球地理" not in out["reply"]
    assert "音乐" in out["reply"], "Emby 的 Audio 命中要标成音乐，不是有声书"


def test_no_type_word_does_not_filter(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(
        ask_mod,
        "search_all",
        _fake_search(calls, {"三体": [VIDEO, AUDIO, BOOK]}),
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules("搜一下 三体"))

    assert calls[0]["source"] is None, "没说类型就还是跨库搜索"
    assert {c["title"] for c in out["cards"]} == {"辛德勒的名单", "环球地理", "二战全史"}


def test_type_filter_empty_says_so_without_wrong_cards(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(
        ask_mod,
        "search_all",
        _fake_search(calls, {"二战的电影": [AUDIO], "二战": [AUDIO]}),
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    out = asyncio.run(ask_mod.ask_rules("二战的电影"))

    assert out["cards"] == [], "类型不对的命中不能出卡片"
    assert "没搜到" in out["reply"]
    assert "电影/剧集" in out["reply"]
    assert "/pod/" not in out["reply"]
    # 可以提一句「库里有别的类型」，但不能把它当结果列出来
    assert "环球地理" in out["reply"]
    assert "就不列卡片了" in out["reply"]


def test_api_ask_movie_query_returns_only_video(monkeypatch):
    """起服冒烟：走真实的 /api/ask，只 mock 掉检索。"""
    from fastapi.testclient import TestClient

    from seven_deck.main import create_app

    calls: list[dict] = []
    monkeypatch.setattr(
        ask_mod,
        "search_all",
        _fake_search(
            calls,
            {
                "二战的电影": [AUDIO, BOOK],
                "二战": [AUDIO, VIDEO, BOOK],
            },
        ),
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    client = TestClient(create_app(mcp_token="s3cret"))
    with client:
        resp = client.post(
            "/api/ask",
            json={"text": "二战的电影", "engine": "deck"},
            headers={"Authorization": "Bearer s3cret"},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert [c["title"] for c in data["cards"]] == ["辛德勒的名单"]
    assert "/pod/" not in data["reply"]


def test_api_ask_no_type_result_says_so(monkeypatch):
    """起服冒烟：类型过滤后为空时，页面拿到的是正确提示而不是播客卡。"""
    from fastapi.testclient import TestClient

    from seven_deck.main import create_app

    calls: list[dict] = []
    monkeypatch.setattr(
        ask_mod,
        "search_all",
        _fake_search(calls, {"二战的电影": [AUDIO], "二战": [AUDIO]}),
    )
    monkeypatch.setattr(ask_mod, "llm_enabled", lambda: False)

    client = TestClient(create_app(mcp_token="s3cret"))
    with client:
        resp = client.post(
            "/api/ask",
            json={"text": "二战的电影", "engine": "deck"},
            headers={"Authorization": "Bearer s3cret"},
        )

    assert resp.status_code == 200
    data = resp.json()
    assert data["cards"] == []
    assert "没搜到" in data["reply"]
    assert "/pod/" not in data["reply"]
