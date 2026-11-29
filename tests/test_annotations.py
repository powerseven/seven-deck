# -*- coding: utf-8 -*-
"""阅读页的划线与批注（decisions/0070）。

两层：
- 存储层 `annotations.py`：整本覆盖、字段校验、幂等；
- 接口层 `/api/annotations/<书号>`：**只认 Calibre 的会话**（不是 deck 的），
  没登录一律 401；这里把会话校验打桩，避免单测打真网。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import annotations as anns
from seven_deck import main as deck_main


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(anns, "_FILE", tmp_path / "annotations.json")
    yield


# ── 存储层 ──────────────────────────────────────────────────────────────

def test_replace_and_list_roundtrip():
    assert anns.list_for("222") == []
    saved = anns.replace("222", [
        {"id": "a1", "cfi": "epubcfi(/6/8!/4/2/4,/1:0,/1:9)", "text": "你好",
         "note": "", "type": "highlight", "color": "#ffd84d", "index": 3},
    ])
    assert len(saved) == 1
    assert saved[0]["text"] == "你好"
    assert saved[0]["updated"] >= saved[0]["created"]
    assert anns.list_for("222")[0]["cfi"].startswith("epubcfi")


def test_replace_is_idempotent_and_can_clear():
    item = {"id": "a1", "cfi": "epubcfi(/6/8!/4/2/4,/1:0,/1:9)", "text": "x"}
    first = anns.replace("222", [item])
    second = anns.replace("222", [item])
    assert len(first) == len(second) == 1
    anns.replace("222", [])
    assert anns.list_for("222") == []
    assert anns.stats()["items"] == 0


def test_duplicate_ids_collapse():
    saved = anns.replace("222", [
        {"id": "same", "cfi": "epubcfi(/6/8!/4/2/4,/1:0,/1:5)", "text": "a"},
        {"id": "same", "cfi": "epubcfi(/6/8!/4/2/4,/1:6,/1:9)", "text": "b"},
    ])
    assert len(saved) == 1


def test_rejects_bad_input():
    with pytest.raises(anns.AnnotationError):
        anns.list_for("not-a-book")
    with pytest.raises(anns.AnnotationError):
        anns.replace("222", [{"text": "缺 cfi"}])


def test_unknown_type_falls_back_to_highlight():
    saved = anns.replace("222", [{"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "type": "笔迹"}])
    assert saved[0]["type"] == "highlight"


def test_long_text_is_truncated_not_rejected():
    saved = anns.replace("222", [{"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "text": "字" * 5000}])
    assert len(saved[0]["text"]) == anns.MAX_TEXT


# ── 接口层 ──────────────────────────────────────────────────────────────

@pytest.fixture()
def client():
    c = TestClient(deck_main.create_app(mcp_token=""))
    with c:
        yield c


def test_api_requires_calibre_session(client):
    assert client.get("/api/annotations/222").status_code == 401
    assert client.put("/api/annotations/222", json={"items": []}).status_code == 401


def test_api_works_when_session_valid(client, monkeypatch):
    import seven_deck.adapters.calibre as cal

    async def ok(_st, _token):
        return True

    monkeypatch.setattr(cal, "check_session", ok)
    c = client
    c.cookies.set("session", "fake")
    r = c.put("/api/annotations/222", json={"items": [
        {"id": "a9", "cfi": "epubcfi(/6/8!/4/2/4,/1:0,/1:9)", "text": "划一句"}
    ]})
    assert r.status_code == 200 and r.json()["count"] == 1
    got = c.get("/api/annotations/222")
    assert got.status_code == 200
    assert got.json()["items"][0]["text"] == "划一句"
