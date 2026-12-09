"""个人层隔离与跨账号防护（decisions/0098）。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from seven_deck import db, users
from seven_deck.adapters.abs import AbsAdapter
from seven_deck.models import CatalogRecord
from seven_deck.repository import media_catalog as repo
from seven_deck.services import media_catalog as svc

NOW = "2026-12-07T00:00:00+08:00"


@pytest.fixture()
def people() -> tuple[str, str]:
    a = users.add_user("alice", "password123")
    b = users.add_user("bob", "password123")
    with db.write_tx() as con:
        repo.upsert_record(
            con,
            CatalogRecord(
                source="emby", source_item_id="m1", kind="movie", title="肖申克的救赎",
                year=1994, deep_link="https://emby.example/web/index.html?appstart=item-m1",
            ),
            NOW,
        )
        repo.upsert_record(
            con,
            CatalogRecord(
                source="emby", source_item_id="song1", kind="music_track", title="海阔天空",
                subtitle="Beyond", deep_link="https://emby.example/web/index.html?appstart=item-song1",
            ),
            NOW,
        )
        repo.upsert_record(
            con,
            CatalogRecord(
                source="abs", source_item_id="book1", kind="audiobook", title="三体",
                runtime_sec=3600, deep_link="https://ting.example/#/item/book1",
            ),
            NOW,
        )
    return a["id"], b["id"]


def test_shelf_and_notes_are_per_user(people):
    a, b = people
    svc.update_my_shelf(a, "emby:movie:m1", "in_progress", "看到一半")
    assert [i["title"] for i in svc.list_my_shelf(a)["items"]] == ["肖申克的救赎"]
    assert svc.list_my_shelf(b)["items"] == []

    svc.set_my_note(a, "emby:movie:m1", "A 的私人备注")
    assert svc.get_my_notes(a)["items"][0]["note"] == "A 的私人备注"
    assert svc.get_my_notes(b)["items"] == []

    # 重复写是绝对值，结果一致
    svc.update_my_shelf(a, "emby:movie:m1", "in_progress", "看到一半")
    assert svc.list_my_shelf(a)["count"] == 1


def test_music_favorite_is_per_user(people):
    a, b = people
    svc.set_my_music_favorite(a, "emby:music_track:song1", True)
    assert [i["title"] for i in svc.list_my_music_favorites(a)["items"]] == ["海阔天空"]
    assert svc.list_my_music_favorites(b)["items"] == []
    svc.set_my_music_favorite(a, "emby:music_track:song1", False)
    assert svc.list_my_music_favorites(a)["items"] == []


def test_shelf_rejects_unknown_or_wrong_kind(people):
    a, _ = people
    with pytest.raises(svc.CatalogError) as got:
        svc.update_my_shelf(a, "emby:movie:none", "wishlist")
    assert got.value.code == "not_found"
    with pytest.raises(svc.CatalogError) as bad:
        svc.set_my_music_favorite(a, "emby:movie:m1", True)
    assert bad.value.code == "invalid_argument"


def test_abs_progress_preview_and_apply_use_own_token(monkeypatch, people):
    a, _ = people
    calls: list[dict] = []

    def fake_identity(uid: str):
        return ("remote-a", "token-a") if uid == a else ("", "")

    async def fake_fetch(self, *, remote_id: str, user_token: str = ""):
        assert remote_id == "remote-a"
        assert user_token == "token-a"
        return [{"libraryItemId": "book1", "currentTime": 120.0, "duration": 3600.0,
                 "progress": 0.033, "isFinished": False, "lastUpdate": 1}]

    async def fake_patch(self, **kwargs):
        calls.append(kwargs)
        assert kwargs["user_token"] == "token-a"
        assert kwargs["remote_id"] == "remote-a"
        return True

    monkeypatch.setattr(svc, "_abs_identity", fake_identity)
    monkeypatch.setattr(AbsAdapter, "fetch_progress", fake_fetch)
    monkeypatch.setattr(AbsAdapter, "patch_progress", fake_patch)

    preview = asyncio.run(
        svc.update_my_listening_progress(a, "abs:audiobook:book1", 300.0, False)
    )
    assert preview["preview"] is True
    assert calls == []
    applied = asyncio.run(
        svc.update_my_listening_progress(a, "abs:audiobook:book1", 300.0, True)
    )
    assert applied["applied"] is True
    assert len(calls) == 1

    progress = asyncio.run(svc.get_my_listening_progress(a))
    assert progress["items"][0]["catalog_id"] == "abs:audiobook:book1"
    assert progress["items"][0]["visibility"] == "mine"


def test_abs_write_without_own_token_is_403(monkeypatch, people):
    a, _ = people

    def fake_identity(uid: str):
        return ("remote-a", "")

    monkeypatch.setattr(svc, "_abs_identity", fake_identity)
    with pytest.raises(svc.CatalogError) as got:
        asyncio.run(svc.update_my_listening_progress(a, "abs:audiobook:book1", 10, True))
    assert got.value.code == "not_bound"
    assert got.value.status == 403


def test_identity_parameter_is_rejected_before_query():
    from seven_deck.mcp_family import FamilyGuardMiddleware

    called = False

    async def call_next(_ctx):
        nonlocal called
        called = True
        return {"ok": True}

    ctx = SimpleNamespace(
        method="tools/call",
        params={"name": "list_my_shelf", "arguments": {"user_id": "u_other"}},
    )
    result = asyncio.run(FamilyGuardMiddleware()(ctx, call_next))
    assert called is False
    assert result.is_error is True
    assert result.structured_content["error"]["code"] == "forbidden_cross_account"


@pytest.mark.parametrize("key", ["userId", "UserID", "user-id", "ownerId", "asUser"])
def test_camel_case_identity_parameter_is_rejected(key):
    """身份参数不能靠大小写/驼峰绕过（评审 P3-7）。"""
    from seven_deck.mcp_family import FamilyGuardMiddleware

    called = False

    async def call_next(_ctx):
        nonlocal called
        called = True
        return {"ok": True}

    ctx = SimpleNamespace(
        method="tools/call",
        params={"name": "list_my_shelf", "arguments": {key: "u_other"}},
    )
    result = asyncio.run(FamilyGuardMiddleware()(ctx, call_next))
    assert called is False
    assert result.structured_content["error"]["code"] == "forbidden_cross_account"


def test_personal_shelf_view_link_level_matches_empty_link(people):
    """个人视图清空内网深链后，level 必须是 none 而不是 item（评审 P3-1）。"""
    a, _ = people
    with db.write_tx() as con:
        con.execute(
            "UPDATE catalog_items SET deep_link='http://192.168.1.5:8096/web/index.html', "
            "deep_link_level='item' WHERE catalog_id='emby:movie:m1'"
        )
    svc.update_my_shelf(a, "emby:movie:m1", "in_progress", "")
    item = svc.list_my_shelf(a)["items"][0]
    assert item["deep_link"] == ""
    assert item["deep_link_level"] == "none"
    assert item["deep_link_note"] == "公网地址未配置"


def test_audit_does_not_store_note_body(people):
    a, _ = people
    svc.set_my_note(a, "emby:movie:m1", "非常私人的备注正文")
    from seven_deck import audit

    rows = audit.tail(20)
    row = next(r for r in rows if r["tool"] == "family.set_my_note")
    assert "非常私人的备注正文" not in str(row)
    assert row["params"]["note_len"] > 0


def test_clearing_note_keeps_empty_row(people):
    """design §7.8：空串 = 清空备注但保留空行，便于审计/更新时间。"""
    a, _ = people
    svc.set_my_note(a, "emby:movie:m1", "临时备注")
    assert svc.get_my_notes(a)["count"] == 1
    svc.set_my_note(a, "emby:movie:m1", "")
    got = svc.get_my_notes(a)
    assert got["count"] == 1
    assert got["items"][0]["note"] == ""
    with db.read_conn() as con:
        row = con.execute(
            "SELECT note FROM catalog_user_notes WHERE user_id=? AND catalog_id=?",
            (a, "emby:movie:m1"),
        ).fetchone()
        assert row is not None and row["note"] == ""


def test_progress_deep_link_is_public_filtered(monkeypatch, people):
    a, _ = people

    def fake_identity(uid: str):
        return ("remote-a", "token-a")

    async def fake_fetch(self, *, remote_id: str, user_token: str = ""):
        return [{"libraryItemId": "book1", "currentTime": 120.0, "duration": 3600.0,
                 "progress": 0.033, "isFinished": False, "lastUpdate": 1}]

    monkeypatch.setattr(svc, "_abs_identity", fake_identity)
    monkeypatch.setattr(AbsAdapter, "fetch_progress", fake_fetch)
    with db.write_tx() as con:
        con.execute(
            "UPDATE catalog_items SET deep_link='http://192.168.1.5:13378/#/item/book1', "
            "deep_link_level='item' WHERE catalog_id='abs:audiobook:book1'"
        )
    got = asyncio.run(svc.get_my_listening_progress(a))
    assert got["items"][0]["deep_link"] == ""
    assert got["items"][0]["deep_link_level"] == "none"


def test_shared_abs_identity_is_rejected(people):
    from seven_deck.repository import users as user_repo

    a, b = people
    user_repo.set_bindings(a, {"abs": "remote-shared"})
    user_repo.set_bindings(b, {"abs": "remote-shared"})
    with pytest.raises(svc.CatalogError) as got:
        asyncio.run(svc.get_my_listening_progress(a))
    assert got.value.code == "forbidden_shared_abs_identity"
    assert got.value.status == 403
    with pytest.raises(svc.CatalogError) as write_got:
        asyncio.run(svc.update_my_listening_progress(a, "abs:audiobook:book1", 10, True))
    assert write_got.value.status == 403


def test_semantic_candidate_falls_back_to_docs_by_ids(monkeypatch, people):
    from seven_deck.adapters import weknora

    a, _ = people
    # semantic 命中没有 title，必须按 knowledge_id 反查回条目。
    monkeypatch.setattr(
        weknora, "list_knowledge_bases",
        _async_return([{"id": "kb1", "name": weknora.DECK_KB_NAME,
                        "embedding_model_id": "emb1"}]),
    )
    monkeypatch.setattr(
        weknora, "semantic_search",
        _async_return([{"knowledge_id": "k1", "score": 0.91, "title": ""}]),
    )
    monkeypatch.setattr(
        weknora, "docs_by_ids",
        _async_return([{"id": "k1",
                        "title": weknora.doc_title("emby", "m1", "肖申克的救赎"),
                        "knowledge_base_id": "kb1"}]),
    )
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    items, degraded = asyncio.run(svc.semantic_candidates("希望"))
    assert not degraded
    assert [i["item"]["catalog_id"] for i in items] == ["emby:movie:m1"]
    assert items[0]["score"] == 0.91


def _async_return(value):
    async def _inner(*args, **kwargs):
        return value
    return _inner


# ── 第四轮评审返工：章节名/输出白名单（P3） ─────────────────────────


def test_progress_chapter_uses_media_chapters(monkeypatch, people):
    a, _ = people

    def fake_identity(uid: str):
        return ("remote-a", "token-a")

    async def fake_fetch(self, *, remote_id: str, user_token: str = ""):
        return [{"libraryItemId": "book1", "currentTime": 120.0, "duration": 3600.0,
                 "progress": 0.033, "isFinished": False, "lastUpdate": 1}]

    async def fake_detail(self, item_id: str):
        assert item_id == "book1"
        return {"media": {"chapters": [
            {"start": 0, "end": 60, "title": "第一章"},
            {"start": 60, "end": 200, "title": "第二章"},
        ]}}

    monkeypatch.setattr(svc, "_abs_identity", fake_identity)
    monkeypatch.setattr(AbsAdapter, "fetch_progress", fake_fetch)
    monkeypatch.setattr(AbsAdapter, "fetch_item_detail", fake_detail)
    got = asyncio.run(svc.get_my_listening_progress(a))
    assert got["items"][0]["chapter"] == "第二章"


def test_progress_chapter_failure_degrades_without_failing(monkeypatch, people):
    a, _ = people

    def fake_identity(uid: str):
        return ("remote-a", "token-a")

    async def fake_fetch(self, *, remote_id: str, user_token: str = ""):
        return [{"libraryItemId": "book1", "currentTime": 10.0, "duration": 3600.0,
                 "progress": 0.003, "isFinished": False, "lastUpdate": 1}]

    async def boom(self, item_id: str):
        raise RuntimeError("no detail")

    monkeypatch.setattr(svc, "_abs_identity", fake_identity)
    monkeypatch.setattr(AbsAdapter, "fetch_progress", fake_fetch)
    monkeypatch.setattr(AbsAdapter, "fetch_item_detail", boom)
    got = asyncio.run(svc.get_my_listening_progress(a))
    assert got["ok"] is True and got["items"][0]["chapter"] == ""
    assert any(d.get("reason") == "chapter_unavailable" for d in got.get("degraded", []))


def test_progress_chapter_bad_media_shape_degrades_without_failing(monkeypatch, people):
    """上游把 media 给成非 dict 时只留空章节，不升级成 upstream_failed（P3-4）。"""
    a, _ = people

    def fake_identity(uid: str):
        return ("remote-a", "token-a")

    async def fake_fetch(self, *, remote_id: str, user_token: str = ""):
        return [{"libraryItemId": "book1", "currentTime": 120.0, "duration": 3600.0,
                 "progress": 0.033, "isFinished": False, "lastUpdate": 1}]

    async def bad_detail(self, item_id: str):
        return {"media": "not-a-dict"}

    monkeypatch.setattr(svc, "_abs_identity", fake_identity)
    monkeypatch.setattr(AbsAdapter, "fetch_progress", fake_fetch)
    monkeypatch.setattr(AbsAdapter, "fetch_item_detail", bad_detail)
    got = asyncio.run(svc.get_my_listening_progress(a))
    assert got["ok"] is True and got["count"] == 1
    assert got["items"][0]["chapter"] == ""
    assert any(d.get("reason") == "chapter_unavailable" for d in got.get("degraded", []))


def test_update_my_shelf_does_not_return_internal_user_id(people):
    a, _ = people
    got = svc.update_my_shelf(a, "emby:movie:m1", "in_progress", "看到一半")
    assert got["ok"] is True
    assert "user_id" not in got["item"]
    assert "user_id" not in json.dumps(got)
