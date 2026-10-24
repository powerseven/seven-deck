"""找片与加下载（decisions/0038）：只读搜索、写操作默认预览。"""

from __future__ import annotations

import asyncio
import time

import pytest

from seven_deck import users, vault
from seven_deck.adapters import moviepilot_dl

_ORIG_OWNER = moviepilot_dl._owner_uid


@pytest.fixture(autouse=True)
def wired(monkeypatch):
    monkeypatch.setattr(moviepilot_dl, "_owner_uid", lambda actor="": "u1")
    monkeypatch.setattr(moviepilot_dl, "_token", lambda uid: _tok())
    moviepilot_dl._results.clear()
    yield
    moviepilot_dl._results.clear()


async def _tok():
    return "tk"


SAMPLE = [
    {
        "index": 1,
        "title": "Interstellar 2014 2160p UHD BluRay Remux HEVC HDR-ADE",
        "size_gb": 69.4,
        "seeders": 19,
        "site": "馒头",
        "resolution": "2160p",
        "free": False,
        "torrent": {"title": "x", "size": 74535627052.0, "media_id": "tt0816692", "media_source": "imdb"},
    },
    {
        "index": 2,
        "title": "Interstellar 2014 1080p BluRay x264",
        "size_gb": 12.0,
        "seeders": 55,
        "site": "老师",
        "resolution": "1080p",
        "free": True,
        "torrent": {"title": "y", "size": 12 * 1024**3, "media_id": "tt0816692", "media_source": "imdb"},
    },
]


def test_normalize_parses_size_and_resolution():
    rows = moviepilot_dl._normalize([
        {"torrent_info": {"title": "A 2024 2160p BluRay", "size": 10 * 1024**3, "seeders": 3,
                          "site_name": "S", "volume_factor": "free", "media_id": "tt1"}},
        {"torrent_info": {"title": "B 1080p", "size": 2 * 1024**3}},
        {"torrent_info": {"title": "", "size": 1}},
    ])
    assert len(rows) == 2
    assert rows[0]["resolution"] == "2160p" and rows[0]["free"] is True
    assert rows[0]["size_gb"] == 10.0
    assert rows[1]["resolution"] == "1080p"


def test_add_preview_does_not_call_network(monkeypatch):
    async def boom(*a, **kw):
        raise AssertionError("预览阶段不该发请求")

    monkeypatch.setattr(moviepilot_dl, "_request", boom)
    moviepilot_dl._results["u1"] = (time.time(), SAMPLE)

    out = asyncio.run(moviepilot_dl.add(1, apply=False))
    assert out["applied"] is False
    assert out["after"]["站点"] == "馒头"
    assert "预览" in out["note"]


def test_add_apply_posts_and_logs(monkeypatch):
    sent = {}

    async def fake_request(method, path, token, **kw):
        sent.update(method=method, path=path, token=token, body=kw.get("json"))
        return {"success": True, "data": {"download_id": "dl-1"}}

    monkeypatch.setattr(moviepilot_dl, "_request", fake_request)
    moviepilot_dl._results["u1"] = (time.time(), SAMPLE)

    out = asyncio.run(moviepilot_dl.add(2, apply=True, actor="七七"))
    assert out["applied"] is True and out["download_id"] == "dl-1"
    assert sent["method"] == "POST" and sent["path"] == moviepilot_dl.ADD_PATH
    assert sent["body"]["torrent_in"]["media_id"] == "tt0816692"
    assert sent["body"]["allow_unrecognized"] is True


def test_expired_results_are_rejected():
    moviepilot_dl._results["u1"] = (time.time() - 3600, SAMPLE)
    with pytest.raises(Exception, match="过期"):
        asyncio.run(moviepilot_dl.add(1, apply=False))


def test_no_credential_is_explained(monkeypatch):
    monkeypatch.setattr(moviepilot_dl, "_owner_uid", _ORIG_OWNER)
    monkeypatch.setattr(vault, "has", lambda uid, svc: False)
    monkeypatch.setattr(users, "find_user", lambda name: None)
    monkeypatch.setattr(users, "list_users", lambda: [])
    with pytest.raises(Exception, match="绑定 MoviePilot"):
        moviepilot_dl._owner_uid("七七")


def test_pick_number_flow_parses():
    from seven_deck import ask as m

    i = m.parse_intent("找一部 4K 的星际穿越")
    assert i["kind"] == "download_search"
    assert "星际穿越" in i["query"]
    # 普通库内搜索不受影响
    assert m.parse_intent("找 黑客帝国")["kind"] == "search"
    assert m.parse_intent("下载第 3 个")["kind"] == "add_download"
