# -*- coding: utf-8 -*-
"""音乐库按发行年份筛选（decisions/0079）。

适配器层用录制样本 + 假 HTTP，不打真网；路由层固定适配器返回值，
只验证参数、权限、错误形状与计数契约。
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from seven_deck import users, vault
from seven_deck.adapters import emby
from seven_deck.main import create_app

EMBY_UID = "emby-year-1"
EMBY_UID_2 = "emby-year-2"

AUDIO = [
    {"Id": "t2009a", "Name": "A", "Album": "Album09", "Artists": ["Artist A"],
     "ProductionYear": 2009, "RunTimeTicks": 2453000000, "IndexNumber": 1,
     "ParentIndexNumber": 1, "ImageTags": {"Primary": "tag"}},
    {"Id": "t2009b", "Name": "B", "Album": "Album09", "Artists": [{"Name": "Artist B"}],
     "ProductionYear": "2009", "RunTimeTicks": 1800000000, "IndexNumber": 2,
     "ParentIndexNumber": 1},
    {"Id": "t2010", "Name": "C", "Album": "Album10", "Artists": ["Artist A"],
     "ProductionYear": 2010, "RunTimeTicks": 1000000000, "IndexNumber": 1,
     "ParentIndexNumber": 1},
    # 专辑 Album09 有 2009，但曲目自己没年份：仍归未标注，不回退专辑年份
    {"Id": "tmissing", "Name": "D", "Album": "Album09", "Artists": ["Artist A"]},
    {"Id": "tzero", "Name": "E", "Album": "Misc", "Artists": ["Artist A"],
     "ProductionYear": 0},
    {"Id": "tbad", "Name": "F", "Album": "Misc", "Artists": ["Artist A"],
     "ProductionYear": "abc"},
]

ALBUMS = [
    {"Id": "a2009", "Name": "Album09", "AlbumArtists": [{"Name": "Artist A"}],
     "ProductionYear": 2009, "ChildCount": 2, "DateCreated": "2020-01-01T00:00:00Z"},
    {"Id": "a2010", "Name": "Album10", "AlbumArtists": [{"Name": "Artist A"}],
     "ProductionYear": "2010", "ChildCount": 1, "DateCreated": "2021-01-01T00:00:00Z"},
    {"Id": "aunknown", "Name": "Misc", "AlbumArtists": [{"Name": "Artist A"}],
     "ChildCount": 2, "DateCreated": "2019-01-01T00:00:00Z"},
    {"Id": "azero", "Name": "Zero", "AlbumArtists": [{"Name": "Artist A"}],
     "ProductionYear": 0, "ChildCount": 0, "DateCreated": "2018-01-01T00:00:00Z"},
]


class _Resp:
    def __init__(self, payload: dict, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> dict:
        return self._payload


class _Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


def _install_api(monkeypatch, handler) -> None:
    st = SimpleNamespace(
        emby_url="http://emby.test",
        emby_public="http://emby.public",
        emby_key="test-key",
        emby_user="",
    )
    monkeypatch.setattr(emby, "_settings", lambda: st)
    monkeypatch.setattr(emby, "make_client", lambda _st: _Client())

    async def fake_retry(client, url, **kwargs):
        return handler(url, kwargs)

    monkeypatch.setattr(emby, "get_retry", fake_retry)
    emby._YEAR_INDEX.clear()
    emby._YEAR_LOCKS.clear()


def _library_handler(clamp: int = 2, total_override: int | None = None, include_total: bool = True):
    """模拟 Emby：按 UserId 分库，并把 Limit 夹到 clamp（验证分页推进）。"""

    def handle(url: str, kwargs: dict) -> _Resp:
        params = kwargs.get("params") or {}
        uid = str(params.get("UserId") or "")
        typ = str(params.get("IncludeItemTypes") or "")
        start = int(params.get("StartIndex") or 0)
        limit = max(1, min(int(params.get("Limit") or 1), clamp))
        if uid == EMBY_UID_2:
            rows = [{"Id": "u2t", "Name": "Only", "Album": "Other",
                     "Artists": ["X"], "ProductionYear": 2011}]
            albums = [{"Id": "u2a", "Name": "Other", "AlbumArtists": [{"Name": "X"}],
                       "ProductionYear": 2011, "ChildCount": 1}]
        else:
            rows = AUDIO
            albums = ALBUMS
        source = rows if typ == "Audio" else albums
        total = total_override if total_override is not None else len(source)
        payload = {"Items": source[start : start + limit]}
        if include_total:
            payload["TotalRecordCount"] = total
        return _Resp(payload)

    return handle


@pytest.fixture(autouse=True)
def _clear_year_cache():
    emby._YEAR_INDEX.clear()
    emby._YEAR_LOCKS.clear()
    yield
    emby._YEAR_INDEX.clear()
    emby._YEAR_LOCKS.clear()


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        (2009, 2009),
        ("2009", 2009),
        (" 2009 ", 2009),
        (None, None),
        (0, None),
        (-1, None),
        (0.5, None),
        ("abc", None),
        ("", None),
        (True, None),
        (10000, None),
        ("１", None),
        ("1" * 4301, None),
        ("1" * 5000, None),
    ],
)
def test_year_of_normalizes_to_int_or_none(raw, want):
    assert emby._year_of({"ProductionYear": raw}) == want


@pytest.mark.parametrize(
    "raw",
    ["", " ", " 2009 ", "20 09", "-1", "+2009", "1.5", "abc", "1" * 4301],
)
def test_filter_year_rejects_invalid_without_overflow(raw):
    with pytest.raises(emby.MusicError):
        emby._filter_year(raw)


def test_track_row_only_exposes_contract_fields():
    row = emby._track_row(AUDIO[0], "http://emby.public")
    assert set(row) == {"ref", "title", "artist", "album", "year", "dur", "image"}
    assert row["year"] == 2009
    assert row["artist"] == "Artist A"
    assert row["dur"] == 245.3
    for raw_name in ("ProductionYear", "RunTimeTicks", "Artists", "AlbumId"):
        assert raw_name not in row


def test_years_and_tracks_filter_without_album_fallback(monkeypatch):
    _install_api(monkeypatch, _library_handler())

    years = asyncio.run(emby.music_years(EMBY_UID))
    assert years["years"] == [
        {"year": 2010, "tracks": 1, "albums": 1},
        {"year": 2009, "tracks": 2, "albums": 1},
    ]
    assert years["unknown"] == {"tracks": 3, "albums": 2}
    assert years["total"] == {"tracks": 6, "albums": 4}

    first = asyncio.run(emby.music_tracks(2009, 1, 0, EMBY_UID))
    second = asyncio.run(emby.music_tracks(2009, 1, 1, EMBY_UID))
    assert first["total"] == 2 and second["total"] == 2
    assert len(first["items"]) == 1 and len(second["items"]) == 1
    assert {first["items"][0]["ref"], second["items"][0]["ref"]} == {"t2009a", "t2009b"}

    past_end = asyncio.run(emby.music_tracks(2009, 10, 99, EMBY_UID))
    assert past_end["items"] == []
    assert past_end["total"] == 2

    unknown = asyncio.run(emby.music_tracks("unknown", 10, 0, EMBY_UID))
    assert unknown["year"] is None
    assert unknown["total"] == 3
    assert {row["ref"] for row in unknown["items"]} == {"tmissing", "tzero", "tbad"}
    assert all(row["year"] is None for row in unknown["items"])
    assert "tmissing" in {row["ref"] for row in unknown["items"]}  # 不拿专辑年份回退

    everything = asyncio.run(emby.music_tracks("all", 10, 0, EMBY_UID))
    assert [row["year"] for row in everything["items"]] == [2010, 2009, 2009, None, None, None]


def test_album_year_filter_and_all_compatibility(monkeypatch):
    _install_api(monkeypatch, _library_handler())

    page = asyncio.run(emby.music_albums_page(50, 0, "SortName", EMBY_UID, 2009))
    assert page["year"] == 2009 and page["total"] == 1
    assert [row["ref"] for row in page["items"]] == ["a2009"]

    unknown = asyncio.run(emby.music_albums_page(50, 0, "SortName", EMBY_UID, "unknown"))
    assert unknown["year"] is None and unknown["total"] == 2
    assert {row["ref"] for row in unknown["items"]} == {"aunknown", "azero"}

    all_page = asyncio.run(emby.music_albums_page(2, 0, "SortName", EMBY_UID, "all"))
    assert all_page["year"] == "all" and all_page["total"] == 4
    assert len(all_page["items"]) == 2

    legacy = asyncio.run(emby.music_albums(2, 0, "SortName", EMBY_UID))
    assert len(legacy) == 2


def test_all_albums_total_uses_separate_count_request(monkeypatch):
    """页面不返回 TotalRecordCount 时，必须单独发 count 请求拿真实总数。"""

    def handler(url: str, kwargs: dict) -> _Resp:
        params = kwargs.get("params") or {}
        if int(params.get("Limit") or 0) == 1:
            return _Resp({"Items": ALBUMS[:1], "TotalRecordCount": 4})
        return _Resp({"Items": ALBUMS[:2]})  # 第一页故意不给总数

    _install_api(monkeypatch, handler)
    page = asyncio.run(emby.music_albums_page(2, 0, "SortName", EMBY_UID, "all"))
    assert page["total"] == 4, "不能把当前页长度当全量总数"
    assert len(page["items"]) == 2
    assert page["total"] > len(page["items"])


def test_all_albums_total_falls_back_to_scanned_index_when_count_also_missing(monkeypatch):
    """计数接口也不给总数时，退回按 uid 的全库索引（分页探测到末尾）。"""
    _install_api(monkeypatch, _library_handler(include_total=False))

    page = asyncio.run(emby.music_albums_page(2, 0, "SortName", EMBY_UID, "all"))
    assert page["total"] == 4
    assert len(page["items"]) == 2
    assert emby._YEAR_INDEX[EMBY_UID]["total"]["albums"] == 4


def test_year_index_is_isolated_by_emby_user(monkeypatch):
    calls = {"n": 0}
    handler = _library_handler()

    def counting(url, kwargs):
        calls["n"] += 1
        return handler(url, kwargs)

    _install_api(monkeypatch, counting)

    one = asyncio.run(emby.music_years(EMBY_UID))
    two = asyncio.run(emby.music_years(EMBY_UID_2))
    assert one["total"]["tracks"] == 6
    assert two["total"]["tracks"] == 1
    assert set(emby._YEAR_INDEX) == {EMBY_UID, EMBY_UID_2}

    before = calls["n"]
    again = asyncio.run(emby.music_years(EMBY_UID))
    assert again["total"] == one["total"]
    assert calls["n"] == before, "TTL 内应复用缓存，不重复扫描"


def test_scan_reads_all_even_when_server_clamps_limit_and_hides_total(monkeypatch):
    _install_api(monkeypatch, _library_handler(include_total=False))

    years = asyncio.run(emby.music_years(EMBY_UID))
    assert years["total"] == {"tracks": 6, "albums": 4}
    assert years["years"] == [
        {"year": 2010, "tracks": 1, "albums": 1},
        {"year": 2009, "tracks": 2, "albums": 1},
    ]


def test_scan_treats_zero_total_with_items_as_unknown(monkeypatch):
    """Emby 把未知总数写成 0 时，不能误判成 incomplete；继续翻到空页并数全。"""
    _install_api(monkeypatch, _library_handler(total_override=0))

    years = asyncio.run(emby.music_years(EMBY_UID))
    assert years["total"] == {"tracks": 6, "albums": 4}
    assert emby._YEAR_INDEX[EMBY_UID]["total"]["tracks"] == 6


@pytest.mark.parametrize(
    "claimed_total",
    [99, 1],
    ids=["claimed-greater-than-actual", "claimed-less-than-actual"],
)
def test_scan_total_mismatch_is_reported_and_does_not_cache(monkeypatch, claimed_total):
    """宣称总数 > 实际、宣称总数 < 实际都必须报错且不写缓存（D4）。"""
    _install_api(monkeypatch, _library_handler(total_override=claimed_total))

    with pytest.raises(emby.MusicError) as caught:
        asyncio.run(emby.music_years(EMBY_UID))
    message = str(caught.value)
    assert "music_scan_incomplete" in message
    assert f"claimed={claimed_total}" in message
    assert "actual=" in message
    assert emby._YEAR_INDEX == {}


# ── 路由层 ────────────────────────────────────────────────────────

@pytest.fixture()
def client(monkeypatch):
    users.add_user("yearmelody", "pass1234")
    c = TestClient(create_app(mcp_token=""))
    c.__enter__()
    r = c.post("/api/login", json={"name": "yearmelody", "password": "pass1234"})
    assert r.status_code == 200
    monkeypatch.setattr(
        vault,
        "get_credential",
        lambda uid, svc: {"token_user_id": EMBY_UID} if svc == "emby" else None,
    )
    yield c
    c.__exit__(None, None, None)


def _fake_routes(monkeypatch):
    seen = []

    async def years(user_id=""):
        assert user_id == EMBY_UID
        return {"years": [{"year": 2009, "tracks": 7, "albums": 2}],
                "unknown": {"tracks": 1, "albums": 1},
                "total": {"tracks": 8, "albums": 3}}

    async def tracks(year="all", limit=100, start=0, user_id=""):
        assert user_id == EMBY_UID
        seen.append(("tracks", year, limit, start))
        return {"year": None if year == "unknown" else year,
                "total": 7,
                "items": [{"ref": "t1", "title": "歌", "artist": "人", "album": "辑",
                           "year": 2009 if year != "unknown" else None, "dur": 1.5,
                           "image": ""}]}

    async def albums_page(limit=120, start=0, sort="SortName", user_id="", year="all"):
        assert user_id == EMBY_UID
        seen.append(("albums", year, limit, start, sort))
        return {"year": None if year == "unknown" else year,
                "total": 2,
                "items": [{"ref": "a1", "title": "辑", "sub": "人",
                           "year": 2009 if year != "unknown" else None,
                           "image": "", "count": 1}]}

    monkeypatch.setattr(emby, "music_years", years)
    monkeypatch.setattr(emby, "music_tracks", tracks)
    monkeypatch.setattr(emby, "music_albums_page", albums_page)
    return seen


def test_routes_return_year_total_and_items(client, monkeypatch):
    seen = _fake_routes(monkeypatch)

    years = client.get("/api/music/years")
    assert years.status_code == 200
    assert years.json()["total"] == {"tracks": 8, "albums": 3}

    page = client.get("/api/music/tracks?year=2009&limit=50&start=0")
    assert page.status_code == 200
    body = page.json()
    assert body["year"] == 2009 and body["total"] == 7 and body["limit"] == 50
    assert body["items"][0]["year"] == 2009
    assert ("tracks", 2009, 50, 0) in seen

    unknown = client.get("/api/music/tracks?year=unknown")
    assert unknown.status_code == 200
    assert unknown.json()["year"] is None

    omitted = client.get("/api/music/tracks")
    assert omitted.status_code == 200
    assert omitted.json()["year"] == "all"

    album = client.get("/api/music/albums?year=2009")
    assert album.status_code == 200
    assert album.json()["year"] == 2009 and album.json()["total"] == 2

    legacy = client.get("/api/music/albums")
    assert legacy.status_code == 200
    assert legacy.json()["year"] == "all"


@pytest.mark.parametrize(
    "raw",
    [
        pytest.param("0", id="zero"),
        pytest.param("-1", id="negative"),
        pytest.param("abc", id="non-numeric"),
        pytest.param("10000", id="too-large"),
        pytest.param("1.5", id="decimal"),
        pytest.param("", id="empty"),
        pytest.param("   ", id="blank"),
        pytest.param(" 2009 ", id="surrounding-spaces"),
        pytest.param("20 09", id="internal-space"),
        pytest.param("1" * 4301, id="4301-digits"),
        pytest.param("1" * 5000, id="5000-digits"),
    ],
)
def test_bad_year_is_400_not_500(client, monkeypatch, raw):
    _fake_routes(monkeypatch)
    for path in ("/api/music/tracks", "/api/music/albums"):
        r = client.get(path, params={"year": raw})
        assert r.status_code == 400, f"{path} -> {r.status_code}"
        body = r.json()
        assert body["error"] == "bad_year"
        assert body.get("detail") and "year" in body["detail"], "400 必须说明哪里不合法"


def test_limit_and_start_bounds_are_422(client, monkeypatch):
    _fake_routes(monkeypatch)
    assert client.get("/api/music/tracks?limit=201").status_code == 422
    assert client.get("/api/music/tracks?start=-1").status_code == 422


def test_upstream_failure_is_ok_false_not_500(client, monkeypatch):
    _fake_routes(monkeypatch)

    async def boom(*args, **kwargs):
        raise emby.MusicError("music_unavailable")

    monkeypatch.setattr(emby, "music_tracks", boom)
    r = client.get("/api/music/tracks?year=2009")
    assert r.status_code == 200
    assert r.json() == {"ok": False, "error": "music_unavailable"}


def test_unbound_user_is_blocked_for_new_routes(client, monkeypatch):
    _fake_routes(monkeypatch)
    monkeypatch.setattr(vault, "get_credential", lambda uid, svc: None)
    for path in ("/api/music/years", "/api/music/tracks"):
        r = client.get(path)
        assert r.status_code == 403
        assert r.json()["error"] == "emby_not_bound"


def test_unauthenticated_is_401(monkeypatch):
    _fake_routes(monkeypatch)
    c = TestClient(create_app(mcp_token=""))
    c.__enter__()
    try:
        for path in ("/api/music/years", "/api/music/tracks"):
            assert c.get(path).status_code == 401
    finally:
        c.__exit__(None, None, None)
