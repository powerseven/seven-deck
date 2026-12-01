from __future__ import annotations

import asyncio
import sqlite3

import pytest

from seven_deck import search as search_mod
from seven_deck.adapters.abs import AbsAdapter
from seven_deck.adapters.abs import search_hit as abs_hit
from seven_deck.adapters.base import SearchError
from seven_deck.adapters.calibre import CalibreAdapter
from seven_deck.adapters.emby import EmbyAdapter
from seven_deck.adapters.emby import search_hit as emby_hit
from seven_deck.config import settings
from seven_deck.models import SearchHit

# ── Emby ────────────────────────────────────────────────────────────────

EMBY_MOVIE = {
    "Type": "Movie",
    "Name": "黑客帝国",
    "Id": "37875",
    "ServerId": "d31809",
    "ProductionYear": 1999,
}
EMBY_EPISODE = {
    "Type": "Episode",
    "Name": "大鹏回应",
    "SeriesName": "第2期",
    "ParentIndexNumber": 1,
    "IndexNumber": 2,
    "Id": "2007359",
    "ServerId": "d31809",
}
EMBY_AUDIO = {
    "Type": "Audio",
    "Name": "睡吧",
    "Album": "助眠",
    "Artists": [{"Name": "某乐队"}],
    "Id": "99",
    "ServerId": "d31809",
}


def test_emby_search_hit_skips_non_media():
    """搜索会带出 Tag/Genre/Studio，这些不是「条目」，必须丢掉。"""
    assert emby_hit({"Type": "Tag", "Name": "code breaking"}, "https://e") is None
    assert emby_hit({"Type": "Studio", "Name": "BBC"}, "https://e") is None


def test_emby_search_hit_movie():
    hit = emby_hit(EMBY_MOVIE, "https://emby.example")
    assert hit is not None
    assert hit.source == "emby"
    assert hit.kind == "video"
    assert hit.title == "黑客帝国"
    assert hit.year == 1999
    # 0074 最终形态；serverId 用 & 拼接（search.py 以前误拼成 ?id=x_sid）
    assert hit.deep_link == "https://emby.example/web/index.html#!/item?id=37875&serverId=d31809"


def test_emby_search_hit_episode_and_audio():
    ep = emby_hit(EMBY_EPISODE, "https://emby.example")
    assert ep is not None
    assert ep.subtitle == "第2期 S01E02"

    au = emby_hit(EMBY_AUDIO, "https://emby.example")
    assert au is not None
    assert au.kind == "audio"
    assert au.subtitle == "助眠 · 某乐队"


# ── Audiobookshelf ──────────────────────────────────────────────────────

ABS_BOOK = {
    "libraryItem": {
        "id": "4dda612f-130e-4bb3-85e1-8603932f5031",
        "relPath": "1哲学/存在主义哲学20讲",
        "media": {
            "metadata": {
                "title": "存在主义哲学20讲",
                "authorName": "刘玮",
                "seriesName": "11西方哲学",
                "publishedYear": 2020,
            }
        },
    }
}
ABS_EPISODE = {
    "libraryItem": {
        "id": "3ecaf494-dfac-47f0-a51b-d3e54ee24105",
        "relPath": "播客/陈说历史",
        "media": {"metadata": {"title": "陈说历史 | 纵论古今中外"}},
    }
}


def test_abs_search_hit_book():
    hit = abs_hit(ABS_BOOK, "book", "https://abs.example")
    assert hit is not None
    assert hit.kind == "audio"
    assert hit.title == "存在主义哲学20讲"
    assert hit.subtitle == "刘玮 · 11西方哲学"
    assert hit.year == 2020
    assert hit.deep_link.endswith("/audiobookshelf/item/4dda612f-130e-4bb3-85e1-8603932f5031")


def test_abs_search_hit_podcast_falls_back_to_show_name():
    hit = abs_hit(ABS_EPISODE, "podcast", "https://abs.example")
    assert hit is not None
    assert hit.subtitle == "播客"
    assert hit.title == "陈说历史 | 纵论古今中外"


def test_abs_search_hit_needs_id_and_title():
    assert abs_hit({"libraryItem": {"media": {"metadata": {}}}}, "book", "https://a") is None


# ── Calibre（本地 sqlite 夹具，不打真网）────────────────────────────────

def _make_calibre_db(path) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        """
        create table books (id integer primary key, title text, sort text);
        create table authors (id integer primary key, name text, sort text, link text);
        create table books_authors_link (id integer primary key, book integer, author integer);
        insert into books (id, title, sort) values (44, '三体全集', '三体全集');
        insert into books (id, title, sort) values (45, '三体（插图版）', '三体（插图版）');
        insert into authors (id, name, sort, link) values (1, '刘慈欣', '刘慈欣', '');
        insert into books_authors_link (id, book, author) values (1, 44, 1);
        insert into books_authors_link (id, book, author) values (2, 45, 1);
        """
    )
    con.commit()
    con.close()


def test_calibre_search_matches_title_and_author(tmp_path, monkeypatch):
    db = tmp_path / "metadata.db"
    _make_calibre_db(db)
    monkeypatch.setattr(settings, "calibre_metadata_db", str(db))

    adapter = CalibreAdapter(settings)

    hits = asyncio.run(adapter.search("三体", limit=5))
    assert [h.title for h in hits] == ["三体全集", "三体（插图版）"]
    assert hits[0].subtitle == "刘慈欣"
    assert hits[0].source == "calibre"
    assert hits[0].kind == "book"
    assert hits[0].deep_link.endswith("/book/44")

    by_author = asyncio.run(adapter.search("刘慈欣", limit=5))
    assert len(by_author) == 2


def test_calibre_search_missing_db_returns_empty(tmp_path, monkeypatch):
    # 本机有 /tmp/calibre/metadata.db 兜底路径，所以直接把解析器打成「找不到」
    monkeypatch.setattr("seven_deck.adapters.calibre._resolve", lambda *a, **k: None)
    assert asyncio.run(CalibreAdapter(settings).search("三体")) == []


# ── 汇总 ────────────────────────────────────────────────────────────────

class _FakeEmby:
    def __init__(self, st) -> None:
        pass

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        return [SearchHit(source="emby", kind="video", title=f"{query}-电影")]


class _FakeAbs:
    def __init__(self, st) -> None:
        pass

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        raise RuntimeError("ABS 挂了")


class _FakeCalibre:
    def __init__(self, st) -> None:
        pass

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        return [SearchHit(source="calibre", kind="book", title=f"{query}-书")]


def test_search_all_keeps_going_when_one_source_fails(monkeypatch):
    monkeypatch.setitem(search_mod.SEARCHABLE, "emby", _FakeEmby)
    monkeypatch.setitem(search_mod.SEARCHABLE, "abs", _FakeAbs)
    monkeypatch.setitem(search_mod.SEARCHABLE, "calibre", _FakeCalibre)

    result = asyncio.run(search_mod.search_all("三体", limit=5))

    assert result["ok"] is True
    assert result["count"] == 2
    assert {h["source"] for h in result["hits"]} == {"emby", "calibre"}
    assert result["errors"] == [{"source": "abs", "error": "RuntimeError: ABS 挂了"}]


def test_search_all_rejects_unknown_source():
    result = asyncio.run(search_mod.search_all("三体", source="qbittorrent"))
    assert result["ok"] is False
    assert "未知来源" in result["errors"][0]["error"]


def test_search_all_empty_query_short_circuits():
    result = asyncio.run(search_mod.search_all("   "))
    assert result["count"] == 0
    assert result["hits"] == []


# ── 搜索失败必须说出来，而不是装作「库里没有」──────────────────────────

class _FakeResp:
    def __init__(self, status_code: int = 401) -> None:
        self.status_code = status_code

    def raise_for_status(self) -> None:
        raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return {}


def test_emby_search_raises_on_auth_failure(monkeypatch):
    # 适配器在「没配 key」时会提前 return []，那样根本走不到 401 分支（假绿）。
    # 这里显式给一枚 key，只测错误分类，不打真网（conftest 已把 URL 指向 127.0.0.1:9）。
    monkeypatch.setattr(settings, "emby_key", "test-key")
    monkeypatch.setattr("seven_deck.adapters.emby.get_retry", lambda *a, **k: _FakeResp(401))
    with pytest.raises(SearchError):
        asyncio.run(EmbyAdapter(settings).search("三体"))


def test_abs_search_raises_when_every_library_fails(monkeypatch):
    monkeypatch.setattr(settings, "abs_key", "test-key")
    monkeypatch.setattr("seven_deck.adapters.abs.get_retry", lambda *a, **k: _FakeResp(401))
    with pytest.raises(SearchError):
        asyncio.run(AbsAdapter(settings).search("三体"))


def test_calibre_search_raises_when_query_fails(tmp_path, monkeypatch):
    db = tmp_path / "metadata.db"
    db.write_text("not a sqlite file")
    monkeypatch.setattr(settings, "calibre_metadata_db", str(db))
    with pytest.raises(SearchError):
        asyncio.run(CalibreAdapter(settings).search("三体"))


def test_search_all_reports_source_errors(monkeypatch):
    class _Boom:
        def __init__(self, st) -> None:
            pass

        async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
            raise SearchError("ABS 搜索失败：HTTP 401")

    monkeypatch.setitem(search_mod.SEARCHABLE, "abs", _Boom)
    result = asyncio.run(search_mod.search_all("三体", source="abs"))
    assert result["ok"] is True
    assert result["count"] == 0
    assert result["errors"][0]["source"] == "abs"
    assert "401" in result["errors"][0]["error"]
