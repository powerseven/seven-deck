"""页面内播放器（decisions/0039）：适配层归一、glue 的门与转发、进度写回。

全部用假客户端，不打真网（与 conftest 的 no_real_services 一致）。
"""

from __future__ import annotations

import asyncio
import json
import os

import pytest

from seven_deck import player
from seven_deck.adapters import abs as abs_audio
from seven_deck.adapters import emby as emby_audio
from seven_deck.config import settings


class R:
    def __init__(self, data, status=200):
        self._d = data
        self.status_code = status
        self.headers = {}

    def json(self):
        return self._d


class C:
    """按 URL 子串路由的假 httpx 客户端（够 adapters 的用法就行）。"""

    def __init__(self, routes):
        self.routes = routes

    async def get(self, url, headers=None, **kw):
        for key, val in self.routes.items():
            if key in url:
                if isinstance(val, int):
                    return R({}, val)
                return R(val)
        return R({}, 404)

    async def patch(self, url, headers=None, json=None):
        self.patched = (url, headers, json)
        return R({}, 200)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


@pytest.fixture
def abs_env(monkeypatch):
    monkeypatch.setattr(settings, "abs_url", "http://abs.test")
    monkeypatch.setattr(settings, "abs_key", "admin-key")
    monkeypatch.setattr(settings, "abs_user", "u-continue")
    monkeypatch.setattr(settings, "abs_root_key", "")


@pytest.fixture
def emby_env(monkeypatch):
    monkeypatch.setattr(settings, "emby_url", "http://emby.test")
    monkeypatch.setattr(settings, "emby_key", "emby-admin-key")
    monkeypatch.setattr(settings, "emby_user", "u-emby")


# ── ABS：轨道表、进度起点、写回 ────────────────────────────────────

def test_abs_audio_item_builds_tracks_and_current(abs_env, monkeypatch):
    monkeypatch.setattr(
        abs_audio,
        "make_client",
        lambda st, **kw: C(
            {
                "/api/items/i-abc": {
                    "media": {
                        "metadata": {"title": "书"},
                        "audioFiles": [
                            {"ino": "11", "duration": 100.0},
                            {"ino": "22", "duration": 250.0},
                        ],
                    }
                },
                "/api/users/": {
                    "mediaProgress": [{"libraryItemId": "i-abc", "currentTime": 130.4}]
                },
            }
        ),
    )
    item = asyncio.run(abs_audio.audio_item("i-abc"))
    assert len(item["tracks"]) == 2
    assert item["tracks"][0]["arr"] == 0.0
    assert item["tracks"][1]["arr"] == 100.0  # 第二轨从第 100 秒起
    assert item["total"] == 350.0
    assert item["current_sec"] == 130.4  # 与继续卡同一个人的进度
    assert item["can_sync"] is False  # 没配继续卡用户的 key，不能写
    assert item["auth"]["Authorization"] == "Bearer admin-key"
    # 协议字段不出适配器：外面看到的是中性名字 + 上游地址
    assert set(item["tracks"][0].keys()) == {"index", "dur", "arr", "url"}


def test_abs_audio_item_episode_uses_episode_path(abs_env, monkeypatch):
    seen = {}

    async def fake_get(self, url, headers=None, **kw):
        seen["url"] = url
        if "/episode/ep-1" in url:
            return R({"media": {"audioFile": {"ino": "77", "duration": 600.0}}})
        return R({}, 404)

    fake_client = type(
        "C2",
        (C,),
        {"get": fake_get},
    )

    monkeypatch.setattr(abs_audio, "make_client", lambda st, **kw: fake_client({}))
    item = asyncio.run(abs_audio.audio_item("i-abc", "ep-1"))
    assert "/api/items/i-abc/episode/ep-1" in seen["url"]
    assert len(item["tracks"]) == 1 and item["tracks"][0]["dur"] == 600.0
    assert item["current_sec"] == 0.0


def test_abs_save_progress_needs_root_key(abs_env, monkeypatch):
    async def boom(*a, **kw):
        raise AssertionError("没 key 不该发请求")

    svc = type("S", (), {"patch": boom, "__aenter__": None, "__aexit__": None})
    assert asyncio.run(abs_audio.save_progress("i-abc", 10, 100)) is False


def test_abs_save_progress_uses_continue_user(abs_env, monkeypatch):
    c = C({})
    c.patched = None

    async def patch(self, url, headers=None, json=None):
        self.patched = (url, headers, json)
        return R({}, 200)

    monkeypatch.setattr(settings, "abs_root_key", "root-key")
    monkeypatch.setattr(abs_audio, "make_client", lambda st, **kw: c)
    saved = asyncio.run(abs_audio.save_progress("i-abc", 22.0, 350.0))
    assert saved is True
    url, headers, body = c.patched
    assert "/api/me/progress/i-abc" in url and "/episode/" not in url
    assert "root-key" in headers["Authorization"]
    assert abs(body["progress"] - 0.0629) < 0.001  # 22 / 350，写的是继续卡那个人


# ── Emby：源地址与鉴权 ────────────────────────────────────────────

def test_emby_audio_item_native_passthrough(emby_env, monkeypatch):
    monkeypatch.setattr(
        emby_audio,
        "make_client",
        lambda st, **kw: C(
            {
                "/Items": {
                    "Items": [
                        {
                            "Id": "111554",
                            "Name": "歌",
                            "Container": "flac",
                            "MediaSources": [{"Container": "flac"}],
                            "RunTimeTicks": 2_100_000_000,  # 210 s
                        }
                    ]
                }
            }
        ),
    )
    item = asyncio.run(emby_audio.audio_item("111554"))
    # 实测坑：/Audio/* 要过 ffmpeg 且偶发 500；原文件端点 Download 才稳
    assert "/Items/111554/Download" in item["tracks"][0]["url"]
    assert "api_key=emby-admin-key" in item["tracks"][0]["url"]
    assert item["auth"] == {}  # 静态端点：query 带 key 即可，不打转码头
    assert item["tracks"][0]["dur"] == 210.0
    assert item["can_sync"] is False


def test_emby_audio_item_container_is_irrelevant(emby_env, monkeypatch):
    """不管容器是什么格式，都走原文件端点（实测 ffmpeg 路径不稳）。"""
    monkeypatch.setattr(
        emby_audio,
        "make_client",
        lambda st, **kw: C(
            {
                "/Items": {
                    "Items": [
                        {
                            "Id": "222",
                            "Name": "歌",
                            "Container": "alac",
                            "MediaSources": [{"Container": "alac"}],
                        }
                    ]
                }
            }
        ),
    )
    item = asyncio.run(emby_audio.audio_item("222"))
    assert "/Items/222/Download" in item["tracks"][0]["url"]
    assert "api_key=emby-admin-key" in item["tracks"][0]["url"]
    assert item["auth"] == {}


# ── glue：resolve / stream / save ────────────────────────────────

def test_resolve_rejects_bad_ids(monkeypatch):
    monkeypatch.setattr(player.abs_audio, "audio_item", _fail)
    out = asyncio.run(player.resolve("abs", "观念; DROP", ""))
    assert out["ok"] is False
    out = asyncio.run(player.resolve("nope", "i-abc", ""))
    assert out["ok"] is False


def _fail(*a, **kw):
    raise AssertionError("校验挡住了就不该往上走")


def test_resolve_strips_upstream_auth_and_url(monkeypatch):
    """0050：适配器给的 `auth`/`url` 是后端取流用的，一个字都不出门。

    回归的是一次真实泄漏：resolve 曾把 ABS 管理员的 Bearer 令牌原样发给
    任意登录用户（`/api/player/abs/<id>` 的响应体里就是 `ABS_API_KEY`）。
    """
    async def fake(ref, episode_id=""):
        return {
            "tracks": [{"index": 1, "dur": 100.0, "arr": 0.0,
                        "url": "http://192.168.31.231:13378/api/items/i-abc/file/9"}],
            "auth": {"Authorization": "Bearer admin-key"},
            "total": 100.0, "current_sec": 3.0, "can_sync": True,
        }

    monkeypatch.setattr(player.abs_audio, "audio_item", fake)
    out = asyncio.run(player.resolve("abs", "i-abc", ""))
    # 页面要的还是都在
    assert out["ok"] is True and out["can_sync"] is True
    assert out["total"] == 100.0 and out["current_sec"] == 3.0
    assert out["tracks"] == [{"index": 1, "dur": 100.0, "arr": 0.0}]
    # 不该出门的一个都不剩
    assert "auth" not in out
    blob = json.dumps(out)
    assert "admin-key" not in blob and "192.168.31.231" not in blob


def test_resolve_strips_emby_api_key(monkeypatch):
    """Emby 那条更糟：key 是拼在 url 的 query 里的，而且 url 是内网地址。"""
    async def fake(ref, user_id=""):
        return {
            "tracks": [{"index": 1, "dur": 200.0, "arr": 0.0,
                        "url": "http://emby.test/Items/111554/Download?api_key=emby-admin-key"}],
            "total": 200.0, "current_sec": None, "can_sync": False, "auth": {},
        }

    monkeypatch.setattr(player.emby_audio, "audio_item", fake)
    out = asyncio.run(player.resolve("emby", "111554", ""))
    assert out["tracks"] == [{"index": 1, "dur": 200.0, "arr": 0.0}]
    blob = json.dumps(out)
    assert "api_key" not in blob and "emby-admin-key" not in blob


def test_emby_playback_uses_current_member_when_family_uid_empty(monkeypatch):
    """只按成员绑定、没配 EMBY_USER_ID 时也要能播放（评审 P2-2）。"""
    from seven_deck.services import accounts

    st = player.settings
    monkeypatch.setattr(st, "emby_user", "", raising=False)
    monkeypatch.setattr(st, "emby_url", "http://emby.internal", raising=False)
    monkeypatch.setattr(st, "emby_key", "key", raising=False)
    monkeypatch.setattr(accounts, "binding_of", lambda user: {"emby": "me-uid"})

    seen: list[str] = []

    async def fake(ref, user_id=""):
        seen.append(user_id)
        return {
            "tracks": [{"index": 1, "dur": 200.0, "arr": 0.0,
                        "url": "http://emby.test/Items/111554/Download?api_key=k"}],
            "total": 200.0, "current_sec": None, "can_sync": False, "auth": {},
        }

    monkeypatch.setattr(player.emby_audio, "audio_item", fake)
    out = asyncio.run(player.resolve("emby", "111554", "", {"id": "u1"}))
    assert out["ok"] is True
    assert seen == ["me-uid"]


def test_player_route_body_carries_no_upstream_key(monkeypatch):
    """走真路由再验一遍：登录用户拿到的 HTTP 响应体里没有上游密钥。

    上面两条验的是 `resolve()` 的返回值，这条验的是浏览器实际收到的字节
    ——泄漏就是在这一层发生的。
    """
    from fastapi.testclient import TestClient

    from seven_deck import users
    from seven_deck.main import create_app

    async def fake(ref, episode_id=""):
        return {
            "tracks": [{"index": 1, "dur": 100.0, "arr": 0.0, "url": "http://abs.test/f"}],
            "auth": {"Authorization": "Bearer SUPER-SECRET-ABS-KEY"},
            "total": 100.0, "current_sec": 0.0, "can_sync": False,
        }

    monkeypatch.setattr(player.abs_audio, "audio_item", fake)
    users.add_user("七七", "pass123456", role="admin")
    c = TestClient(create_app(mcp_token=""))
    assert c.post("/api/login", json={"name": "七七", "password": "pass123456"}).status_code == 200

    r = c.get("/api/player/abs/i-abc")
    assert r.status_code == 200
    assert "SUPER-SECRET-ABS-KEY" not in r.text
    assert r.json()["tracks"][0] == {"index": 1, "dur": 100.0, "arr": 0.0}


class Upstream:
    status_code = 206
    headers = {
        "Content-Type": "audio/mpeg",
        "Content-Range": "bytes 0-99/100",
        "Server": "upstream-only",
    }

    def __init__(self):
        self.closed = False

    async def aiter_raw(self):
        yield b"x"

    async def aclose(self):
        self.closed = True


class FakeClient:
    def __init__(self):
        self.got = None
        self.up = None

    def build_request(self, method, url, headers=None):
        self.got = (method, url, headers)
        return (method, url)

    async def send(self, req, stream=True):
        self.up = Upstream()
        return self.up

    async def aclose(self):
        pass


def test_stream_forwards_range_and_copy_headers(monkeypatch):
    async def fake(ref, episode_id=""):
        return {"tracks": [{"index": 1, "dur": 100.0, "arr": 0.0, "url": "http://up/f"}],
                "auth": {"Authorization": "Bearer admin"},
                "total": 100.0, "current_sec": 0.0, "can_sync": False}

    fc = FakeClient()
    monkeypatch.setattr(player.abs_audio, "audio_item", fake)
    monkeypatch.setattr(player, "make_client", lambda st: fc)
    resp = asyncio.run(player.stream("abs", "i-abc", 1, "bytes=0-99"))
    assert resp.status_code == 206
    assert "content-range" in resp.headers
    assert "server" not in {k.lower() for k in resp.headers.keys()}
    assert fc.got[2]["Range"] == "bytes=0-99"          # Range 照搬
    assert fc.got[2]["Authorization"] == "Bearer admin"


def test_stream_missing_track_is_404(monkeypatch):
    async def fake(ref, episode_id=""):
        return {"tracks": [], "auth": {}, "can_sync": False}

    monkeypatch.setattr(player.abs_audio, "audio_item", fake)
    resp = asyncio.run(player.stream("abs", "i-abc", 9, ""))
    assert resp.status_code == 404


def test_save_validation_and_dispatch(monkeypatch):
    out = asyncio.run(player.save("emby", "i-abc", 5, 10))
    assert out == {"ok": True, "saved": False}  # 音乐进度本来不记
    out = asyncio.run(player.save("abs", "i-abc", -1, 10))
    assert out["ok"] is False

    calls = {}

    async def fake_save(ref, pos, dur, ep=""):
        calls["args"] = (ref, pos, dur, ep)
        return True

    monkeypatch.setattr(player.abs_audio, "save_progress", fake_save)
    out = asyncio.run(player.save("abs", "i-abc", 30, 300, "ep-1"))
    assert out["saved"] is True
    assert calls["args"] == ("i-abc", 30.0, 300.0, "ep-1")


# ── 一句话点歌（decisions/0041）────────────────────────────────────

def test_music_search_title_then_artist(emby_env, monkeypatch):
    """全文搜先命中歌名；没有时按歌手搜。"""
    from seven_deck.adapters import emby as e

    class SeqC:
        def __init__(self, calls):
            self.calls = calls
            self.i = 0

        async def get(self, url, headers=None, **kw):
            fn = self.calls[min(self.i, len(self.calls) - 1)]
            self.i += 1
            if fn is None:
                return R({"Items": []})
            return R(fn)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(e, "make_client", lambda st, **kw: SeqC([]))
    # 第 1 步全文搜命中
    c1 = SeqC([
        {"Items": [
            {"Id": "900", "Name": "一路向北", "Artists": ["周杰伦"], "Album": "十一月的萧邦",
             "RunTimeTicks": 300_000_000},
        ]},
        None,
        None,
    ])
    monkeypatch.setattr(e, "make_client", lambda st, **kw: c1)
    out = asyncio.run(e.music_search("一路向北"))
    assert len(out) == 1
    assert out[0] == {"src": "emby", "ref": "900", "title": "一路向北",
                      "sub": "十一月的萧邦 · 周杰伦", "dur": 30.0}

    # 全文空 → 歌手搜
    c2 = SeqC([
        None,  # 全文搜空
        {"Items": [{"Id": "a-1", "Name": "周杰伦"}]},  # 歌手命中
        {"Items": [
            {"Id": "901", "Name": "七里香", "Artists": [], "Album": "七里香", "RunTimeTicks": 0},
            {"Id": "", "Name": "坏数据"},
        ]},
    ])
    monkeypatch.setattr(e, "make_client", lambda st, **kw: c2)
    out = asyncio.run(e.music_search("周杰伦"))
    assert [x["ref"] for x in out] == ["901"]
    assert "周杰伦" in out[0]["sub"]


def test_play_music_tool_payload(monkeypatch):
    from seven_deck import mcp_tools as mt

    async def fake_search(query, limit=12):
        return {"ok": True, "query": query, "count": 2,
                "items": [{"src": "emby", "ref": "900", "title": "一路向北",
                           "sub": "周杰伦", "dur": 300.0},
                          {"src": "emby", "ref": "901", "title": "七里香",
                           "sub": "周杰伦", "dur": None}]}

    monkeypatch.setattr(mt, "tool_search_music", fake_search)
    out = asyncio.run(mt.tool_play_music("一路向北"))
    assert out["ok"] is True
    assert out["player"]["items"][0]["ref"] == "900"
    assert "一路向北" in out["reply"]

    async def fake_empty(query, limit=12):
        return {"ok": True, "query": query, "count": 0, "items": []}

    monkeypatch.setattr(mt, "tool_search_music", fake_empty)
    out = asyncio.run(mt.tool_play_music(" nonexistent "))
    assert out["player"] is None
    assert "没搜到" in out["reply"]


def test_intent_recognizes_song_phrases():
    from seven_deck.ask import parse_intent

    for phrase, q in (("听 一路向北", "一路向北"), ("来点周杰伦", "周杰伦"),
                      ("播放晴天", "晴天"), ("放一首告白气球", "告白气球"),
                      ("帮我听七里香的歌", "七里香")):
        i = parse_intent(phrase)
        assert i["kind"] == "play_music", phrase
        assert i["query"] == q, phrase
    # 别的话别被误抓
    assert parse_intent("搜一下 三体")["kind"] != "play_music"
    assert parse_intent("有哪些提醒")["kind"] == "reminders"


def test_ask_rules_raises_queue(monkeypatch):
    """ask_rules(play_music) 返回带 player 的载荷，前端据此组队。"""
    import seven_deck.mcp_tools as mcp
    from seven_deck import ask as m

    async def fake_play(query):
        assert query == "一路向北"
        return {"ok": True,
                "reply": "从 Emby 歌库找到了：…",
                "player": {"items": [{"src": "emby", "ref": "900", "title": "一路向北",
                                      "sub": "周杰伦", "dur": 300.0}]}}

    monkeypatch.setattr(mcp, "tool_play_music", fake_play)
    out = asyncio.run(m.ask_rules("听 一路向北"))
    assert out["ok"] is True
    assert out["player"]["items"][0]["title"] == "一路向北"


def test_music_search_filters_fuzzy_noise(emby_env, monkeypatch):
    """Emby 的 searchTerm 很宽（目录名都能命中），词面校验要拦假阳性（decisions/0041）。"""
    from seven_deck.adapters import emby as e

    class SeqC:
        def __init__(self):
            self.i = 0

        async def get(self, url, headers=None, **kw):
            self.i += 1
            data = {
                1: {"Items": [
                    {"Id": "37177", "Name": "电影片", "Artists": [], "Album": "电影片", "RunTimeTicks": 0},
                    {"Id": "900", "Name": '"American Collection" Theme', "Artists": [],
                     "Album": "American Collection", "RunTimeTicks": 60_000_000},
                ]},
            }
            return R(data.get(self.i, {"Items": []}))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(e, "make_client", lambda st, **kw: SeqC())
    # 真歌名命中，垃圾被拦
    out = asyncio.run(e.music_search("American Collection"))
    assert [x["ref"] for x in out] == ["900"]
    # 不存在的词：两路都空
    c2 = SeqC()
    def boom(st, **kw):
        return c2
    monkeypatch.setattr(e, "make_client", boom)
    out = asyncio.run(e.music_search("不存在的一首歌xyz"))
    assert out == []


# ── 歌词（decisions/0042）───────────────────────────────────────────

def test_parse_lrc_multi_tags_and_skip_metadata():
    from seven_deck.player import parse_lrc

    raw = (
        "[al:范特西]\n"
        "[00:00.00]周杰伦 - 爱在西元前\n"
        "[00:07.93][01:32.10]词：方文山\n"
        "[01:05]曲：周杰伦\n"
        "没时间戳的行不是歌词\n"
    )
    lines = parse_lrc(raw)
    assert lines == [(0.0, "周杰伦 - 爱在西元前"), (7.93, "词：方文山"),
                     (65.0, "曲：周杰伦"), (92.1, "词：方文山")]


def test_music_lyrics_uses_subtitle_stream(emby_env, monkeypatch):
    from seven_deck.adapters import emby as e

    got = {}

    class LrcResp:
        status_code = 200
        text = "﻿[00:00.00]周杰伦 - 爱在西元前"

    class C:
        def __init__(self, st, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, headers=None, params=None, **kw):
            got["url"] = url
            got["params"] = params
            if "/Users/" in url:
                return R({"Items": [{"MediaSources": [{
                    "Id": "mediasource_113359",
                    "MediaStreams": [
                        {"Type": "Audio", "Codec": "flac"},
                        {"Type": "Subtitle", "Codec": "text", "Index": 2},
                        {"Type": "Subtitle", "Codec": "lrc", "Index": 3},
                    ]}]}]})
            return LrcResp()

    monkeypatch.setattr(e, "make_client", lambda st, **kw: C(st))
    out = asyncio.run(e.music_lyrics("113359"))
    assert out == {"lrc": "[00:00.00]周杰伦 - 爱在西元前"}
    assert "Subtitles/3/Stream.lrc" in got["url"]

    # 没有内嵌歌词 → None，页面不显示
    class C2(C):
        async def get(self, url, headers=None, params=None, **kw):
            if "/Users/" in url:
                return R({"Items": [{"MediaSources": [{"Id": "ms", "MediaStreams": [
                    {"Type": "Audio", "Codec": "flac"}]}]}]})
            raise AssertionError("不该走到字幕端点")

    monkeypatch.setattr(e, "make_client", lambda st, **kw: C2(st))
    assert asyncio.run(e.music_lyrics("113359")) is None

    # ABS 是说话的没有歌词：胶水层直接回空行
    from seven_deck import player
    out = asyncio.run(player.lyrics("abs", "some-item"))
    assert out == {"ok": True, "lines": []}


def test_player_history_record_and_dedupe(monkeypatch, tmp_path):
    from seven_deck import plays as pl

    monkeypatch.setattr(pl, "data_dir", lambda: tmp_path)
    assert pl.record({"src": "emby", "ref": "113359", "title": "爱在西元前",
                      "sub": "范特西 · 周杰伦", "ep": ""})
    assert not pl.record({"src": "emby", "ref": "113359", "title": "爱在西元前",
                          "sub": "范特西 · 周杰伦", "ep": ""})  # 60 秒内不算新
    assert pl.record({"src": "emby", "ref": "114504", "title": "爱的飞行日记",
                      "sub": "周杰伦", "ep": ""})
    rows = pl.tail(10)
    assert [r["ref"] for r in rows] == ["114504", "113359"]  # 最新在上
    assert rows[0]["title"] == "爱的飞行日记"


def test_player_history_and_lyrics_routes_gate():
    """未登录：历史与歌词都要 401，别裸奔。"""
    from fastapi.testclient import TestClient

    from seven_deck.main import create_app

    import tempfile
    monkeydir = tempfile.mkdtemp()

    old = os.environ.get("DECK_DATA_DIR")
    os.environ["DECK_DATA_DIR"] = monkeydir
    try:
        c = TestClient(create_app(mcp_token=""))
        assert c.get("/api/player/history").status_code == 401
        assert c.post("/api/player/history", json={"src": "emby", "ref": "x" * 8}).status_code == 401
        assert c.get("/api/player/emby/113359/lyrics").status_code == 401
    finally:
        if old is None:
            del os.environ["DECK_DATA_DIR"]
        else:
            os.environ["DECK_DATA_DIR"] = old


# ── 续播（decisions/0044）───────────────────────────────────────────

def test_resume_upsert_top_and_done(monkeypatch, tmp_path):
    from seven_deck import resumes as rs

    monkeypatch.setattr(rs, "data_dir", lambda: tmp_path)
    rs.upsert("emby", "113359", "", 30, 234, "爱在西元前", "范特西")
    row = rs.top()
    assert row["ref"] == "113359" and row["pos"] == 30.0 and row["title"] == "爱在西元前"
    # 同键覆盖位置，标题不丢
    rs.upsert("emby", "113359", "", 90, 234)
    assert rs.get("emby", "113359")["pos"] == 90.0 and rs.get("emby", "113359")["title"]
    # 换条目后 top 跟着最新的走
    rs.upsert("abs", "book1", "ep1", 1200, 9000, "某有声书", "第 3 集")
    assert rs.top()["src"] == "abs" and rs.top()["ep"] == "ep1"
    # 播完记 0，不再出现在续播位；但账目能查到
    rs.upsert("abs", "book1", "ep1", 9000, 9000, done=True)
    assert rs.top()["src"] == "emby"          # 只剩歌那条
    assert rs.get("abs", "book1", "ep1")["pos"] == 0


def test_resume_spot_glue_validates(monkeypatch, tmp_path):
    from seven_deck import player

    # 条目 id 不合法
    bad = asyncio.run(player.spot_save({"src": "emby", "ref": "in valid!!", "position": 5, "duration": 9}))
    assert bad["ok"] is False
    # 位置超出时长太多
    bad2 = asyncio.run(player.spot_save({"src": "emby", "ref": "113359", "position": 900, "duration": 100}))
    assert bad2["ok"] is False
    ok = asyncio.run(player.spot_save({"src": "emby", "ref": "113359", "position": 60, "duration": 234,
                                       "title": "爱在西元前"}))
    assert ok["ok"] and ok["saved"]


def test_resume_and_position_routes_gate():
    from fastapi.testclient import TestClient

    from seven_deck.main import create_app

    import tempfile
    monkeydir = tempfile.mkdtemp()

    old = os.environ.get("DECK_DATA_DIR")
    os.environ["DECK_DATA_DIR"] = monkeydir
    try:
        c = TestClient(create_app(mcp_token=""))
        assert c.get("/api/player/resume").status_code == 401
        assert c.post("/api/player/position", json={"src": "emby", "ref": "x" * 8}).status_code == 401
    finally:
        if old is None:
            del os.environ["DECK_DATA_DIR"]
        else:
            os.environ["DECK_DATA_DIR"] = old


# ── 正在进行的（decisions/0045）─────────────────────────────────────

def test_inprogress_merges_and_dedupes(monkeypatch, tmp_path):
    from seven_deck import inprogress as ip
    from seven_deck import resumes as rs

    monkeypatch.setattr(rs, "data_dir", lambda: tmp_path)

    async def fake_snapshot(binding=None):
        return {
            "resume": [
                {"kind": "audio", "source": "abs", "title": "某有声书", "subtitle": "第 2 集",
                 "position_sec": 1800.0, "duration_sec": 9000.0,
                 "raw_extra": {"libraryItemId": "bk1", "episodeId": "ep9"},
                 "deep_link": "https://abs.example/item/bk1", "image_url": "https://x/c.jpg"},
                {"kind": "video", "source": "emby", "title": "黑客帝国", "subtitle": "1999",
                 "position_sec": 2400.0, "duration_sec": 8100.0,
                 "raw_extra": {"id": "555"},
                 "deep_link": "https://emby.example/item/555", "image_url": "https://x/m.jpg"},
            ],
            "services": [],
        }

    async def fake_dl(limit=3):
        return [{"name": "ubuntu.iso", "progress": 0.42, "dlspeed": 1048576, "eta": 60}]

    monkeypatch.setattr(ip, "get_snapshot", fake_snapshot)
    monkeypatch.setattr(ip.qbittorrent, "downloading", fake_dl)

    rs.upsert("abs", "bk1", "ep9", 1890, 9000, "某有声书", "第 2 集")  # 比快照更靠前
    rows = __import__("asyncio").run(ip.now_items(binding={"emby": "x"}))
    assert rows[0]["kind"] == "audio" and rows[0]["src"] == "abs" and rows[0]["pos"] == 1890.0
    assert rows[0]["image_url"] == "https://x/c.jpg"        # 快照的数据补进页内条目
    assert rows[0]["deep_link"]
    kinds = [r["kind"] for r in rows]
    assert "video" in kinds and "download" in kinds          # 快照影视 + 下载都在
    # 页内条目不重复出现两行
    key = lambda r: (r.get("src"), r.get("ref"), r.get("ep"))
    keys = [key(r) for r in rows if r["kind"] == "audio"]
    assert len(keys) == len(set(keys))


def test_ask_resume_gives_player(monkeypatch):
    from seven_deck import ask as m

    async def fake_snapshot(binding=None):
        return {"resume": [
            {"kind": "audio", "source": "abs", "title": "某有声书", "subtitle": "第 2 集",
             "position_sec": 1806.0, "duration_sec": 9000.0,
             "raw_extra": {"libraryItemId": "bk1", "episodeId": "ep9"},
             "deep_link": "https://abs/x", "image_url": "https://x.jpg"},
            {"kind": "video", "source": "emby", "title": "黑客帝国", "subtitle": "1999",
             "raw_extra": {"id": "555"}, "deep_link": "https://emby/x"},
        ]}
    monkeypatch.setattr(m, "get_snapshot", fake_snapshot)
    out = __import__("asyncio").run(m.ask_rules("继续上次的"))
    assert out["ok"] and out["player"]["items"][0]["ref"] == "bk1"
    assert abs(out["player"]["items"][0]["pos"] - 1806.0) < 1
    assert any(c["title"] == "黑客帝国" for c in out.get("cards") or [])


def test_now_route_gate():
    from fastapi.testclient import TestClient

    from seven_deck.main import create_app

    c = TestClient(create_app(mcp_token=""))
    assert c.get("/api/now").status_code == 401
