"""家庭媒体 Catalog 同步（decisions/0098）。"""

from __future__ import annotations

import asyncio
import json
import sqlite3

import httpx

from seven_deck import db
from seven_deck.models import CatalogFetch, CatalogRecord
from seven_deck.repository import media_catalog as repo
from seven_deck.services import media_catalog as svc
from seven_deck.services import media_sync


def record(**overrides) -> CatalogRecord:
    base = dict(
        source="emby",
        source_item_id="123",
        kind="movie",
        title="肖申克的救赎",
        year=1994,
        deep_link="https://emby.example/web/index.html?appstart=item-123",
        contributors=({"role": "director", "name": "弗兰克·德拉邦特"},),
        genres=("剧情",),
    )
    base.update(overrides)
    return CatalogRecord(**base)


def test_fts5_trigram_available():
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='trigram')")
    finally:
        con.close()


def test_metadata_hash_is_stable_and_sensitive():
    a = record()
    b = record()
    assert repo.metadata_hash(a) == repo.metadata_hash(b)
    assert repo.metadata_hash(a) != repo.metadata_hash(record(title="肖申克的救赎（4K）"))
    assert repo.metadata_hash(a) != repo.metadata_hash(
        record(contributors=({"role": "director", "name": "别人"},))
    )
    assert repo.metadata_hash(a) != repo.metadata_hash(
        record(deep_link="https://emby.example/other")
    )


def test_upsert_is_idempotent_and_searchable():
    item = record()
    with db.write_tx() as con:
        assert repo.upsert_record(con, item, "2026-12-07T00:00:00+08:00") == "created"
        assert repo.upsert_record(con, item, "2026-12-07T00:00:01+08:00") == "unchanged"
        rows = repo.search_items(con, query="肖申克", limit=10)
    assert [r["catalog_id"] for r in rows] == ["emby:movie:123"]
    assert rows[0]["matched_by"] == "keyword"


def test_missing_then_deleted_keeps_row():
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.upsert_record(con, record(), now)
        repo.upsert_record(con, record(source_item_id="456", title="另一部"), now)
    with db.write_tx() as con:
        assert repo.mark_missing(con, "emby", {"123"}, now) == 1
    with db.read_conn() as con:
        gone = con.execute(
            "SELECT status FROM catalog_items WHERE source_item_id='456'"
        ).fetchone()[0]
        assert gone == "missing"
    # 保留期未到：仍是 missing，不硬删
    with db.write_tx() as con:
        assert repo.mark_deleted(con, now, 30, source="emby") == 0
    with db.read_conn() as con:
        old = (con.execute("SELECT status FROM catalog_items WHERE source_item_id='456'")
               .fetchone()[0])
        assert old == "missing"
    with db.write_tx() as con:
        con.execute("UPDATE catalog_items SET missing_at='2000-01-01T00:00:00+08:00' "
                    "WHERE source_item_id='456'")
    with db.write_tx() as con:
        assert repo.mark_deleted(con, now, 30, source="emby") == 1
    with db.read_conn() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_items WHERE source_item_id='456'"
        ).fetchone()[0] == 1


def test_dry_run_does_not_create_db():
    assert not db.db_path().exists()

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[record()], complete=True)

    report = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    assert report["applied"] is False
    assert report["catalog"]["created"] == 1
    assert not db.db_path().exists()


def test_apply_idempotent_and_single_source_failure():
    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[record()], complete=True)

    first = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert first["catalog"]["created"] == 1
    second = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert second["catalog"]["created"] == 0
    assert second["catalog"]["updated"] == 0
    assert second["catalog"]["missing"] == 0

    # 另一个源失败：complete=False，不得把它的旧条目标 missing。
    with db.write_tx() as con:
        repo.upsert_record(
            con,
            record(source="abs", source_item_id="book1", kind="audiobook", title="三体"),
            "2026-12-07T00:00:00+08:00",
        )

    async def bad(full: bool = False):
        return CatalogFetch(
            source="abs", items=[], complete=False,
            errors=[{"source": "abs", "phase": "collect", "reason": "401"}],
        )

    got = asyncio.run(
        media_sync.run(
            apply=True, source="abs",
            fetchers={"abs": bad},
        )
    )
    assert got["exit_code"] == 2
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source_item_id='book1'"
        ).fetchone()[0]
    assert status == "active"


def _patch_weknora(monkeypatch, state: dict):
    from seven_deck.adapters import weknora as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/v1/knowledge-bases" and request.method == "GET":
            return httpx.Response(200, json={"data": state["kbs"]})
        if p == "/api/v1/models" and request.method == "GET":
            return httpx.Response(200, json={"data": [
                {"id": "rer1", "name": "rr", "type": "Rerank"},
                {"id": "emb1", "name": "bge-m3", "type": "Embedding"},
            ]})
        if p == "/api/v1/knowledge-bases/dk/knowledge" and request.method == "GET":
            docs = [
                {"id": d["id"], "title": d["title"], "parse_status": "completed",
                 "metadata": {"content": d["content"]}}
                for d in state["docs"]
            ]
            return httpx.Response(200, json={"data": docs, "meta": {"total": len(docs)}})
        if p == "/api/v1/knowledge-bases/dk/knowledge/manual" and request.method == "POST":
            body = json.loads(request.read().decode())
            kid = f"new{len(state['docs']) + 1}"
            state["docs"].append({"id": kid, "title": body["title"], "content": body["content"]})
            return httpx.Response(200, json={"data": {"id": kid}})
        if p.startswith("/api/v1/knowledge/manual/") and request.method == "PUT":
            kid = p.rsplit("/", 1)[-1]
            body = json.loads(request.read().decode())
            for d in state["docs"]:
                if d["id"] == kid:
                    d["title"], d["content"] = body["title"], body["content"]
            return httpx.Response(200, json={"data": {"id": kid}})
        if p.startswith("/api/v1/knowledge/") and request.method == "DELETE":
            kid = p.rsplit("/", 1)[-1]
            state["docs"] = [d for d in state["docs"] if d["id"] != kid]
            return httpx.Response(200, json={"success": True})
        return httpx.Response(404, text="no")

    monkeypatch.setattr(
        mod, "make_client",
        lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw),
    )


def test_weknora_old_duplicate_docs_are_merged(monkeypatch):
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    old = mod.doc_title("emby", "123", "旧标题")
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [
            {"id": "k1", "title": old, "content": "旧内容"},
            {"id": "k2", "title": old, "content": "旧内容"},
            {"id": "keep", "title": "别人的手册", "content": "不要动"},
        ],
    }
    _patch_weknora(monkeypatch, state)

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[record(title="肖申克的救赎")], complete=True)

    first = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert first["index"]["deletes"] >= 1
    assert any(d["title"] == "别人的手册" for d in state["docs"])
    titles = [d["title"] for d in state["docs"] if d["title"].startswith("deck-item::")]
    assert len(titles) == len(set(titles)), titles
    assert not any("旧标题" in t for t in titles)
    assert any("肖申克的救赎" in t for t in titles)

    second = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert second["index"]["creates"] == 0
    assert second["index"]["updates"] == 0
    assert second["index"]["deletes"] == 0
    assert second["exit_code"] == 0


def test_status_snapshot_does_not_create_db(monkeypatch, tmp_path):
    monkeypatch.setenv("DECK_DB_PATH", str(tmp_path / "none.db"))
    monkeypatch.setenv("DECK_DATA_DIR", str(tmp_path))
    db.reset_cache()
    snap = svc.status_snapshot()
    assert snap["db_exists"] is False
    assert not (tmp_path / "none.db").exists()


def test_first_apply_creates_deck_kb(monkeypatch):
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    state = {"kbs": [], "docs": [], "created_kb": False}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/v1/models" and request.method == "GET":
            return httpx.Response(200, json={"data": [
                {"id": "emb1", "name": "bge-m3", "type": "Embedding"}]})
        if p == "/api/v1/knowledge-bases" and request.method == "GET":
            return httpx.Response(200, json={"data": state["kbs"]})
        if p == "/api/v1/knowledge-bases" and request.method == "POST":
            state["created_kb"] = True
            kb = {"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}
            state["kbs"].append(kb)
            return httpx.Response(201, json={"data": kb})
        if p == "/api/v1/knowledge-bases/dk/knowledge" and request.method == "GET":
            docs = [{"id": d["id"], "title": d["title"], "parse_status": "completed",
                     "metadata": {"content": d["content"]}} for d in state["docs"]]
            return httpx.Response(200, json={"data": docs, "meta": {"total": len(docs)}})
        if p == "/api/v1/knowledge-bases/dk/knowledge/manual" and request.method == "POST":
            body = json.loads(request.read().decode())
            state["docs"].append({"id": "new1", "title": body["title"],
                                  "content": body["content"]})
            return httpx.Response(200, json={"data": {"id": "new1"}})
        return httpx.Response(404, text="no")

    monkeypatch.setattr(
        mod, "make_client",
        lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw),
    )

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[record()], complete=True)

    got = asyncio.run(media_sync.run(apply=True, source="emby", fetchers={"emby": fetch}))
    assert state["created_kb"] is True
    assert got["index"]["creates"] == 1
    assert got["exit_code"] == 0


# ── 评审返工回归（P1/P2/P3） ──────────────────────────────────────────


def test_missing_item_reappears_restores_active_and_fts():
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.upsert_record(con, record(), now)
    with db.write_tx() as con:
        assert repo.mark_missing(con, "emby", set(), now) == 1
    with db.read_conn() as con:
        assert repo.search_items(con, query="肖申克", limit=10) == []
        assert con.execute("SELECT COUNT(*) FROM catalog_fts").fetchone()[0] == 0

    # 同一 metadata_hash 重新出现：必须恢复 active、重建 FTS，算一次恢复更新。
    with db.write_tx() as con:
        assert repo.upsert_record(con, record(), now) == "updated"
    with db.read_conn() as con:
        row = con.execute(
            "SELECT status, missing_at FROM catalog_items WHERE source_item_id='123'"
        ).fetchone()
        assert row["status"] == "active"
        assert row["missing_at"] == ""
        assert con.execute("SELECT COUNT(*) FROM catalog_fts").fetchone()[0] == 1
        assert repo.search_items(con, query="肖申克", limit=10)[0]["catalog_id"] == "emby:movie:123"


def test_deleted_item_reappears_also_restores():
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.upsert_record(con, record(), now)
    with db.write_tx() as con:
        repo.mark_missing(con, "emby", set(), now)
    with db.write_tx() as con:
        con.execute("UPDATE catalog_items SET missing_at='2000-01-01T00:00:00+08:00'")
    with db.write_tx() as con:
        assert repo.mark_deleted(con, now, 30, source="emby") == 1
    with db.write_tx() as con:
        assert repo.upsert_record(con, record(), now) == "updated"
    with db.read_conn() as con:
        row = con.execute(
            "SELECT status, missing_at FROM catalog_items WHERE source_item_id='123'"
        ).fetchone()
        assert row["status"] == "active" and row["missing_at"] == ""
        assert repo.search_items(con, query="肖申克", limit=10)


def test_kind_change_moves_catalog_id_children_and_personal_rows():
    from seven_deck import users

    user = users.add_user("alice", "password123")
    now = "2026-12-07T00:00:00+08:00"
    old = record(
        source="abs", source_item_id="x1", kind="audiobook", title="某课程",
        contributors=({"role": "author", "name": "老师"},),
    )
    new = record(
        source="abs", source_item_id="x1", kind="course", title="某课程（课程版）",
        contributors=({"role": "author", "name": "老师"},),
    )
    with db.write_tx() as con:
        assert repo.upsert_record(con, old, now) == "created"
        repo.shelf_upsert(con, user["id"], "abs:audiobook:x1", "in_progress", "", now)
    with db.write_tx() as con:
        assert repo.upsert_record(con, new, now) == "updated"
    with db.read_conn() as con:
        row = con.execute(
            "SELECT catalog_id, kind FROM catalog_items WHERE source='abs' AND source_item_id='x1'"
        ).fetchone()
        assert str(row["catalog_id"]) == "abs:course:x1"
        assert row["kind"] == "course"
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_contributors WHERE catalog_id='abs:course:x1'"
        ).fetchone()[0] == 1
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_contributors WHERE catalog_id='abs:audiobook:x1'"
        ).fetchone()[0] == 0
        shelf = con.execute(
            "SELECT catalog_id FROM catalog_user_shelf WHERE user_id=?", (user["id"],)
        ).fetchone()
        assert str(shelf["catalog_id"]) == "abs:course:x1"
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_fts WHERE catalog_id='abs:course:x1'"
        ).fetchone()[0] == 1
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_fts WHERE catalog_id='abs:audiobook:x1'"
        ).fetchone()[0] == 0
        assert repo.search_items(con, query="课程版", limit=10)[0]["catalog_id"] == "abs:course:x1"


def test_write_failure_in_one_source_does_not_abort_others(monkeypatch):
    original = media_sync.repo.upsert_record

    def flaky(con, rec, now):
        if rec.source == "emby":
            raise sqlite3.IntegrityError("boom")
        return original(con, rec, now)

    monkeypatch.setattr(media_sync.repo, "upsert_record", flaky)

    async def emby(full: bool = False):
        return CatalogFetch(source="emby", items=[record()], complete=True)

    async def abs_fetch(full: bool = False):
        return CatalogFetch(
            source="abs",
            items=[record(source="abs", source_item_id="b1", kind="audiobook", title="三体")],
            complete=True,
        )

    got = asyncio.run(
        media_sync.run(
            apply=True, source="all", fetchers={"emby": emby, "abs": abs_fetch}
        )
    )
    assert got["exit_code"] == 2
    assert any(e["phase"] == "write" and e["source"] == "emby"
               for e in got["source_errors"])
    # 后面的源仍然写进去了
    with db.read_conn() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_items WHERE source='abs' AND source_item_id='b1'"
        ).fetchone()[0] == 1


def test_clean_dedupe_shared_between_dry_run_and_apply(monkeypatch):
    """内网深链清洗后 dry-run 与 apply 的计数要一致（评审 P2-1）。"""
    raw = record(deep_link="http://192.168.1.2:8096/web/index.html?item=123")

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[raw], complete=True)

    first = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert first["catalog"]["created"] == 1
    dry = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    assert dry["catalog"]["created"] == 0
    assert dry["catalog"]["updated"] == 0
    assert dry["catalog"]["unchanged"] == 1


def test_duplicate_and_invalid_records_are_not_indexed(monkeypatch):
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [],
    }
    _patch_weknora(monkeypatch, state)
    good = record()
    duplicate = record()
    invalid = record(source_item_id="bad1", title="")

    async def fetch(full: bool = False):
        return CatalogFetch(
            source="emby", items=[good, duplicate, invalid], complete=True
        )

    dry = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    assert dry["catalog"]["created"] == 1
    assert dry["catalog"]["skipped"] == 2
    assert dry["index"]["creates"] == 1

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["catalog"]["created"] == 1
    assert got["catalog"]["skipped"] == 2
    assert got["index"]["creates"] == 1
    assert len(state["docs"]) == 1
    assert "肖申克的救赎" in state["docs"][0]["title"]
    assert not any(d["title"].startswith(mod.DECK_REF_PREFIX + "emby::bad1::")
                   for d in state["docs"])
    assert got["exit_code"] == 0


def test_apply_verifies_document_body_not_only_title(monkeypatch):
    """PUT 返回 200 但正文没变时必须 verified=False、退出码 2（评审 P2-3）。"""
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [{
            "id": "k1",
            "title": mod.doc_title("emby", "123", "旧标题"),
            "content": "旧正文",
        }],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/v1/knowledge-bases" and request.method == "GET":
            return httpx.Response(200, json={"data": state["kbs"]})
        if p == "/api/v1/models" and request.method == "GET":
            return httpx.Response(200, json={"data": [
                {"id": "rer1", "name": "rr", "type": "Rerank"},
                {"id": "emb1", "name": "bge-m3", "type": "Embedding"},
            ]})
        if p == "/api/v1/knowledge-bases/dk/knowledge" and request.method == "GET":
            docs = [
                {"id": d["id"], "title": d["title"], "parse_status": "completed",
                 "metadata": {"content": d["content"]}}
                for d in state["docs"]
            ]
            return httpx.Response(200, json={"data": docs, "meta": {"total": len(docs)}})
        if p.startswith("/api/v1/knowledge/manual/") and request.method == "PUT":
            # 故意只回 200，不改正文：模拟上游“假成功”。
            return httpx.Response(200, json={"data": {"id": p.rsplit("/", 1)[-1]}})
        return httpx.Response(404, text="no")

    monkeypatch.setattr(
        mod, "make_client",
        lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw),
    )

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[record(title="新标题")], complete=True)

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["index"]["updates"] == 1
    assert got["index"]["verified"] is False
    assert got["index"]["stale_left"] >= 1
    assert got["exit_code"] == 2
    assert state["docs"][0]["content"] == "旧正文"


def test_incremental_cursor_is_read_from_state_and_never_marks_missing():
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.upsert_record(
            con,
            record(source="calibre", source_item_id="7", kind="book", title="旧书"),
            now,
        )
        repo.write_sync_state(con, "calibre", now=now, ok=True, cursor="2026-01-01|7", counts={})

    seen: list[str] = []

    async def fetch(full: bool = False, cursor: str | None = None):
        seen.append(str(cursor or ""))
        return CatalogFetch(
            source="calibre",
            items=[record(source="calibre", source_item_id="8", kind="book", title="新书")],
            complete=True, full_snapshot=False, next_cursor="2026-02-01|8",
        )

    got = asyncio.run(
        media_sync.run(apply=True, source="calibre", fetchers={"calibre": fetch})
    )
    assert seen == ["2026-01-01|7"]
    assert got["catalog"]["created"] == 1
    assert got["catalog"]["missing"] == 0
    assert got["exit_code"] == 2  # WeKnora 未配置，不是源失败
    with db.read_conn() as con:
        assert con.execute(
            "SELECT status FROM catalog_items WHERE source_item_id='7'"
        ).fetchone()[0] == "active"
        assert con.execute(
            "SELECT cursor FROM catalog_sync_state WHERE source='calibre'"
        ).fetchone()[0] == "2026-02-01|8"


def test_dry_run_planned_delete_is_not_a_failure(monkeypatch):
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [{"id": "k1", "title": mod.doc_title("emby", "old1", "旧片"),
                  "content": "旧正文"}],
    }
    _patch_weknora(monkeypatch, state)

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[], complete=True)

    got = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    assert got["index"]["deletes"] == 1
    assert got["exit_code"] == 0


def test_status_snapshot_storage_error_exits_nonzero(monkeypatch):
    from seven_deck import catalog_sync

    monkeypatch.setattr(
        catalog_sync.catalog_svc,
        "status_snapshot",
        lambda: {"ok": False, "error": "storage_unavailable"},
    )
    assert catalog_sync.main(["--status"]) == 2


def test_complete_with_errors_never_marks_missing():
    """即使适配器误报 complete=True，只要带 errors 就不能清旧条目。"""
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.upsert_record(
            con,
            record(source="abs", source_item_id="ep1", kind="podcast_episode", title="第一期"),
            now,
        )
    counts = media_sync._write_source(
        "abs",
        [record(source="abs", source_item_id="p1", kind="podcast", title="某播客")],
        complete=True,
        full_snapshot=True,
        errors=[{"source": "abs", "phase": "episodes", "reason": "500"}],
        skipped=0,
        now=now,
    )
    assert counts["missing"] == 0
    with db.read_conn() as con:
        assert con.execute(
            "SELECT status FROM catalog_items WHERE source_item_id='ep1'"
        ).fetchone()[0] == "active"


def test_skipped_existing_record_is_not_deleted_or_marked_missing(monkeypatch):
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.upsert_record(con, record(source_item_id="d1"), now)
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [{
            "id": "k1",
            "title": mod.doc_title("emby", "d1", "肖申克的救赎"),
            "content": "旧正文",
        }],
    }
    _patch_weknora(monkeypatch, state)

    async def fetch(full: bool = False):
        return CatalogFetch(
            source="emby", items=[record(source_item_id="d1", title="")], complete=True
        )

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["catalog"]["skipped"] == 1
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    assert [d["id"] for d in state["docs"]] == ["k1"]
    with db.read_conn() as con:
        assert con.execute(
            "SELECT status FROM catalog_items WHERE source_item_id='d1'"
        ).fetchone()[0] == "active"


def test_deck_library_body_never_contains_personal_data(monkeypatch):
    from seven_deck import users
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings
    from seven_deck.services import media_catalog as svc

    user = users.add_user("alice", "password123")
    with db.write_tx() as con:
        repo.upsert_record(con, record(), "2026-12-07T00:00:00+08:00")
    secret_note = "只有A知道的备注-9f3b"
    svc.set_my_note(user["id"], "emby:movie:123", secret_note)
    svc.update_my_shelf(user["id"], "emby:movie:123", "in_progress", "私人进度")

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [],
    }
    _patch_weknora(monkeypatch, state)

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[record()], complete=True)

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["index"]["creates"] == 1
    body = "\n".join(d["content"] for d in state["docs"]
                     if d["title"].startswith(mod.DECK_REF_PREFIX))
    assert secret_note not in body
    assert "私人进度" not in body
    assert user["id"] not in body
    assert "alice" not in body


# ── 第二轮评审返工回归（P1-1/P1-2/P2-1/P2-3/P3） ──────────────────────


def test_parent_missing_does_not_abort_and_is_filled_later():
    """父条目不在快照/库根父节点时不得写 NULL 中断整源（评审 P1-1）。"""
    now = "2026-12-07T00:00:00+08:00"
    child = record(
        source_item_id="e1", kind="episode", title="第一集",
        parent_source_item_id="s-late",
    )
    with db.write_tx() as con:
        repo.upsert_record(con, child, now)
        # 父不在库：COALESCE 成空串，而不是 NULL/IntegrityError。
        assert repo.resolve_parents(con, "emby") == 1
    with db.read_conn() as con:
        assert con.execute(
            "SELECT parent_catalog_id FROM catalog_items WHERE source_item_id='e1'"
        ).fetchone()[0] == ""

    parent = record(source_item_id="s-late", kind="series", title="某剧")
    with db.write_tx() as con:
        repo.upsert_record(con, parent, now)
        repo.resolve_parents(con, "emby")
    with db.read_conn() as con:
        assert con.execute(
            "SELECT parent_catalog_id FROM catalog_items WHERE source_item_id='e1'"
        ).fetchone()[0] == "emby:series:s-late"


def test_parent_in_later_batch_does_not_abort_source():
    """父条目排在第 201 条（跨 200 批边界）时整源仍要写成功（评审 P1-1）。"""
    now = "2026-12-07T00:00:00+08:00"
    items = [
        record(
            source_item_id=f"e{i}", kind="episode", title=f"第{i}集",
            parent_source_item_id="s-late",
        )
        for i in range(200)
    ]
    items.append(record(source_item_id="s-late", kind="series", title="某剧"))
    counts = media_sync._write_source(
        "emby", items, complete=False, full_snapshot=False, errors=[],
        skipped=0, now=now,
    )
    assert counts["rows"] == 201
    with db.read_conn() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM catalog_items WHERE source='emby'"
        ).fetchone()[0] == 201
        assert con.execute(
            "SELECT parent_catalog_id FROM catalog_items WHERE source_item_id='e199'"
        ).fetchone()[0] == "emby:series:s-late"


def test_empty_snapshot_never_marks_existing_items_missing(monkeypatch):
    """采集“成功”但 0 条有效记录时，不得把已有 active 条目误标 missing。"""
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "")
    monkeypatch.setattr(settings, "weknora_api_key", "")
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.upsert_record(con, record(source_item_id="m1"), now)

    async def empty(full: bool = False):
        return CatalogFetch(source="emby", items=[], complete=True)

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": empty})
    )
    assert got["catalog"]["missing"] == 0
    assert any(e.get("reason") == "empty_snapshot" for e in got["source_errors"])
    assert got["exit_code"] == 2
    with db.read_conn() as con:
        assert con.execute(
            "SELECT status FROM catalog_items WHERE source_item_id='m1'"
        ).fetchone()[0] == "active"


def test_parse_failed_is_retried_and_dry_run_matches_apply(monkeypatch):
    """解析 failed 后第二次 apply 必须 update；dry-run 与 apply 的 updates 一致。"""
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    monkeypatch.setattr(settings, "catalog_index_parse_timeout", 0)
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [], "parse": "failed", "creates": 0, "updates": 0,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/v1/knowledge-bases" and request.method == "GET":
            return httpx.Response(200, json={"data": state["kbs"]})
        if p == "/api/v1/models" and request.method == "GET":
            return httpx.Response(200, json={"data": [
                {"id": "rer1", "name": "rr", "type": "Rerank"},
                {"id": "emb1", "name": "bge-m3", "type": "Embedding"},
            ]})
        if p == "/api/v1/knowledge-bases/dk/knowledge" and request.method == "GET":
            docs = [
                {"id": d["id"], "title": d["title"], "parse_status": state["parse"],
                 "metadata": {"content": d["content"]}}
                for d in state["docs"]
            ]
            return httpx.Response(200, json={"data": docs, "meta": {"total": len(docs)}})
        if p == "/api/v1/knowledge-bases/dk/knowledge/manual" and request.method == "POST":
            body = json.loads(request.read().decode())
            state["creates"] += 1
            state["docs"].append({"id": "new1", "title": body["title"],
                                  "content": body["content"]})
            return httpx.Response(200, json={"data": {"id": "new1"}})
        if p.startswith("/api/v1/knowledge/manual/") and request.method == "PUT":
            body = json.loads(request.read().decode())
            state["updates"] += 1
            for d in state["docs"]:
                if d["id"] == p.rsplit("/", 1)[-1]:
                    d["title"], d["content"] = body["title"], body["content"]
            state["parse"] = "completed"
            return httpx.Response(200, json={"data": {"id": "new1"}})
        return httpx.Response(404, text="no")

    monkeypatch.setattr(
        mod, "make_client",
        lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler), **kw),
    )

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[record()], complete=True)

    first = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert first["index"]["creates"] == 1
    assert first["index"]["updates"] == 0
    assert first["index"]["pending"] == 1
    assert first["exit_code"] == 2
    with db.read_conn() as con:
        row = con.execute(
            "SELECT indexed_hash, index_status FROM catalog_items WHERE source_item_id='123'"
        ).fetchone()
    assert row["indexed_hash"] == "" and row["index_status"] == "failed"

    dry = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    assert dry["index"]["creates"] == 0
    assert dry["index"]["updates"] == 1

    second = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert second["index"]["updates"] == 1
    assert state["updates"] == 1
    assert second["index"]["pending"] == 0
    assert second["index"]["verified"] is True
    assert second["exit_code"] == 0
    with db.read_conn() as con:
        row = con.execute(
            "SELECT index_status FROM catalog_items WHERE source_item_id='123'"
        ).fetchone()
    assert row["index_status"] == "completed"


def test_dry_run_reports_planned_missing_and_deleted(monkeypatch):
    """dry-run 也要能预览下一次 apply 会标 missing/deleted 的条目（评审 P3）。"""
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "")
    monkeypatch.setattr(settings, "weknora_api_key", "")
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.upsert_record(con, record(source_item_id="keep"), now)
        repo.upsert_record(con, record(source_item_id="gone"), now)
        repo.upsert_record(con, record(source_item_id="old"), now)
        repo.mark_missing(con, "emby", {"keep", "gone"}, now)
        con.execute(
            "UPDATE catalog_items SET missing_at='2000-01-01T00:00:00+08:00' "
            "WHERE source_item_id='old'"
        )

    async def fetch(full: bool = False):
        return CatalogFetch(
            source="emby", items=[record(source_item_id="keep")], complete=True
        )

    dry = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    assert dry["catalog"]["missing"] == 1
    assert dry["catalog"]["deleted"] == 1
    assert dry["applied"] is False


# ── 第四轮评审返工：组级空快照（P1-1） ────────────────────────────────


def _seed_group_case(monkeypatch, *, db_records, docs):
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        for rec in db_records:
            repo.upsert_record(con, rec, now)
        for source in {r.source for r in db_records}:
            repo.write_sync_state(con, source, now=now, ok=True, counts={})
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [
            {"id": f"k{i}", "title": mod.doc_title(d.source, d.source_item_id, d.title),
             "content": media_sync._doc_content(d)}
            for i, d in enumerate(docs)
        ],
    }
    _patch_weknora(monkeypatch, state)
    return state


def test_emby_empty_music_group_keeps_music_and_its_doc(monkeypatch):
    """影视组有数据、音乐组 200 空：音乐不得 missing，文档不得删，退 2。"""
    movie = record(source_item_id="m1", title="肖申克的救赎")
    music = record(
        source_item_id="s1", kind="music_track", title="某首歌",
        deep_link="https://emby.example/web/index.html?appstart=item-s1",
    )
    state = _seed_group_case(
        monkeypatch, db_records=[movie, music], docs=[movie, music]
    )

    async def fetch(full: bool = False):
        return CatalogFetch(
            source="emby", items=[movie], complete=True,
            groups={"video": True, "music_album": True, "music_track": True},
        )

    dry = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    # dry-run 与 apply 共用组级守卫：预览里也不能计划删该组文档，
    # 并且必须同样报出被冻结的组、退 2（评审 P2-1）。
    assert dry["index"]["deletes"] == 0
    assert dry["exit_code"] == 2
    assert dry["sources"][0]["guarded_groups"] == ["music_track"]
    assert any(
        e.get("phase") == "missing_guard" and e.get("reason") == "empty_group"
        and e.get("groups") == ["music_track"]
        for e in dry["source_errors"]
    )

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["exit_code"] == 2
    assert got["catalog"]["missing"] == 0
    guard = [e for e in got["source_errors"]
             if e.get("phase") == "missing_guard" and e.get("reason") == "empty_group"]
    assert guard and guard[0]["groups"] == ["music_track"]
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source_item_id='s1'"
        ).fetchone()[0]
    assert status == "active"
    assert any("某首歌" in d["title"] for d in state["docs"])


def test_abs_empty_book_library_keeps_book_and_its_doc(monkeypatch):
    """播客库有数据、听书库 200 空：书不得 missing，文档不得删，退 2。"""
    book = record(
        source="abs", source_item_id="b1", kind="audiobook", title="三体",
        library_ids=("lb",),
    )
    show = record(
        source="abs", source_item_id="p1", kind="podcast", title="某播客",
        deep_link="https://pod.example", library_ids=("lp",),
    )
    state = _seed_group_case(
        monkeypatch, db_records=[book, show], docs=[book, show]
    )

    async def fetch(full: bool = False):
        return CatalogFetch(
            source="abs", items=[show], complete=True,
            groups={"library:lp": True, "library:lb": True},
        )

    got = asyncio.run(
        media_sync.run(apply=True, source="abs", fetchers={"abs": fetch})
    )
    assert got["exit_code"] == 2
    assert got["catalog"]["missing"] == 0
    guard = [e for e in got["source_errors"]
             if e.get("phase") == "missing_guard" and e.get("reason") == "empty_group"]
    assert guard and guard[0]["groups"] == ["library:lb"]
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='abs' AND source_item_id='b1'"
        ).fetchone()[0]
    assert status == "active"
    assert any("三体" in d["title"] for d in state["docs"])


def test_incomplete_group_does_not_delete_its_docs_but_complete_group_can(monkeypatch):
    """一个组失败只冻结该组；另一个组合法删除仍要对账（不能整源放弃）。"""
    keep = record(source_item_id="m1", title="保留")
    gone = record(source_item_id="m2", title="要下线")
    state = _seed_group_case(
        monkeypatch, db_records=[keep, gone], docs=[keep, gone]
    )

    async def fetch(full: bool = False):
        return CatalogFetch(
            source="emby", items=[keep], complete=False,
            groups={"video": True, "music_album": False, "music_track": False},
            errors=[{"source": "emby", "phase": "collect", "reason": "Timeout"}],
        )

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["exit_code"] == 2
    # video 组完整：m2 消失 → 标 missing，其文档应被删。
    assert got["catalog"]["missing"] == 1
    assert not any("要下线" in d["title"] for d in state["docs"])


def test_legacy_mcp_sync_forces_calibre_full_and_removes_stale_doc(monkeypatch):
    """旧 /mcp sync_library_index：游标存在 + 旧书已删 + 旧文档仍在。

    必须强制全量对账，不能 ok/verified=true 却留陈旧文档（评审 P2-2）。
    """
    import seven_deck.library as lib
    from seven_deck.adapters import weknora as mod
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "http://weknora.test")
    monkeypatch.setattr(settings, "weknora_api_key", "sk-test")
    now = "2026-12-07T00:00:00+08:00"
    old_book = record(source="calibre", source_item_id="7", kind="book", title="已删除的书")
    new_book = record(source="calibre", source_item_id="8", kind="book", title="留下的书")
    with db.write_tx() as con:
        repo.upsert_record(con, old_book, now)
        repo.write_sync_state(
            con, "calibre", now=now, ok=True, cursor="2026-01-01|7", counts={}
        )
    state = {
        "kbs": [{"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}],
        "docs": [{
            "id": "k-old", "title": mod.doc_title("calibre", "7", "已删除的书"),
            "content": media_sync._doc_content(old_book),
        }],
    }
    _patch_weknora(monkeypatch, state)
    calibre_calls: list[bool] = []

    class FakeCalibre:
        def __init__(self, st):
            pass

        async def fetch_catalog(self, *, full: bool = False, cursor: str | None = None):
            calibre_calls.append(full)
            if full:
                return CatalogFetch(
                    source="calibre", items=[new_book], complete=True,
                    full_snapshot=True, groups={"book": True},
                    next_cursor="2026-02-01|8",
                )
            return CatalogFetch(
                source="calibre", items=[], complete=True,
                full_snapshot=False, next_cursor=cursor or "",
            )

    class EmptySource:
        def __init__(self, st, source="emby"):
            self.source = source

        async def fetch_catalog(self, *, full: bool = False, cursor: str | None = None):
            return CatalogFetch(source=self.source, items=[], complete=True)

    monkeypatch.setitem(media_sync._ADAPTERS, "calibre", FakeCalibre)
    monkeypatch.setitem(media_sync._ADAPTERS, "emby", lambda st: EmptySource(st, "emby"))
    monkeypatch.setitem(media_sync._ADAPTERS, "abs", lambda st: EmptySource(st, "abs"))

    got = asyncio.run(lib.sync_index(apply=True))
    assert calibre_calls and calibre_calls[-1] is True
    assert got["ok"] is True and got["verified"] is True
    titles = [d["title"] for d in state["docs"] if d["title"].startswith("deck-item::")]
    assert not any("已删除的书" in t for t in titles)
    assert any("留下的书" in t for t in titles)
    assert got["counts"]["docs_in_weknora_now"] == 1
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='calibre' AND source_item_id='7'"
        ).fetchone()[0]
    assert status == "missing"


def test_calibre_auto_full_due_by_last_full_at(monkeypatch):
    """默认每 24h 自动全量；last_full_at 新鲜时继续走增量游标。"""
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "")
    monkeypatch.setattr(settings, "weknora_api_key", "")
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.write_sync_state(
            con, "calibre", now=now, ok=True, cursor="2026-01-01|7",
            counts={}, full=True,
        )
        con.execute(
            "UPDATE catalog_sync_state SET last_full_at='2000-01-01T00:00:00+08:00' "
            "WHERE source='calibre'"
        )
    calls: list[bool] = []

    async def fetch(full: bool = False, cursor: str | None = None):
        calls.append(full)
        return CatalogFetch(
            source="calibre", items=[], complete=True,
            full_snapshot=full, groups={"book": True} if full else {},
        )

    asyncio.run(media_sync.run(apply=True, source="calibre", fetchers={"calibre": fetch}))
    assert calls[-1] is True
    # 第一次全量成功后 last_full_at 更新；第二次应回到增量。
    asyncio.run(media_sync.run(apply=True, source="calibre", fetchers={"calibre": fetch}))
    assert calls[-1] is False


def test_weknora_list_without_content_refills_via_batch(monkeypatch):
    """列表不回正文时用 docs_by_ids 补齐；补不到仍 None，复查 fail-closed。"""
    from seven_deck.adapters import weknora as mod

    async def fake_docs(st, kb_id):
        return [{"id": "k1", "title": "deck-item::calibre::7::三体",
                 "parse_status": "completed", "content": None}]

    async def fake_batch(st, ids):
        assert ids == ["k1"]
        return [{"id": "k1", "content": "正文"}]

    monkeypatch.setattr(mod, "kb_documents", fake_docs)
    monkeypatch.setattr(mod, "docs_by_ids", fake_batch)
    docs = asyncio.run(media_sync._kb_docs_full("dk"))
    assert docs[0]["content"] == "正文"

    async def empty_batch(st, ids):
        return []

    monkeypatch.setattr(mod, "docs_by_ids", empty_batch)
    docs = asyncio.run(media_sync._kb_docs_full("dk"))
    assert docs[0]["content"] is None


# ── 第五轮评审返工：真实适配器 + 同步层的非法记录/半截清单回归 ──────────


def _patch_adapter_client(monkeypatch, mod, handler):
    monkeypatch.setattr(
        mod, "make_client",
        lambda st, **kw: httpx.AsyncClient(
            transport=httpx.MockTransport(handler), verify=False, **kw
        ),
    )


def test_real_emby_invalid_title_keeps_old_item_and_doc(monkeypatch):
    """真实 Emby 适配器：m1 标题空 + m2 正常 → m1 不 missing、文档不删。"""
    from types import SimpleNamespace

    from seven_deck.adapters import emby as mod
    from seven_deck.adapters.emby import EmbyAdapter

    old = record(source_item_id="m1", title="旧片名")
    good = record(source_item_id="m2", title="正常片")
    state = _seed_group_case(monkeypatch, db_records=[old, good], docs=[old, good])

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "Movie,Series,Episode":
            return httpx.Response(200, json={"TotalRecordCount": 2, "Items": [
                {"Id": "m1", "Name": "", "Type": "Movie", "People": []},
                {"Id": "m2", "Name": "正常片", "Type": "Movie", "People": []},
            ]})
        return httpx.Response(200, json={"TotalRecordCount": 0, "Items": []})

    _patch_adapter_client(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )

    async def fetch(full: bool = False):
        return await EmbyAdapter(st).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["exit_code"] == 0, got
    assert got["sources"][0]["invalid"] == 1
    assert got["catalog"]["skipped"] == 1
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='emby' AND source_item_id='m1'"
        ).fetchone()[0]
    assert status == "active"
    assert any("旧片名" in d["title"] for d in state["docs"])


def test_real_abs_invalid_title_keeps_old_item_and_doc(monkeypatch):
    """真实 ABS 适配器：b1 标题空 + b2 正常 → b1 不 missing、文档不删。"""
    from types import SimpleNamespace

    from seven_deck.adapters import abs as mod
    from seven_deck.adapters.abs import AbsAdapter

    old = record(source="abs", source_item_id="b1", kind="audiobook",
                 title="旧书", library_ids=("lb",))
    good = record(source="abs", source_item_id="b2", kind="audiobook",
                  title="正常书", library_ids=("lb",))
    state = _seed_group_case(monkeypatch, db_records=[old, good], docs=[old, good])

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

    _patch_adapter_client(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )

    async def fetch(full: bool = False):
        return await AbsAdapter(st).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="abs", fetchers={"abs": fetch})
    )
    assert got["exit_code"] == 0, got
    assert got["sources"][0]["invalid"] == 1
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='abs' AND source_item_id='b1'"
        ).fetchone()[0]
    assert status == "active"
    assert any("旧书" in d["title"] for d in state["docs"])


def test_real_calibre_invalid_title_keeps_old_item_and_doc(tmp_path, monkeypatch):
    """真实 Calibre 适配器：7 标题空 + 8 正常 → 7 不 missing、文档不删。"""
    from types import SimpleNamespace

    from seven_deck.adapters.calibre import CalibreAdapter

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
    old = record(source="calibre", source_item_id="7", kind="book", title="旧书")
    good = record(source="calibre", source_item_id="8", kind="book", title="正常书")
    state = _seed_group_case(monkeypatch, db_records=[old, good], docs=[old, good])
    st = SimpleNamespace(
        calibre_metadata_db=str(path), calibre_public="https://book.example",
        verify_tls=False,
    )

    async def fetch(full: bool = False, cursor: str | None = None):
        return await CalibreAdapter(st).fetch_catalog(full=True, cursor=cursor)

    got = asyncio.run(
        media_sync.run(apply=True, source="calibre", fetchers={"calibre": fetch})
    )
    assert got["exit_code"] == 0, got
    assert got["sources"][0]["invalid"] == 1
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='calibre' AND source_item_id='7'"
        ).fetchone()[0]
    assert status == "active"
    assert any("旧书" in d["title"] for d in state["docs"])


def test_real_emby_partial_page_freezes_group(monkeypatch):
    """真实 Emby：total=2 只回 1 条后空页 → 不 missing、不删文档、退 2。"""
    from types import SimpleNamespace

    from seven_deck.adapters import emby as mod
    from seven_deck.adapters.emby import EmbyAdapter

    m1 = record(source_item_id="m1", title="甲")
    m2 = record(source_item_id="m2", title="乙")
    state = _seed_group_case(monkeypatch, db_records=[m1, m2], docs=[m1, m2])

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

    _patch_adapter_client(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )

    async def fetch(full: bool = False):
        return await EmbyAdapter(st).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["exit_code"] == 2
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    assert any(e.get("reason") == "partial_page" for e in got["source_errors"])
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='emby' AND source_item_id='m2'"
        ).fetchone()[0]
    assert status == "active"
    assert any("乙" in d["title"] for d in state["docs"])


def test_real_emby_pagination_overlap_keeps_unseen_items_and_docs(monkeypatch):
    """真实 Emby 两页重叠（total=4，只出现 m1/m2/m3）→ m4 不 missing、文档不删、退 2。"""
    from types import SimpleNamespace

    from seven_deck.adapters import emby as mod
    from seven_deck.adapters.emby import EmbyAdapter

    items = [record(source_item_id=f"m{i}", title=f"片{i}") for i in range(1, 5)]
    state = _seed_group_case(monkeypatch, db_records=items, docs=items)
    pages = {
        0: [
            {"Id": "m1", "Name": "片1", "Type": "Movie", "People": []},
            {"Id": "m2", "Name": "片2", "Type": "Movie", "People": []},
        ],
        2: [
            {"Id": "m2", "Name": "片2", "Type": "Movie", "People": []},
            {"Id": "m3", "Name": "片3", "Type": "Movie", "People": []},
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

    _patch_adapter_client(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )

    async def fetch(full: bool = False):
        return await EmbyAdapter(st).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["exit_code"] == 2
    assert got["sources"][0]["groups"]["video"] is False
    assert got["catalog"]["missing"] == 0
    assert got["catalog"]["deleted"] == 0
    assert got["index"]["deletes"] == 0
    assert any(e.get("reason") == "pagination_duplicate" for e in got["source_errors"])
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='emby' AND source_item_id='m4'"
        ).fetchone()[0]
    assert status == "active"
    assert any("片4" in d["title"] for d in state["docs"])


def test_real_emby_missing_type_keeps_old_item_and_doc(monkeypatch):
    """真实 Emby：m2 缺 Type → m2 active、文档不删、invalid>0、missing/deletes=0。"""
    from types import SimpleNamespace

    from seven_deck.adapters import emby as mod
    from seven_deck.adapters.emby import EmbyAdapter

    m1 = record(source_item_id="m1", title="甲")
    m2 = record(source_item_id="m2", title="乙")
    m3 = record(source_item_id="m3", title="丙")
    state = _seed_group_case(monkeypatch, db_records=[m1, m2, m3], docs=[m1, m2, m3])

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "Movie,Series,Episode":
            return httpx.Response(200, json={"TotalRecordCount": 3, "Items": [
                {"Id": "m1", "Name": "甲", "Type": "Movie", "People": []},
                {"Id": "m2", "Name": "乙", "People": []},
                {"Id": "m3", "Name": "丙", "Type": "Movie", "People": []},
            ]})
        return httpx.Response(200, json={"TotalRecordCount": 0, "Items": []})

    _patch_adapter_client(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )

    async def fetch(full: bool = False):
        return await EmbyAdapter(st).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["exit_code"] == 2
    assert got["sources"][0]["invalid"] == 1
    assert got["catalog"]["skipped"] == 1
    assert got["catalog"]["missing"] == 0
    assert got["catalog"]["deleted"] == 0
    assert got["index"]["deletes"] == 0
    assert any(e.get("reason") == "invalid_type" for e in got["source_errors"])
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='emby' AND source_item_id='m2'"
        ).fetchone()[0]
    assert status == "active"
    assert any("乙" in d["title"] for d in state["docs"])


def test_real_emby_music_missing_type_keeps_old_album_and_doc(monkeypatch):
    """真实 Emby 音乐：al2 缺 Type → al2 active、文档不删、invalid>0。"""
    from types import SimpleNamespace

    from seven_deck.adapters import emby as mod
    from seven_deck.adapters.emby import EmbyAdapter

    al1 = record(source_item_id="al1", kind="music_album", title="专辑甲",
                 deep_link="https://emby.example/web/index.html?appstart=item-al1")
    al2 = record(source_item_id="al2", kind="music_album", title="专辑乙",
                 deep_link="https://emby.example/web/index.html?appstart=item-al2")
    state = _seed_group_case(monkeypatch, db_records=[al1, al2], docs=[al1, al2])

    def handler(request: httpx.Request) -> httpx.Response:
        include = request.url.params.get("IncludeItemTypes", "")
        if include == "MusicAlbum":
            return httpx.Response(200, json={"TotalRecordCount": 2, "Items": [
                {"Id": "al1", "Name": "专辑甲", "Type": "MusicAlbum"},
                {"Id": "al2", "Name": "专辑乙"},
            ]})
        return httpx.Response(200, json={"TotalRecordCount": 0, "Items": []})

    _patch_adapter_client(monkeypatch, mod, handler)
    st = SimpleNamespace(
        emby_url="http://emby.test", emby_public="https://emby.example",
        emby_key="key", emby_user="u1", verify_tls=False,
    )

    async def fetch(full: bool = False):
        return await EmbyAdapter(st).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["exit_code"] == 2
    assert got["sources"][0]["groups"]["music_album"] is False
    assert got["sources"][0]["invalid"] == 1
    assert got["catalog"]["missing"] == 0
    assert got["catalog"]["deleted"] == 0
    assert got["index"]["deletes"] == 0
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='emby' AND source_item_id='al2'"
        ).fetchone()[0]
    assert status == "active"
    assert any("专辑乙" in d["title"] for d in state["docs"])


def test_dry_run_deleted_matches_apply_when_group_guarded(monkeypatch):
    """守卫 + 历史 missing 行：dry-run 的 deleted 必须与 apply 同为 0（P2-1）。"""
    movie = record(source_item_id="m1", title="在架")
    music = record(source_item_id="s1", kind="music_track", title="某首歌")
    gone = record(source_item_id="m2", title="历史下线")
    _seed_group_case(monkeypatch, db_records=[movie, music, gone], docs=[movie, music])
    now = "2026-12-07T00:00:00+08:00"
    with db.write_tx() as con:
        repo.mark_missing(con, "emby", {"m1", "s1"}, now)
        con.execute(
            "UPDATE catalog_items SET missing_at='2000-01-01T00:00:00+08:00' "
            "WHERE source_item_id='m2'"
        )

    async def fetch(full: bool = False):
        return CatalogFetch(
            source="emby", items=[movie], complete=True,
            groups={"video": True, "music_album": True, "music_track": True},
        )

    dry = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert dry["catalog"]["deleted"] == got["catalog"]["deleted"] == 0
    assert dry["catalog"]["missing"] == got["catalog"]["missing"] == 0
    assert dry["exit_code"] == got["exit_code"] == 2
    assert dry["sources"][0]["guarded_groups"] == ["music_track"]
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source_item_id='m2'"
        ).fetchone()[0]
    assert status == "missing"


def test_dry_run_non_grouped_empty_scope_is_guarded(monkeypatch):
    """无 groups 的自定义 fetcher：apply 会冻结空 scope，dry-run 也要报守卫（P3-1）。"""
    keep = record(source_item_id="m1", title="保留")
    music = record(source_item_id="s1", kind="music_track", title="歌")
    _seed_group_case(monkeypatch, db_records=[keep, music], docs=[keep, music])

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[keep], complete=True)

    dry = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert dry["sources"][0]["guarded_groups"] == ["music_track"]
    assert dry["exit_code"] == 2
    assert dry["catalog"]["missing"] == got["catalog"]["missing"] == 0
    assert dry["catalog"]["deleted"] == got["catalog"]["deleted"] == 0
    assert got["index"]["deletes"] == 0


def test_dry_run_warns_when_db_schema_not_migrated(monkeypatch):
    """v2 旧库上 dry-run 现状为空：报告要显式提示先迁移（P3-4）。"""
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "weknora_url", "")
    monkeypatch.setattr(settings, "weknora_api_key", "")
    con = sqlite3.connect(db.db_path())
    con.execute("PRAGMA user_version=2")
    con.commit()
    con.close()

    async def fetch(full: bool = False):
        return CatalogFetch(source="emby", items=[record()], complete=True)

    report = asyncio.run(
        media_sync.run(apply=False, source="emby", fetchers={"emby": fetch})
    )
    assert report["schema_version"] == 2
    assert "未迁移" in report["note"]
    assert report["catalog"]["created"] == 1


def test_real_abs_partial_list_freezes_library(monkeypatch):
    """真实 ABS：total=2 只回 1 条且翻不动 → 不 missing、不删文档、退 2。"""
    from types import SimpleNamespace

    from seven_deck.adapters import abs as mod
    from seven_deck.adapters.abs import AbsAdapter

    b1 = record(source="abs", source_item_id="b1", kind="audiobook",
                title="书甲", library_ids=("lb",))
    b2 = record(source="abs", source_item_id="b2", kind="audiobook",
                title="书乙", library_ids=("lb",))
    state = _seed_group_case(monkeypatch, db_records=[b1, b2], docs=[b1, b2])

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
            ]})
        if p == "/api/libraries/lb/items":
            return httpx.Response(200, json={"total": 2, "results": [
                {"id": "b1", "media": {"metadata": {"title": "书甲"}}},
            ]})
        return httpx.Response(404)

    _patch_adapter_client(monkeypatch, mod, handler)
    st = SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )

    async def fetch(full: bool = False):
        return await AbsAdapter(st).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="abs", fetchers={"abs": fetch})
    )
    assert got["exit_code"] == 2
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    assert any(e.get("reason") == "partial_list" for e in got["source_errors"])
    with db.read_conn() as con:
        status = con.execute(
            "SELECT status FROM catalog_items WHERE source='abs' AND source_item_id='b2'"
        ).fetchone()[0]
    assert status == "active"
    assert any("书乙" in d["title"] for d in state["docs"])


def test_apply_reports_actual_embedding_model_name(monkeypatch):
    """apply 报告要带实际 embedding 模型名，便于多模型环境核对（P3-1）。"""
    item = record(source_item_id="m1", title="某片")
    _seed_group_case(monkeypatch, db_records=[item], docs=[item])

    async def fetch(full: bool = False):
        return CatalogFetch(
            source="emby", items=[item], complete=True,
            groups={"video": True, "music_album": True, "music_track": True},
        )

    got = asyncio.run(
        media_sync.run(apply=True, source="emby", fetchers={"emby": fetch})
    )
    assert got["index"]["embedding_model"] == "bge-m3"


def _abs_st() -> object:
    from types import SimpleNamespace

    return SimpleNamespace(
        abs_url="http://abs.test", abs_public="https://abs.example", abs_key="key",
        abs_user="u1", ting_public="", pod_public="", catalog_course_library_ids=(),
        verify_tls=False,
    )


def _item_status(source: str, item_id: str) -> str:
    with db.read_conn() as con:
        return con.execute(
            "SELECT status FROM catalog_items WHERE source=? AND source_item_id=?",
            (source, item_id),
        ).fetchone()[0]


def test_real_abs_podcast_show_unavailable_freezes_library(monkeypatch):
    """真实 ABS：父节目标题空 + 同库正常节目 → 旧单集不 missing、文档不删（第六轮 P1）。"""
    from seven_deck.adapters import abs as mod
    from seven_deck.adapters.abs import AbsAdapter

    p1 = record(source="abs", source_item_id="p1", kind="podcast", title="旧播客",
                deep_link="https://pod.example/#/show/p1", library_ids=("lp",))
    ep1 = record(source="abs", source_item_id="ep1", kind="podcast_episode",
                 title="第一期", subtitle="旧播客", parent_source_item_id="p1",
                 deep_link="https://pod.example/#/show/p1", library_ids=("lp",))
    p2 = record(source="abs", source_item_id="p2", kind="podcast", title="另一档播客",
                deep_link="https://pod.example/#/show/p2", library_ids=("lp",))
    ep2 = record(source="abs", source_item_id="ep2", kind="podcast_episode",
                 title="第二期", subtitle="另一档播客", parent_source_item_id="p2",
                 deep_link="https://pod.example/#/show/p2", library_ids=("lp",))
    state = _seed_group_case(
        monkeypatch, db_records=[p1, ep1, p2, ep2], docs=[p1, ep1, p2, ep2]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lp", "name": "播客", "mediaType": "podcast"},
            ]})
        if path == "/api/libraries/lp/items":
            return httpx.Response(200, json={"total": 2, "results": [
                {"id": "p1", "media": {"metadata": {"title": ""}}},
                {"id": "p2", "media": {"metadata": {"title": "另一档播客"}}},
            ]})
        if path == "/api/items/p2":
            return httpx.Response(200, json={"media": {"episodes": [
                {"id": "ep2", "title": "第二期"},
            ]}})
        return httpx.Response(404)

    _patch_adapter_client(monkeypatch, mod, handler)

    async def fetch(full: bool = False):
        return await AbsAdapter(_abs_st()).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="abs", fetchers={"abs": fetch})
    )
    assert got["exit_code"] == 2, got
    assert got["sources"][0]["groups"]["library:lp"] is False
    assert any(e.get("reason") == "show_unavailable" for e in got["source_errors"])
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    # 旧单集仍 active，文档保留；父节目自身也仍 active（invalid_keys 保护）。
    assert _item_status("abs", "ep1") == "active"
    assert _item_status("abs", "p1") == "active"
    assert any("第一期" in d["title"] for d in state["docs"])


def test_real_abs_podcast_episode_without_id_freezes_library(monkeypatch):
    """真实 ABS：详情里单集元素缺 id / 非对象 → 冻结该库，旧单集不丢（第六轮 P1）。"""
    from seven_deck.adapters import abs as mod
    from seven_deck.adapters.abs import AbsAdapter

    p1 = record(source="abs", source_item_id="p1", kind="podcast", title="某播客",
                deep_link="https://pod.example/#/show/p1", library_ids=("lp",))
    ep1 = record(source="abs", source_item_id="ep1", kind="podcast_episode",
                 title="第一期", subtitle="某播客", parent_source_item_id="p1",
                 deep_link="https://pod.example/#/show/p1", library_ids=("lp",))
    state = _seed_group_case(monkeypatch, db_records=[p1, ep1], docs=[p1, ep1])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lp", "name": "播客", "mediaType": "podcast"},
            ]})
        if path == "/api/libraries/lp/items":
            return httpx.Response(200, json={"total": 1, "results": [
                {"id": "p1", "media": {"metadata": {"title": "某播客"}}},
            ]})
        if path == "/api/items/p1":
            return httpx.Response(200, json={"media": {"episodes": [
                {"id": "ep2", "title": "第二期"},
                {"title": "缺 id 的一期"},
                "不是对象",
            ]}})
        return httpx.Response(404)

    _patch_adapter_client(monkeypatch, mod, handler)

    async def fetch(full: bool = False):
        return await AbsAdapter(_abs_st()).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="abs", fetchers={"abs": fetch})
    )
    assert got["exit_code"] == 2, got
    assert got["sources"][0]["groups"]["library:lp"] is False
    assert any(e.get("reason") == "episode_unavailable" for e in got["source_errors"])
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    assert _item_status("abs", "ep1") == "active"
    assert any("第一期" in d["title"] for d in state["docs"])


def test_real_abs_malformed_library_row_freezes_library(monkeypatch):
    """真实 ABS：库列表有非对象/缺 id 行 → 整库冻结，旧条目不 missing（第六轮 P2）。"""
    from seven_deck.adapters import abs as mod
    from seven_deck.adapters.abs import AbsAdapter

    b1 = record(source="abs", source_item_id="b1", kind="audiobook",
                title="书甲", library_ids=("lb",))
    b2 = record(source="abs", source_item_id="b2", kind="audiobook",
                title="书乙", library_ids=("lb",))
    state = _seed_group_case(monkeypatch, db_records=[b1, b2], docs=[b1, b2])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
            ]})
        if path == "/api/libraries/lb/items":
            # total 恰好等于合法 id 数，旧实现会误当完整快照。
            return httpx.Response(200, json={"total": 1, "results": [
                {"id": "b1", "media": {"metadata": {"title": "书甲"}}},
                {"media": {"metadata": {"title": "缺 id 的书"}}},
                "不是对象",
            ]})
        return httpx.Response(404)

    _patch_adapter_client(monkeypatch, mod, handler)

    async def fetch(full: bool = False):
        return await AbsAdapter(_abs_st()).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="abs", fetchers={"abs": fetch})
    )
    assert got["exit_code"] == 2, got
    assert got["sources"][0]["groups"]["library:lb"] is False
    assert any(e.get("reason") == "malformed_page" for e in got["source_errors"])
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    assert _item_status("abs", "b2") == "active"
    assert any("书乙" in d["title"] for d in state["docs"])


def test_real_abs_total_zero_with_rows_freezes_library(monkeypatch):
    """真实 ABS：total=0 却带回非空行是自相矛盾快照 → 整库冻结，旧条目不丢。

    评审第七轮 P2：旧实现在 total=0 时直接宣称完整，本次未返回的旧条目会被
    标 missing 并删 WeKnora 文档，而退出码仍为 0。
    """
    from seven_deck.adapters import abs as mod
    from seven_deck.adapters.abs import AbsAdapter

    b1 = record(source="abs", source_item_id="b1", kind="audiobook",
                title="书甲", library_ids=("lb",))
    b2 = record(source="abs", source_item_id="b2", kind="audiobook",
                title="书乙", library_ids=("lb",))
    state = _seed_group_case(monkeypatch, db_records=[b1, b2], docs=[b1, b2])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/libraries":
            return httpx.Response(200, json={"libraries": [
                {"id": "lb", "name": "听书", "mediaType": "book"},
            ]})
        if path == "/api/libraries/lb/items":
            # 上游/代理不自洽：声明 0 条却返回 1 条。不能当完整快照。
            return httpx.Response(200, json={"total": 0, "results": [
                {"id": "b1", "media": {"metadata": {"title": "书甲"}}},
            ]})
        return httpx.Response(404)

    _patch_adapter_client(monkeypatch, mod, handler)

    async def fetch(full: bool = False):
        return await AbsAdapter(_abs_st()).fetch_catalog()

    got = asyncio.run(
        media_sync.run(apply=True, source="abs", fetchers={"abs": fetch})
    )
    assert got["exit_code"] == 2, got
    assert got["sources"][0]["groups"]["library:lb"] is False
    assert any(e.get("reason") == "total_unknown" for e in got["source_errors"])
    assert got["catalog"]["missing"] == 0
    assert got["index"]["deletes"] == 0
    assert _item_status("abs", "b2") == "active"
    assert any("书乙" in d["title"] for d in state["docs"])
