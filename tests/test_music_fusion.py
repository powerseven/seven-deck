# -*- coding: utf-8 -*-
"""音乐模块融合（decisions/0091）：按登录人取 Emby 视角、家庭默认库标注。"""

from __future__ import annotations

import asyncio

from seven_deck.config import settings
from seven_deck.services import music as music_svc


class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _Client:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, url, params=None, headers=None, **kwargs):
        self.urls.append((url, params))
        return _Resp(self.payload)


def test_library_uses_logged_in_emby_uid(monkeypatch):
    monkeypatch.setattr(settings, "emby_url", "http://emby.internal", raising=False)
    monkeypatch.setattr(settings, "emby_key", "key", raising=False)
    monkeypatch.setattr(settings, "emby_user", "default-uid", raising=False)
    monkeypatch.setattr(music_svc, "music_emby_uid", lambda user: "me-uid")
    fake = _Client({"TotalRecordCount": 1, "Items": [{
        "Id": "t1", "Name": "歌", "Album": "专辑", "Artists": ["歌手"],
        "RunTimeTicks": 10_000_000,
    }]})
    monkeypatch.setattr(music_svc.http, "make_client", lambda *a, **k: fake)
    out = asyncio.run(music_svc.library({"id": "u1"}, "recent"))
    assert out["ok"] is True
    assert out["default_used"] is False
    assert out["source"] == "emby"
    assert out["items"][0]["title"] == "歌"
    assert "/Users/me-uid/Items" in fake.urls[0][0]


def test_library_marks_family_default_library(monkeypatch):
    monkeypatch.setattr(settings, "emby_url", "http://emby.internal", raising=False)
    monkeypatch.setattr(settings, "emby_key", "key", raising=False)
    monkeypatch.setattr(settings, "emby_user", "default-uid", raising=False)
    monkeypatch.setattr(music_svc, "music_emby_uid", lambda user: "")
    fake = _Client({"TotalRecordCount": 0, "Items": []})
    monkeypatch.setattr(music_svc.http, "make_client", lambda *a, **k: fake)
    out = asyncio.run(music_svc.library({"id": "u2"}, "recent"))
    assert out["ok"] is True
    assert out["default_used"] is True
    assert "/Users/default-uid/Items" in fake.urls[0][0]


def test_music_context_reports_configuration_and_default(monkeypatch):
    from fastapi.testclient import TestClient

    from seven_deck import users
    from seven_deck.main import create_app

    monkeypatch.setattr(settings, "emby_url", "http://emby.internal", raising=False)
    monkeypatch.setattr(settings, "emby_user", "default-uid", raising=False)
    monkeypatch.setattr(settings, "emby_key", "", raising=False)
    monkeypatch.setattr("seven_deck.services.music.music_emby_uid", lambda user: "")

    async def fake_user(uid):
        return {"id": uid, "name": "家庭默认", "image": ""}

    monkeypatch.setattr("seven_deck.adapters.emby.music_user", fake_user)
    user = users.add_user("music-user", "pass123456", role="admin")
    c = TestClient(create_app(mcp_token=""))
    with c:
        h = {"Cookie": f"deck_session={users.make_session(user['id'], users.session_epoch(user))}"}
        body = c.get("/api/music/context", headers=h).json()
    assert body["bound"] is False
    assert body["default_used"] is True
    assert body["configured"] is False  # 没有 emby_key
    assert body["emby"]["id"] == "default-uid"
