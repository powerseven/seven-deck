"""三个适配器的 fetch_catalog：统一字段、分页、深链（decisions/0098）。"""

from __future__ import annotations

import asyncio
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from seven_deck.adapters.abs import AbsAdapter
from seven_deck.adapters.calibre import CalibreAdapter
from seven_deck.adapters.emby import EmbyAdapter


def _patch(monkeypatch, mod, handler):
    monkeypatch.setattr(
        mod, "make_client",
        lambda st, **kw: httpx.AsyncClient(
            transport=httpx.MockTransport(handler), verify=False, **kw
        ),
    )


def test_emby_fetch_catalog_paginates_and_maps_fields(monkeypatch):
    from seven_deck.adapters import emby as mod

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.url.params))
        include = request.url.params.get("IncludeItemTypes")
        start = int(request.url.params.get("StartIndex", "0"))
        if include == "Movie,Series,Episode":
            page = [
                {"Id": "m1", "Name": "肖申克的救赎", "Type": "Movie", "ProductionYear": 1994,
                 "Overview": "希望", "Genres": ["剧情"], "Tags": ["经典"],
                 "RunTimeTicks": 8520 * 10_000_000, "ServerId": "srv",
                 "People": [{"Id": "p1", "Name": "弗兰克·德拉邦特", "Type": "Director"},
                            {"Name": "蒂姆·罗宾斯", "Type": "Actor"}],
                 "ProviderIds": {"Imdb": "tt0111161"},
                 "CommunityRating": 9.3, "DateLastSaved": "2026-12-01"},
                {"Id": "e1", "Name": "第一集", "Type": "Episode", "SeriesName": "某剧",
                 "SeriesId": "s1", "ParentIndexNumber": 1, "IndexNumber": 2},
            ]
            return httpx.Response(200, json={"Items": page if start == 0 else [],
                                             "TotalRecordCount": 2})
        if include == "MusicAlbum":
            return httpx.Response(200, json={"Items": [
                {"Id": "al1", "Name": "专辑", "Type": "MusicAlbum", "Artists": ["Beyond"]}
            ], "TotalRecordCount": 1})
        return httpx.Response(200, json={"Items": [
            {"Id": "tr1", "Name": "海阔天空", "Type": "Audio", "AlbumId": "al1",
             "Artists": ["Beyond"]}
        ], "TotalRecordCount": 1})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is True
    kinds = {c.kind for c in got.items}
    assert kinds == {"movie", "episode", "music_album", "music_track"}
    movie = next(c for c in got.items if c.source_item_id == "m1")
    assert movie.catalog_id == "emby:movie:m1"
    assert movie.deep_link == "https://emby.example/web/index.html?appstart=item-m1_srv"
    assert {c["role"] for c in movie.contributors} == {"director", "actor"}
    assert movie.identifiers == {"Imdb": "tt0111161"}
    episode = next(c for c in got.items if c.source_item_id == "e1")
    assert episode.parent_source_item_id == "s1"
    assert episode.series_sequence == "S01E02"
    # 影视与音乐分开分页，没有共用 2000 上限
    assert len({c["IncludeItemTypes"] for c in calls if "IncludeItemTypes" in c}) == 3


def test_emby_fetch_catalog_failure_is_partial(monkeypatch):
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.errors and got.errors[0]["source"] == "emby"


def test_abs_fetch_catalog_books_and_podcast_episodes(monkeypatch):
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
                {"id": "lp", "name": "播客", "mediaType": "podcast"},
            ]})
        if p == "/api/libraries/lb/items":
            return httpx.Response(200, json={"total": 1, "results": [{
                "id": "b1", "updatedAt": 1, "media": {"duration": 3600, "metadata": {
                    "title": "三体", "authorName": "刘慈欣", "authors": [{"id": "a1", "name": "刘慈欣"}],
                    "narrators": [{"name": "旁白甲"}], "publishedYear": 2008,
                    "description": "科幻", "genres": ["科幻"],
                }},
            }]})
        if p == "/api/libraries/lp/items":
            return httpx.Response(200, json={"total": 1, "results": [{
                "id": "p1", "updatedAt": 2, "media": {"metadata": {"title": "某播客"}},
            }]})
        if p == "/api/items/p1":
            return httpx.Response(200, json={"media": {"episodes": [
                {"id": "ep1", "title": "第一期", "duration": 600,
                 "publishedAt": "2026-01-01"},
            ]}})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example",
        abs_key="key", abs_user="u1", ting_public="https://ting.example",
        pod_public="https://pod.example", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is True
    book = next(c for c in got.items if c.source_item_id == "b1")
    assert book.kind == "audiobook"
    assert book.deep_link == "https://ting.example/#/item/b1"
    assert {c["role"] for c in book.contributors} == {"author", "narrator"}
    show = next(c for c in got.items if c.source_item_id == "p1")
    assert show.kind == "podcast" and show.deep_link_level == "show"
    ep = next(c for c in got.items if c.source_item_id == "ep1")
    assert ep.kind == "podcast_episode"
    assert ep.parent_source_item_id == "p1"
    assert ep.deep_link == show.deep_link and ep.deep_link_level == "show"


def test_abs_course_library_detection(monkeypatch):
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lc", "name": "课程库", "mediaType": "book"}]})
        if p == "/api/libraries/lc/items":
            return httpx.Response(200, json={"total": 1, "results": [{
                "id": "c1", "media": {"metadata": {"title": "某课程"}}}]})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.items[0].kind == "course"


def test_calibre_fetch_catalog_reads_metadata_db(tmp_path, monkeypatch):
    path = tmp_path / "metadata.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, sort TEXT, pubdate TEXT,
                            timestamp TEXT, last_modified TEXT, series_index REAL);
        CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_authors_link (book INTEGER, author INTEGER);
        CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_series_link (book INTEGER, series INTEGER);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_tags_link (book INTEGER, tag INTEGER);
        CREATE TABLE publishers (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_publishers_link (book INTEGER, publisher INTEGER);
        CREATE TABLE languages (id INTEGER PRIMARY KEY, lang_code TEXT);
        CREATE TABLE books_languages_link (book INTEGER, lang_code INTEGER);
        CREATE TABLE identifiers (book INTEGER, type TEXT, val TEXT);
        CREATE TABLE comments (book INTEGER, text TEXT);
        INSERT INTO books VALUES (7, '三体', 'santi', '2008-01-01', 't', '2026-01-01', 1);
        INSERT INTO authors VALUES (1, '刘慈欣');
        INSERT INTO books_authors_link VALUES (7, 1);
        INSERT INTO series VALUES (1, '地球往事');
        INSERT INTO books_series_link VALUES (7, 1);
        INSERT INTO tags VALUES (1, '科幻');
        INSERT INTO books_tags_link VALUES (7, 1);
        INSERT INTO publishers VALUES (1, '重庆出版社');
        INSERT INTO books_publishers_link VALUES (7, 1);
        INSERT INTO languages VALUES (1, 'zho');
        INSERT INTO books_languages_link VALUES (7, 1);
        INSERT INTO identifiers VALUES (7, 'isbn', '9787536692930');
        INSERT INTO comments VALUES (7, '文革背景的科幻。');
        """
    )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "seven_deck.adapters.calibre._resolve", lambda configured, *fallbacks: str(path)
    )
    st = SimpleNamespace(
        calibre_metadata_db=str(path), calibre_public="https://book.example",
        verify_tls=False,
    )
    got = asyncio.run(CalibreAdapter(st).fetch_catalog(full=True))
    assert got.complete is True
    book = got.items[0]
    assert book.title == "三体"
    assert book.kind == "book"
    assert book.year == 2008
    assert book.series_name == "地球往事"
    assert book.identifiers == {"isbn": "9787536692930"}
    assert book.deep_link == "https://book.example/book/7"
    assert book.contributors[0] == {"role": "author", "name": "刘慈欣",
                                    "source_person_id": ""}


def test_abs_podcast_detail_failure_marks_source_incomplete(monkeypatch):
    """单档详情失败不能让 complete=True，否则旧单集会被误标 missing。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lp", "name": "播客", "mediaType": "podcast"},
            ]})
        if p == "/api/libraries/lp/items":
            return httpx.Response(200, json={"total": 1, "results": [{
                "id": "p1", "updatedAt": 2, "media": {"metadata": {"title": "某播客"}},
            }]})
        if p == "/api/items/p1":
            return httpx.Response(500, text="boom")
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example",
        abs_key="key", abs_user="u1", ting_public="", pod_public="",
        catalog_course_library_ids=(), verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert any(e["phase"] == "episodes" for e in got.errors)
    # 节目本身仍保留；只是不再宣称单集清单完整。
    assert [c.source_item_id for c in got.items] == ["p1"]


def test_calibre_incremental_cursor_is_partial_and_composite(tmp_path, monkeypatch):
    path = tmp_path / "metadata.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, sort TEXT, pubdate TEXT,
                            timestamp TEXT, last_modified TEXT, series_index REAL);
        CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_authors_link (book INTEGER, author INTEGER);
        CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_series_link (book INTEGER, series INTEGER);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_tags_link (book INTEGER, tag INTEGER);
        CREATE TABLE publishers (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_publishers_link (book INTEGER, publisher INTEGER);
        CREATE TABLE languages (id INTEGER PRIMARY KEY, lang_code TEXT);
        CREATE TABLE books_languages_link (book INTEGER, lang_code INTEGER);
        CREATE TABLE identifiers (book INTEGER, type TEXT, val TEXT);
        INSERT INTO books VALUES (7, '旧书', 'old', '2020-01-01', 't', '2026-01-01', NULL);
        INSERT INTO books VALUES (8, '新书', 'new', '2021-01-01', 't', '2026-02-01', NULL);
        """
    )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "seven_deck.adapters.calibre._resolve", lambda configured, *fallbacks: str(path)
    )
    st = SimpleNamespace(
        calibre_metadata_db=str(path), calibre_public="https://book.example",
        verify_tls=False,
    )
    got = asyncio.run(
        CalibreAdapter(st).fetch_catalog(cursor="2026-01-01|7", full=False)
    )
    assert got.complete is True
    assert got.full_snapshot is False
    assert [c.source_item_id for c in got.items] == ["8"]
    assert got.next_cursor == "2026-02-01|8"

    full = asyncio.run(CalibreAdapter(st).fetch_catalog(cursor="2026-01-01|7", full=True))
    assert full.full_snapshot is True
    assert {c.source_item_id for c in full.items} == {"7", "8"}


def test_emby_page_limit_marks_source_incomplete(monkeypatch):
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        start = int(request.url.params.get("StartIndex", "0"))
        return httpx.Response(200, json={
            "Items": [{"Id": f"m{start}", "Name": "某片", "Type": "Movie", "People": []}],
            "TotalRecordCount": 10_000_000,
        })

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert any(e.get("reason") == "page_limit" for e in got.errors)


def test_emby_music_uses_items_endpoint_and_collectionfolder_is_incomplete(monkeypatch):
    """recon 形态：/Users/{uid}/Items 对音乐返回 10 个 CollectionFolder。

    音乐必须走 `/Items?UserId=`；若端点仍被无视，不能让 complete=True，
    否则已有音乐会被误标 missing（评审 P1-2）。
    """
    from seven_deck.adapters import emby as mod

    calls: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append((request.url.path, params))
        include = params.get("IncludeItemTypes")
        if include == "Movie,Series,Episode":
            return httpx.Response(200, json={
                "Items": [{"Id": "m1", "Name": "某片", "Type": "Movie", "People": []}],
                "TotalRecordCount": 1,
            })
        folders = [
            {"Id": f"f{i}", "Name": f"文件夹{i}", "Type": "CollectionFolder"}
            for i in range(10)
        ]
        return httpx.Response(200, json={"Items": folders, "TotalRecordCount": 10})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert any(e.get("reason") == "unexpected_types" for e in got.errors)
    # 影视仍保留；音乐没有被伪造出来
    assert [c.source_item_id for c in got.items] == ["m1"]
    music_calls = [
        (path, params) for path, params in calls
        if params.get("IncludeItemTypes") in {"MusicAlbum", "Audio"}
    ]
    assert music_calls
    assert all(path == "/Items" for path, _ in music_calls)
    assert all(params.get("UserId") == "u1" for _, params in music_calls)


def test_emby_total_record_count_zero_paginates_until_empty(monkeypatch):
    """TotalRecordCount=0 是“未知”而不是“到底”，必须继续翻页（评审 P1-2）。"""
    from seven_deck.adapters import emby as mod

    movie_pages = {
        0: [{"Id": "m1", "Name": "甲", "Type": "Movie", "People": []},
            {"Id": "m2", "Name": "乙", "Type": "Movie", "People": []}],
        2: [{"Id": "m3", "Name": "丙", "Type": "Movie", "People": []}],
        3: [],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        include = params.get("IncludeItemTypes")
        if include == "Movie,Series,Episode":
            start = int(params.get("StartIndex", "0"))
            return httpx.Response(200, json={
                "Items": movie_pages.get(start, []), "TotalRecordCount": 0,
            })
        return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is True
    assert {c.source_item_id for c in got.items} == {"m1", "m2", "m3"}


def test_emby_parent_relations_only_for_episode_and_music_track():
    """Movie/Series 的 ParentId 是库/文件夹，不能当 Catalog 父关系（评审 P1-1）。"""
    from seven_deck.adapters.emby import catalog_from_emby

    st = SimpleNamespace(emby_public="https://emby.example", emby_url="http://emby.test")
    movie = catalog_from_emby(
        {"Id": "m1", "Name": "电影", "Type": "Movie", "ParentId": "library-folder-1"}, st
    )
    series = catalog_from_emby(
        {"Id": "s1", "Name": "剧", "Type": "Series", "ParentId": "library-folder-2"}, st
    )
    episode = catalog_from_emby(
        {"Id": "e1", "Name": "第一集", "Type": "Episode", "SeriesId": "s1",
         "ParentId": "season-1"}, st
    )
    track = catalog_from_emby(
        {"Id": "t1", "Name": "歌", "Type": "Audio", "AlbumId": "al1",
         "ParentId": "artist-1"}, st
    )
    assert movie is not None and movie.parent_source_item_id == ""
    assert series is not None and series.parent_source_item_id == ""
    assert episode is not None and episode.parent_source_item_id == "s1"
    assert track is not None and track.parent_source_item_id == "al1"


# ── 第四轮评审返工：组级/库级完整性（P1-1） ──────────────────────────


def test_emby_reports_all_three_groups_even_when_music_is_empty(monkeypatch):
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "Movie,Series,Episode":
            return httpx.Response(200, json={
                "Items": [{"Id": "m1", "Name": "某片", "Type": "Movie", "People": []}],
                "TotalRecordCount": 1,
            })
        # 音乐两组 200 空：这是 recon 真实见过的形态，组级必须仍可判定。
        return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is True
    assert got.groups == {"video": True, "music_album": True, "music_track": True}
    assert [c.source_item_id for c in got.items] == ["m1"]


def test_emby_one_group_failure_marks_only_that_group(monkeypatch):
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "MusicAlbum":
            return httpx.Response(500, text="boom")
        if include == "Audio":
            return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})
        return httpx.Response(200, json={
            "Items": [{"Id": "m1", "Name": "某片", "Type": "Movie", "People": []}],
            "TotalRecordCount": 1,
        })

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups == {"video": True, "music_album": False, "music_track": True}
    assert [c.source_item_id for c in got.items] == ["m1"]


def test_abs_reports_per_library_completeness(monkeypatch):
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
                {"id": "lp", "name": "播客", "mediaType": "podcast"},
            ]})
        if p == "/api/libraries/lb/items":
            return httpx.Response(500, text="boom")
        if p == "/api/libraries/lp/items":
            return httpx.Response(200, json={"total": 1, "results": [{
                "id": "p1", "updatedAt": 2, "media": {"metadata": {"title": "某播客"}},
            }]})
        if p == "/api/items/p1":
            return httpx.Response(200, json={"media": {"episodes": []}})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example",
        abs_key="key", abs_user="u1", ting_public="", pod_public="",
        catalog_course_library_ids=(), verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups == {"library:lb": False, "library:lp": True}
    assert [c.source_item_id for c in got.items] == ["p1"]


def test_calibre_aux_query_failure_degrades_instead_of_empty_metadata(tmp_path, monkeypatch):
    """辅助表查不到时不能静默把作者/标签更新成空；整组降级保留旧数据。"""
    path = tmp_path / "metadata.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, sort TEXT, pubdate TEXT,
                            timestamp TEXT, last_modified TEXT, series_index REAL);
        INSERT INTO books VALUES (7, '三体', 'santi', '2008-01-01', 't', '2026-01-01', 1);
        """
    )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "seven_deck.adapters.calibre._resolve", lambda configured, *fallbacks: str(path)
    )
    st = SimpleNamespace(
        calibre_metadata_db=str(path), calibre_public="https://book.example",
        verify_tls=False,
    )
    got = asyncio.run(CalibreAdapter(st).fetch_catalog(full=True))
    assert got.complete is False
    assert got.groups == {"book": False}
    assert got.full_snapshot is False
    assert any(e["phase"] == "metadata" for e in got.errors)


def test_emby_detail_failure_degrades_source_instead_of_silently_empty_people(monkeypatch):
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/m1"):
            return httpx.Response(500, text="detail boom")
        include = request.url.params.get("IncludeItemTypes", "")
        if include != "Movie,Series,Episode":
            return httpx.Response(200, json={"Items": [], "TotalRecordCount": 0})
        return httpx.Response(200, json={
            "Items": [{"Id": "m1", "Name": "某片", "Type": "Movie"}],
            "TotalRecordCount": 1,
        })

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
        catalog_emby_detail_limit=10,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["video"] is False
    assert any(e["phase"] == "detail" for e in got.errors)


# ── 第五轮评审返工：非法记录保护 + 半截清单 fail-closed（P1-1/P1-2） ──


def test_emby_empty_title_is_reported_as_invalid_key(monkeypatch):
    """有 id 但标题空：不能静默丢弃，必须把键交给同步层保护（P1-1）。"""
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "Movie,Series,Episode":
            return httpx.Response(200, json={"TotalRecordCount": 2, "Items": [
                {"Id": "m1", "Name": "", "Type": "Movie", "People": []},
                {"Id": "m2", "Name": "正常片", "Type": "Movie", "People": []},
            ]})
        return httpx.Response(200, json={"TotalRecordCount": 0, "Items": []})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is True
    assert got.groups == {"video": True, "music_album": True, "music_track": True}
    assert got.invalid_keys == {("emby", "m1")}
    assert [c.source_item_id for c in got.items] == ["m2"]


def test_emby_partial_page_is_incomplete(monkeypatch):
    """声明 total=2 却只回 1 条后空页：不能当完整快照（P1-2）。"""
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "Movie,Series,Episode":
            start = int(request.url.params.get("StartIndex", "0"))
            return httpx.Response(200, json={
                "TotalRecordCount": 2,
                "Items": ([{"Id": "m1", "Name": "甲", "Type": "Movie", "People": []}]
                          if start == 0 else []),
            })
        return httpx.Response(200, json={"TotalRecordCount": 0, "Items": []})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["video"] is False
    assert any(e.get("reason") == "partial_page" for e in got.errors)
    assert [c.source_item_id for c in got.items] == ["m1"]


def test_emby_pagination_overlap_is_incomplete(monkeypatch):
    """两页重叠（total=4，只出现 m1/m2/m3）：唯一 id 不足，必须冻结该组（P1-1）。"""
    from seven_deck.adapters import emby as mod

    pages = {
        0: [
            {"Id": "m1", "Name": "甲", "Type": "Movie", "People": []},
            {"Id": "m2", "Name": "乙", "Type": "Movie", "People": []},
        ],
        2: [
            {"Id": "m2", "Name": "乙", "Type": "Movie", "People": []},
            {"Id": "m3", "Name": "丙", "Type": "Movie", "People": []},
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "Movie,Series,Episode":
            start = int(request.url.params.get("StartIndex", "0"))
            return httpx.Response(200, json={
                "TotalRecordCount": 4, "Items": pages.get(start, []),
            })
        return httpx.Response(200, json={"TotalRecordCount": 0, "Items": []})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["video"] is False
    assert any(e.get("reason") == "pagination_duplicate" for e in got.errors)
    # 第 2 页在发现重复时就被丢弃，只保留第 1 页的 m1/m2；m4 从未返回。
    assert [c.source_item_id for c in got.items] == ["m1", "m2"]


def test_emby_missing_type_is_invalid_key_and_freezes_group(monkeypatch):
    """影视有 id 但 Type 缺失：逐 key 保护 + 冻结该组，不能静默丢弃（P1-2）。"""
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "Movie,Series,Episode":
            return httpx.Response(200, json={"TotalRecordCount": 3, "Items": [
                {"Id": "m1", "Name": "甲", "Type": "Movie", "People": []},
                {"Id": "m2", "Name": "乙", "People": []},
                {"Id": "m3", "Name": "丙", "Type": "Movie", "People": []},
            ]})
        return httpx.Response(200, json={"TotalRecordCount": 0, "Items": []})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["video"] is False
    assert got.invalid_keys == {("emby", "m2")}
    assert any(e.get("reason") == "invalid_type" for e in got.errors)
    assert [c.source_item_id for c in got.items] == ["m1", "m3"]


def test_emby_music_missing_type_is_invalid_key_and_freezes_group(monkeypatch):
    """音乐有 id 但 Type 缺失：同样逐 key 保护 + 冻结该组（P1-2）。"""
    from seven_deck.adapters import emby as mod

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "MusicAlbum":
            return httpx.Response(200, json={"TotalRecordCount": 2, "Items": [
                {"Id": "al1", "Name": "正常专辑", "Type": "MusicAlbum"},
                {"Id": "al2", "Name": "坏专辑"},
            ]})
        return httpx.Response(200, json={"TotalRecordCount": 0, "Items": []})

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )
    got = asyncio.run(EmbyAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["music_album"] is False
    assert got.invalid_keys == {("emby", "al2")}
    assert any(e.get("reason") == "invalid_type" for e in got.errors)
    assert [c.source_item_id for c in got.items] == ["al1"]


def test_abs_empty_title_is_reported_as_invalid_key(monkeypatch):
    """ABS 有 id 但标题空：同样把键交给同步层（P1-1）。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
            ]})
        if p == "/api/libraries/lb/items":
            return httpx.Response(200, json={"total": 2, "results": [
                {"id": "b1", "media": {"metadata": {"title": ""}}},
                {"id": "b2", "media": {"metadata": {"title": "正常书"}}},
            ]})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is True
    assert got.groups == {"library:lb": True}
    assert got.invalid_keys == {("abs", "b1")}
    assert [c.source_item_id for c in got.items] == ["b2"]


def test_abs_partial_list_is_incomplete(monkeypatch):
    """声明 total=2 却只回 1 条且翻不动：不能当完整快照（P1-2）。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
            ]})
        if p == "/api/libraries/lb/items":
            # 忽略 page/limit，每次只回同一本：没有进展。
            return httpx.Response(200, json={"total": 2, "results": [
                {"id": "b1", "media": {"metadata": {"title": "书甲"}}},
            ]})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["library:lb"] is False
    assert any(e.get("reason") == "partial_list" for e in got.errors)
    assert [c.source_item_id for c in got.items] == ["b1"]


def test_abs_missing_total_fails_closed(monkeypatch):
    """total 缺失按未知处理，不宣称该库完整（P1-2）。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
            ]})
        if p == "/api/libraries/lb/items":
            return httpx.Response(200, json={"results": [
                {"id": "b1", "media": {"metadata": {"title": "书甲"}}},
            ]})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["library:lb"] is False
    assert any(e.get("reason") == "total_unknown" for e in got.errors)


def test_abs_podcast_episodes_missing_degrades_library(monkeypatch):
    """节目详情 200 但 episodes 缺失/形状不对：降级该库，不能当“没有单集”。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lp", "name": "播客", "mediaType": "podcast"},
            ]})
        if p == "/api/libraries/lp/items":
            return httpx.Response(200, json={"total": 1, "results": [
                {"id": "p1", "media": {"metadata": {"title": "某播客"}}},
            ]})
        if p == "/api/items/p1":
            return httpx.Response(200, json={"media": {"metadata": {}}})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["library:lp"] is False
    assert any(e.get("reason") == "episode_unavailable" for e in got.errors)


def test_abs_podcast_show_unavailable_freezes_library(monkeypatch):
    """父节目无法产出记录（标题空）：冻结整库，不能只保护父项（第六轮 P1）。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lp", "name": "播客", "mediaType": "podcast"},
            ]})
        if p == "/api/libraries/lp/items":
            return httpx.Response(200, json={"total": 2, "results": [
                {"id": "p1", "media": {"metadata": {"title": ""}}},
                {"id": "p2", "media": {"metadata": {"title": "另一档播客"}}},
            ]})
        if p == "/api/items/p2":
            return httpx.Response(200, json={"media": {"episodes": [
                {"id": "ep2", "title": "第二期"},
            ]}})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["library:lp"] is False
    assert got.invalid_keys == {("abs", "p1")}
    assert any(e.get("reason") == "show_unavailable" for e in got.errors)
    # 同库正常节目仍产出，证明冻结不是因为“整库为空”误打误撞。
    assert {c.source_item_id for c in got.items} == {"p2", "ep2"}


def test_abs_podcast_episode_element_without_id_freezes_library(monkeypatch):
    """单集元素缺 id / 非对象：无法按 key 保护，冻结该库（第六轮 P1）。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lp", "name": "播客", "mediaType": "podcast"},
            ]})
        if p == "/api/libraries/lp/items":
            return httpx.Response(200, json={"total": 1, "results": [
                {"id": "p1", "media": {"metadata": {"title": "某播客"}}},
            ]})
        if p == "/api/items/p1":
            return httpx.Response(200, json={"media": {"episodes": [
                {"id": "ep2", "title": "第二期"},
                {"title": "缺 id 的一期"},
                "不是对象",
            ]}})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["library:lp"] is False
    assert any(e.get("reason") == "episode_unavailable" for e in got.errors)
    # 这批单集一条都不能写：整库冻结，旧单集由 media_sync 保留。
    assert [c.source_item_id for c in got.items] == ["p1"]


def test_abs_malformed_library_row_freezes_library(monkeypatch):
    """库列表有非对象/缺 id 行：不能靠 total 恰好对上就当完整（第六轮 P2）。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
            ]})
        if p == "/api/libraries/lb/items":
            # total 恰好等于“有 id 的合法行数”，旧实现会当完整快照。
            return httpx.Response(200, json={"total": 1, "results": [
                {"id": "b1", "media": {"metadata": {"title": "书甲"}}},
                {"media": {"metadata": {"title": "缺 id"}}},
                "不是对象",
            ]})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["library:lb"] is False
    assert any(e.get("reason") == "malformed_page" for e in got.errors)
    # 合法行仍要返回，不能因为整库冻结就丢掉本轮可用的元数据。
    assert [c.source_item_id for c in got.items] == ["b1"]


def test_abs_unparseable_book_row_freezes_library(monkeypatch):
    """book 行有 id 但 media 形状坏到无法解析：冻结该库，不能静默丢（同 P1 口径）。"""
    from seven_deck.adapters import abs as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
            ]})
        if p == "/api/libraries/lb/items":
            return httpx.Response(200, json={"total": 2, "results": [
                {"id": "b1", "media": "坏形状"},
                {"id": "b2", "media": {"metadata": {"title": "正常书"}}},
            ]})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )
    got = asyncio.run(AbsAdapter(st).fetch_catalog())
    assert got.complete is False
    assert got.groups["library:lb"] is False
    assert got.invalid_keys == {("abs", "b1")}
    assert any(e.get("reason") == "invalid_record" for e in got.errors)
    assert [c.source_item_id for c in got.items] == ["b2"]


def test_calibre_empty_title_is_reported_as_invalid_key(tmp_path, monkeypatch):
    """Calibre 有 id 但标题空：不能 continue 后当成书已消失（P1-1）。"""
    path = tmp_path / "metadata.db"
    con = sqlite3.connect(path)
    con.executescript(
        """
        CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, sort TEXT, pubdate TEXT,
                            timestamp TEXT, last_modified TEXT, series_index REAL);
        CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_authors_link (book INTEGER, author INTEGER);
        CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_series_link (book INTEGER, series INTEGER);
        CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_tags_link (book INTEGER, tag INTEGER);
        CREATE TABLE publishers (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE books_publishers_link (book INTEGER, publisher INTEGER);
        CREATE TABLE languages (id INTEGER PRIMARY KEY, lang_code TEXT);
        CREATE TABLE books_languages_link (book INTEGER, lang_code INTEGER);
        CREATE TABLE identifiers (book INTEGER, type TEXT, val TEXT);
        CREATE TABLE comments (book INTEGER, text TEXT);
        INSERT INTO books VALUES (7, '', '', '2020-01-01', 't', '2026-01-01', NULL);
        INSERT INTO books VALUES (8, '正常书', '正常书', '2021-01-01', 't', '2026-01-01', NULL);
        """
    )
    con.commit()
    con.close()
    monkeypatch.setattr(
        "seven_deck.adapters.calibre._resolve", lambda configured, *fallbacks: str(path)
    )
    st = SimpleNamespace(
        calibre_metadata_db=str(path), calibre_public="https://book.example",
        verify_tls=False,
    )
    got = asyncio.run(CalibreAdapter(st).fetch_catalog(full=True))
    assert got.complete is True
    assert got.groups == {"book": True}
    assert got.invalid_keys == {("calibre", "7")}
    assert [c.source_item_id for c in got.items] == ["8"]


# ── Calibre-Web 绑定：真实 CW 的登录成功/失败都是 302 ───────────────────
# recon/calibre.md 与设计 §12.2 都写明：POST /login 成功 = 302 + Set-Cookie，
# 失败 = 302 → /login。客户端若自动跟随，会把成功响应跟成不带 Set-Cookie 的
# 200，或把失败跟成 200 登录页，导致绑定误报「没拿到会话」/「登录成功」。


def test_calibre_authenticate_keeps_cookie_from_302_login(monkeypatch):
    from seven_deck.adapters import calibre as mod

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login" and request.method == "GET":
            return httpx.Response(200, text='<input name="csrf_token" value="tok">')
        if request.url.path == "/login" and request.method == "POST":
            return httpx.Response(
                302,
                headers={
                    "Location": "/",
                    "Set-Cookie": "session=signed-token; Path=/; HttpOnly",
                },
            )
        if request.url.path == "/":
            return httpx.Response(200, text="logged in")
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(calibre_url="http://cw.test", verify_tls=False)
    out = asyncio.run(mod.authenticate(st, "tinyseven", "pw"))
    assert out["token"] == "signed-token"
    assert out["user_id"] == "tinyseven"


def test_calibre_authenticate_rejects_302_back_to_login(monkeypatch):
    from seven_deck.adapters import calibre as mod
    from seven_deck.adapters.base import AuthError

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login" and request.method == "GET":
            return httpx.Response(200, text='<input name="csrf_token" value="tok">')
        if request.url.path == "/login" and request.method == "POST":
            return httpx.Response(
                302,
                headers={
                    "Location": "/",
                    "Set-Cookie": "session=stale-token; Path=/; HttpOnly",
                },
            )
        if request.url.path == "/":
            # 会话不认：真实 CW 会 302 回 /login
            return httpx.Response(302, headers={"Location": "/login"})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(calibre_url="http://cw.test", verify_tls=False)
    with pytest.raises(AuthError):
        asyncio.run(mod.authenticate(st, "tinyseven", "pw"))


def test_calibre_check_session_treats_login_redirect_as_expired(monkeypatch):
    from seven_deck.adapters import calibre as mod

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/":
            if "session=good" in (request.headers.get("cookie") or ""):
                return httpx.Response(200, text="tinyseven home")
            return httpx.Response(302, headers={"Location": "/login"})
        return httpx.Response(404)

    _patch(monkeypatch, mod, handler)
    st = SimpleNamespace(calibre_url="http://cw.test", verify_tls=False)
    assert asyncio.run(mod.check_session(st, "good")) is True
    # 过期会话：真实 CW 302 → /login；跟随成 200 登录页会误报「仍有效」。
    assert asyncio.run(mod.check_session(st, "stale")) is False
