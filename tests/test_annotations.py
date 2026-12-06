# -*- coding: utf-8 -*-
"""阅读页的划线与批注（decisions/0070）。

两层：
- 存储层 `annotations.py`：整本覆盖、字段校验、幂等；
- 接口层 `/api/annotations/<书号>`：**先过 Calibre 会话门**，没登录一律 401；
  门通过后再用 deck 会话确定用户身份。这里把 Calibre 校验打桩，避免打真网。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from seven_deck import annotations as anns
from seven_deck import main as deck_main
from seven_deck import users

UIDS: dict[str, str] = {}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(anns, "_FILE", tmp_path / "annotations.json")
    a = users.add_user("reader-a", "pass123456", role="admin")
    b = users.add_user("reader-b", "pass123456")
    UIDS.clear()
    UIDS.update(a=a["id"], b=b["id"])
    yield


# ── 存储层 ──────────────────────────────────────────────────────────────

def test_replace_and_list_roundtrip():
    assert anns.list_for(UIDS["a"], "222") == []
    saved = anns.replace(UIDS["a"], "222", [
        {"id": "a1", "cfi": "epubcfi(/6/8!/4/2/4,/1:0,/1:9)", "text": "你好",
         "note": "", "type": "highlight", "color": "#ffd84d", "index": 3},
    ])
    assert len(saved) == 1
    assert saved[0]["text"] == "你好"
    assert saved[0]["updated"] >= saved[0]["created"]
    assert anns.list_for(UIDS["a"], "222")[0]["cfi"].startswith("epubcfi")


def test_replace_is_idempotent_and_can_clear():
    item = {"id": "a1", "cfi": "epubcfi(/6/8!/4/2/4,/1:0,/1:9)", "text": "x"}
    first = anns.replace(UIDS["a"], "222", [item])
    second = anns.replace(UIDS["a"], "222", [item])
    assert len(first) == len(second) == 1
    anns.replace(UIDS["a"], "222", [])
    assert anns.list_for(UIDS["a"], "222") == []
    assert anns.stats(UIDS["a"])["items"] == 0


def test_duplicate_ids_collapse():
    saved = anns.replace(UIDS["a"], "222", [
        {"id": "same", "cfi": "epubcfi(/6/8!/4/2/4,/1:0,/1:5)", "text": "a"},
        {"id": "same", "cfi": "epubcfi(/6/8!/4/2/4,/1:6,/1:9)", "text": "b"},
    ])
    assert len(saved) == 1


def test_rejects_bad_input():
    with pytest.raises(anns.AnnotationError):
        anns.list_for(UIDS["a"], "not-a-book")
    with pytest.raises(anns.AnnotationError):
        anns.replace(UIDS["a"], "222", [{"text": "缺 cfi"}])


def test_unknown_type_falls_back_to_highlight():
    saved = anns.replace(UIDS["a"], "222", [{"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "type": "笔迹"}])
    assert saved[0]["type"] == "highlight"


def test_long_text_is_truncated_not_rejected():
    saved = anns.replace(UIDS["a"], "222", [{"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "text": "字" * 5000}])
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
    # 批注必须落到确定的用户：这里用 deck 会话（设计 §4.4）。
    assert c.post("/api/login", json={"name": "reader-a", "password": "pass123456"}).status_code == 200
    c.cookies.set("session", "fake")
    r = c.put("/api/annotations/222", json={"items": [
        {"id": "a9", "cfi": "epubcfi(/6/8!/4/2/4,/1:0,/1:9)", "text": "划一句"}
    ]})
    assert r.status_code == 200 and r.json()["count"] == 1
    got = c.get("/api/annotations/222")
    assert got.status_code == 200
    assert got.json()["items"][0]["text"] == "划一句"


def test_two_users_same_book_are_isolated():
    """AC-08：同一本书，两个用户的批注互不可见。"""
    a, b = UIDS["a"], UIDS["b"]
    anns.replace(a, "333", [{"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "text": "A 的"}])
    assert anns.list_for(b, "333") == []
    anns.replace(b, "333", [{"id": "b1", "cfi": "epubcfi(/6/2!/4,/1:6,/1:9)", "text": "B 的"}])
    assert [x["text"] for x in anns.list_for(a, "333")] == ["A 的"]
    assert [x["text"] for x in anns.list_for(b, "333")] == ["B 的"]


def test_api_isolates_two_users_same_book(monkeypatch):
    """AC-08 接口层：两个 deck 用户在同一本书上互不可见。"""
    import seven_deck.adapters.calibre as cal

    async def ok(_st, _token):
        return True

    monkeypatch.setattr(cal, "check_session", ok)
    ca = TestClient(deck_main.create_app(mcp_token=""))
    cb = TestClient(deck_main.create_app(mcp_token=""))
    with ca, cb:
        assert ca.post("/api/login", json={"name": "reader-a", "password": "pass123456"}).status_code == 200
        assert cb.post("/api/login", json={"name": "reader-b", "password": "pass123456"}).status_code == 200
        ca.cookies.set("session", "fake-a")
        cb.cookies.set("session", "fake-b")
        r = ca.put("/api/annotations/444", json={"items": [
            {"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "text": "A 的"}
        ]})
        assert r.status_code == 200
        assert cb.get("/api/annotations/444").json()["items"] == []
        rb = cb.put("/api/annotations/444", json={"items": [
            {"id": "b1", "cfi": "epubcfi(/6/2!/4,/1:6,/1:9)", "text": "B 的"}
        ]})
        assert rb.status_code == 200
        assert [x["text"] for x in ca.get("/api/annotations/444").json()["items"]] == ["A 的"]
        assert [x["text"] for x in cb.get("/api/annotations/444").json()["items"]] == ["B 的"]


def test_api_requires_calibre_session_even_with_deck_login(client, monkeypatch):
    """评审 P0-5：有 deck cookie、无 Calibre 会话时仍必须 401。"""
    import seven_deck.adapters.calibre as cal

    async def no(_st, _token):
        return False

    monkeypatch.setattr(cal, "check_session", no)
    assert client.post("/api/login", json={"name": "reader-a", "password": "pass123456"}).status_code == 200
    c = client
    r = c.put("/api/annotations/555", json={"items": []})
    assert r.status_code == 401
    assert r.json()["error"]["code"] == "need_calibre_login"
    assert c.get("/api/annotations/555").status_code == 401
