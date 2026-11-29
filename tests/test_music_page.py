"""音乐页接口的回归测试（decisions/0077）。

重点不是覆盖业务细节，而是**拦住那一类「路由里用了变量却没定义」的错**：
0077 把 `user` 传进适配器时漏了三处赋值，线上表现是首页「音乐库连不上」，
单测却能全绿。这里把每个路由都打一遍，任何 NameError/签名错误都会 500。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import users, vault
from seven_deck.adapters import emby
from seven_deck.main import create_app

EMBY_UID = "emby-user-1"


@pytest.fixture()
def client(monkeypatch):
    users.add_user("melody", "pass1234")
    c = TestClient(create_app(mcp_token=""))
    c.__enter__()
    r = c.post("/api/login", json={"name": "melody", "password": "pass1234"})
    assert r.status_code == 200
    yield c
    c.__exit__(None, None, None)


def _fake_adapter(monkeypatch):
    rows = [{"ref": "a1", "title": "专辑", "sub": "艺人", "year": 2000, "image": "", "count": 1}]

    async def albums(limit=120, start=0, sort="SortName", user_id=""):
        assert user_id == EMBY_UID, "必须按登录人的 Emby 身份取数"
        return rows

    async def albums_page(limit=120, start=0, sort="SortName", user_id="", year="all"):
        assert user_id == EMBY_UID, "必须按登录人的 Emby 身份取数"
        return {"year": "all" if year == "all" else year, "total": len(rows), "items": rows}

    async def years(user_id=""):
        assert user_id == EMBY_UID
        return {"years": [{"year": 2000, "tracks": 1, "albums": 1}],
                "unknown": {"tracks": 0, "albums": 0},
                "total": {"tracks": 1, "albums": 1}}

    async def tracks(year="all", limit=100, start=0, user_id=""):
        assert user_id == EMBY_UID
        return {"year": None if year == "unknown" else year,
                "total": 1,
                "items": [{"ref": "t1", "title": "歌", "artist": "艺人", "album": "专辑",
                           "year": 2000, "dur": 3.0, "image": ""}]}

    async def artists(limit=120, user_id=""):
        assert user_id == EMBY_UID
        return [{"ref": "ar1", "title": "艺人", "sub": "艺人", "image": ""}]

    async def album(album_id, user_id=""):
        assert user_id == EMBY_UID
        return {"ref": album_id, "title": "专辑", "sub": "艺人", "image": "", "tracks": [], "count": 0}

    async def artist_albums(artist_id, limit=120, user_id=""):
        assert user_id == EMBY_UID
        return []

    async def search(q, limit=12, user_id=""):
        assert user_id == EMBY_UID
        return []

    async def recent(user_id="", limit=50):
        assert user_id == EMBY_UID
        return []

    async def user_info(user_id=""):
        return {"id": EMBY_UID, "name": "melody", "image": ""}

    for name, fn in {
        "music_albums": albums,
        "music_albums_page": albums_page,
        "music_years": years,
        "music_tracks": tracks,
        "music_artists": artists,
        "music_album": album,
        "music_artist_albums": artist_albums,
        "music_search": search,
        "music_recent": recent,
        "music_user": user_info,
    }.items():
        monkeypatch.setattr(emby, name, fn)


def _bind(monkeypatch):
    monkeypatch.setattr(
        vault,
        "get_credential",
        lambda uid, svc: {"token_user_id": EMBY_UID} if svc == "emby" else None,
    )


def test_every_music_route_works_when_bound(client, monkeypatch):
    _bind(monkeypatch)
    _fake_adapter(monkeypatch)

    for path in [
        "/api/music/years",
        "/api/music/tracks",
        "/api/music/albums?year=2000",
        "/api/music/albums",
        "/api/music/artists",
        "/api/music/albums/a1",
        "/api/music/artists/ar1/albums",
        "/api/music/search?q=x",
        "/api/music/playlists",
        "/api/music/favorites",
        "/api/music/recent",
        "/api/music/context",
    ]:
        r = client.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code} {r.text[:200]}"


def test_unbound_user_is_blocked(client, monkeypatch):
    monkeypatch.setattr(vault, "get_credential", lambda uid, svc: None)
    _fake_adapter(monkeypatch)

    r = client.get("/api/music/albums")
    assert r.status_code == 403
    assert r.json()["error"] == "emby_not_bound"

    # context 例外：页面要靠它判断「没绑」并显示登录表单
    r = client.get("/api/music/context")
    assert r.status_code == 200
    assert r.json()["bound"] is False
