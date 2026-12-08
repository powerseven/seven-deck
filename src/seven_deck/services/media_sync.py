"""家庭媒体目录同步与 WeKnora 索引（decisions/0098）。

一条写路径：
  adapters.fetch_catalog() -> CatalogRecord -> catalog_items（SQLite）
                                          -> WeKnora deck-library（唯一语义缓存）

- 默认 dry-run，不写 DB/不建库/不写文档；
- 幂等：`metadata_hash` 相同不算更新，重复 apply 计数为 0；
- 单源失败隔离：`complete=False` 时绝不把该源条目标 missing；
- 只处理 `deck-item::` 文档，其他知识库/文档零改动。
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any

from .. import db
from ..adapters import weknora
from ..adapters.abs import AbsAdapter
from ..adapters.calibre import CalibreAdapter
from ..adapters.emby import EmbyAdapter
from ..config import settings
from ..models import CatalogFetch, CatalogRecord
from ..repository import media_catalog as repo

SOURCES = ("emby", "abs", "calibre")
_ADAPTERS = {"emby": EmbyAdapter, "abs": AbsAdapter, "calibre": CalibreAdapter}
_LOCK_KEY = "catalog_sync_lock"
_LOCK_TTL_SECONDS = 6 * 3600
_BATCH = 200

#: 只删 deck 自己建的文档；其他前缀永远不碰。
DECK_PREFIX = weknora.DECK_REF_PREFIX
log = logging.getLogger(__name__)


class SyncError(RuntimeError):
    """不可恢复的同步错误（迁移/锁/参数），CLI 退出码 1。"""


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _owner() -> str:
    return f"pid:{__import__('os').getpid()}:{int(time.time())}"


def _full_due(last_full_at: str, hours: int) -> bool:
    """Calibre 是否到了该做一次全量 ID 对账的时间。

    增量游标看不到“书被删掉”；旧游标/没有 last_full_at 的库必须先全量一次。
    `hours<=0` 关闭自动全量（只认手工 --full 与旧 /mcp 入口）。
    """
    if hours <= 0:
        return False
    if not last_full_at:
        return True
    try:
        last = datetime.fromisoformat(last_full_at)
    except ValueError:
        return True
    now = datetime.now().astimezone()
    if last.tzinfo is None:
        last = last.replace(tzinfo=now.tzinfo)
    return now - last >= timedelta(hours=hours)


def _acquire_lock(owner: str) -> bool:
    now = time.time()
    with db.write_tx() as con:
        row = con.execute(
            "SELECT value_json, updated FROM runtime_state WHERE key=?", (_LOCK_KEY,)
        ).fetchone()
        if row is not None:
            try:
                data = __import__("json").loads(row["value_json"] or "{}")
            except Exception as exc:  # noqa: BLE001
                log.warning("catalog sync lock unreadable: %s", type(exc).__name__)
                data = {}
            if float(row["updated"] or 0) + float(data.get("expires_in") or _LOCK_TTL_SECONDS) > now:
                return False
        con.execute(
            "INSERT OR REPLACE INTO runtime_state(key, value_json, updated) VALUES(?,?,?)",
            (
                _LOCK_KEY,
                __import__("json").dumps(
                    {"owner": owner, "expires_in": _LOCK_TTL_SECONDS}, ensure_ascii=False
                ),
                now,
            ),
        )
    return True


def _release_lock() -> None:
    try:
        with db.write_tx() as con:
            con.execute("DELETE FROM runtime_state WHERE key=?", (_LOCK_KEY,))
    except db.DatabaseError:
        pass


def _read_snapshot() -> tuple[
    dict[tuple[str, str], dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]]
]:
    """只读现状：条目哈希、同步状态、个人数据统计（dry-run 不建库）。"""
    if not db.db_path().is_file():
        return {}, {}, []
    try:
        with db.read_existing() as con:
            rows = con.execute(
                "SELECT source, source_item_id, catalog_id, metadata_hash, indexed_hash, "
                "index_status, status, kind, missing_at, library_ids_json FROM catalog_items"
            ).fetchall()
            states = repo.all_sync_states(con)
            personal = [
                {"table": "catalog_user_shelf",
                 "rows": int(con.execute("SELECT COUNT(*) FROM catalog_user_shelf").fetchone()[0])},
                {"table": "catalog_user_notes",
                 "rows": int(con.execute("SELECT COUNT(*) FROM catalog_user_notes").fetchone()[0])},
            ]
    except (db.DatabaseError, sqlite3.Error):
        return {}, {}, []
    by_key = {
        (str(r["source"]), str(r["source_item_id"])): {
            "catalog_id": str(r["catalog_id"]),
            "metadata_hash": str(r["metadata_hash"]),
            "indexed_hash": str(r["indexed_hash"]),
            "index_status": str(r["index_status"]),
            "status": str(r["status"]),
            "kind": str(r["kind"]),
            "library_ids": _parse_library_ids(r["library_ids_json"]),
            "missing_at": str(r["missing_at"] or ""),
        }
        for r in rows
    }
    return by_key, states, personal


def _schema_version() -> int | None:
    """只读当前库 `PRAGMA user_version`；库不存在/读不了返回 None。

    dry-run 不建库、不迁移；旧 v2 库上 `catalog_items` 还不存在，现状会被当成
    空，报告需要显式提示“先迁移”，否则预览会显示全部 created（评审 P3-4）。
    """
    if not db.db_path().is_file():
        return None
    try:
        with db.read_existing() as con:
            return int(con.execute("PRAGMA user_version").fetchone()[0])
    except (db.DatabaseError, sqlite3.Error):
        return None


def _prepare_records(
    source: str,
    raw_items: list[CatalogRecord],
    invalid_keys: set[tuple[str, str]] | None = None,
) -> tuple[list[CatalogRecord], int, set[tuple[str, str]]]:
    """清洗 + 校验 + 按 (source,id) 去重，一次给 SQLite / dry-run / WeKnora 共用。

    返回 `(valid, skipped, protected)`：`protected` 是没能进入 Catalog 的
    `(source,id)`，索引层绝不能为它们建新文档，也不能把旧文档当陈旧删掉。
    `invalid_keys` 是适配器看到 id 但字段非法、没有产出 CatalogRecord 的键；
    它们同样进入 protected，避免旧条目被标 missing / 文档被删（评审 P1-1）。
    """
    valid: list[CatalogRecord] = []
    protected: set[tuple[str, str]] = set()
    seen: set[tuple[str, str]] = set()
    skipped = 0
    for raw_key in invalid_keys or set():
        key = (str(raw_key[0]), str(raw_key[1]))
        if key[0] != source or not key[1]:
            continue
        protected.add(key)
        skipped += 1
    for raw in raw_items:
        raw_key = (str(getattr(raw, "source", "") or source),
                   str(getattr(raw, "source_item_id", "") or ""))
        try:
            record = _clean(raw)
            repo.make_catalog_id(record.source, record.kind, record.source_item_id)
        except ValueError:
            skipped += 1
            protected.add(raw_key)
            continue
        key = (record.source, record.source_item_id)
        if key in seen:
            skipped += 1
            continue
        seen.add(key)
        valid.append(record)
    return valid, skipped, protected


def _parse_library_ids(raw: Any) -> list[str]:
    try:
        data = __import__("json").loads(str(raw or "[]"))
    except (ValueError, TypeError):
        data = []
    if not isinstance(data, list):
        return []
    return [str(x) for x in data if x]


def _scope_key(source: str, kind: str, library_ids: list[str] | tuple[str, ...] = ()) -> str:
    """条目所属的组/库 scope，必须与适配器 `CatalogFetch.groups` 的键一致。

    - Emby: video / music_album / music_track
    - ABS: library:<library_id>（同一库内 book/podcast 各自完整）
    - Calibre: book
    """
    if source == "abs":
        lib = str(library_ids[0]) if library_ids else ""
        return f"library:{lib}"
    if source == "emby":
        return "video" if kind in {"movie", "series", "episode"} else str(kind)
    return "book"


def _row_scope(source: str, row: dict[str, Any]) -> str:
    return _scope_key(source, str(row.get("kind") or ""), row.get("library_ids") or [])


def _scope_of_record(record: CatalogRecord) -> str:
    return _scope_key(record.source, record.kind, list(record.library_ids or ()))


def _empty_snapshot_sources(
    records: dict[str, list[CatalogRecord]],
    existing: dict[tuple[str, str], dict[str, Any]],
    snapshot_sources: set[str],
    grouped_sources: set[str] | None = None,
) -> set[str]:
    """本次有效记录为 0、但库里还有 active 条目的源（仅无组级信息的源）。

    这通常意味着端点被上游无视 / 过滤器失效（recon 的 CollectionFolder 形态）。
    没有明确空库证据时不允许做全量 missing 判定（评审 P1-2）。
    有组级信息的源交给 `_write_source` 按组守卫（评审 P1-1）。
    """
    active_sources = {
        source for (source, _item_id), current in existing.items()
        if current.get("status") == "active"
    }
    grouped = grouped_sources or set()
    return {
        source for source in snapshot_sources
        if source not in grouped and not records.get(source) and source in active_sources
    }


def _dry_plan(
    records: dict[str, list[CatalogRecord]],
    existing: dict[tuple[str, str], dict[str, Any]],
    *,
    snapshot_sources: set[str] | None = None,
    group_scopes: dict[str, set[str]] | None = None,
    guarded_scopes: dict[str, set[str]] | None = None,
    protected_keys: set[tuple[str, str]] | None = None,
    now: str = "",
    retention_days: int = 0,
) -> dict[str, int]:
    created = updated = unchanged = 0
    desired: set[tuple[str, str]] = set()
    for source, items in records.items():
        for record in items:
            key = (source, record.source_item_id)
            desired.add(key)
            current = existing.get(key)
            if current is None:
                created += 1
            elif (
                current["metadata_hash"] != repo.metadata_hash(record)
                or current.get("status") != "active"
            ):
                # missing/deleted 重新出现必须算一次恢复更新，而不是 unchanged。
                updated += 1
            else:
                unchanged += 1

    missing = deleted = 0
    scoped = group_scopes or {}
    eligible = set(snapshot_sources or set()) | set(scoped)
    if eligible:
        protected = protected_keys or set()
        desired_by_scope: dict[tuple[str, str], set[str]] = {}
        for source, items in records.items():
            for record in items:
                desired_by_scope.setdefault((source, _scope_of_record(record)), set()).add(
                    record.source_item_id
                )
        active_by_scope: dict[tuple[str, str], set[str]] = {}
        for (source, _item_id), current in existing.items():
            if current.get("status") != "active":
                continue
            scope = _row_scope(source, current)
            active_by_scope.setdefault((source, scope), set()).add(_item_id)
        # 某组这次 0 条、但库里该组仍有 active：视为端点/库异常，不做 missing。
        # 调用方传入 `_planned_guards()` 时以它为准（与 apply 同一份口径）；
        # 否则按 group_scopes 自行推导（兼容直接调用本函数的测试/工具）。
        guarded: set[tuple[str, str]] = set()
        if guarded_scopes is not None:
            for source, scopes in guarded_scopes.items():
                for scope in scopes:
                    guarded.add((source, scope))
        else:
            for source, scopes in scoped.items():
                for scope in scopes:
                    if (
                        not desired_by_scope.get((source, scope))
                        and active_by_scope.get((source, scope))
                    ):
                        guarded.add((source, scope))
        # apply 的 `_write_source` 只要发现任何守卫，就整源冻结 deleted 推进；
        # dry-run 必须用同一口径，否则预览的 deleted 会比 apply 多（评审 P2-1）。
        guarded_sources = set(guarded_scopes or {})
        cutoff = ""
        if now:
            try:
                cutoff = (
                    datetime.fromisoformat(now)
                    - timedelta(days=max(0, int(retention_days)))
                ).isoformat()
            except ValueError:
                cutoff = now
        for key, current in existing.items():
            source = key[0]
            if source not in eligible or key in desired or key in protected:
                continue
            scope = _row_scope(source, current)
            if source in scoped and scope not in scoped[source]:
                continue
            if (source, scope) in guarded:
                continue
            status = current.get("status")
            if status == "active":
                missing += 1
            elif source in guarded_sources:
                # 与 apply 的整源冻结一致：有守卫时不推进历史 missing → deleted。
                continue
            elif status == "missing" and cutoff and current.get("missing_at"):
                try:
                    if datetime.fromisoformat(str(current["missing_at"])) <= datetime.fromisoformat(cutoff):
                        deleted += 1
                except (TypeError, ValueError):
                    continue
    return {
        "created": created, "updated": updated, "unchanged": unchanged,
        "missing": missing, "deleted": deleted,
    }


def _chunks(seq: list, size: int):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


def _write_source(
    source: str,
    records: list[CatalogRecord],
    *,
    complete: bool,
    full_snapshot: bool,
    errors: list[dict[str, str]],
    skipped: int,
    now: str,
    protected_keys: set[tuple[str, str]] | None = None,
    groups: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """把已清洗/去重/校验过的记录写进 SQLite；不再在这里做第二套清洗。

    missing 判定按**组/库**做（评审 P1-1）：`groups` 里为真的组才参与对账；
    某个完整组这次 0 条、库里仍有 active 条目时，该组守卫（不标 missing、
    不删 WeKnora 文档），由调用方报 `missing_guard/empty_group` 并退 2。
    `groups` 为空时退回源级语义（旧测试/自定义 fetcher）。
    """
    counts = {"created": 0, "updated": 0, "unchanged": 0, "missing": 0, "deleted": 0,
              "rows": 0, "skipped": int(skipped)}
    seen = {record.source_item_id for record in records}
    # 源确实返回了、只是字段不合法被跳过的条目，不能当成“源里已消失”。
    seen |= {item_id for src, item_id in (protected_keys or set()) if src == source}

    for chunk in _chunks(records, _BATCH):
        with db.write_tx() as con:
            for record in chunk:
                outcome = repo.upsert_record(con, record, now)
                counts[outcome] += 1
                counts["rows"] += 1
            repo.resolve_parents(con, source)

    if not full_snapshot:
        return counts
    grouped = bool(groups)
    if not grouped and not (complete and not errors):
        # 增量游标/局部错误都保留旧数据，避免把没返回的条目误标 missing。
        return counts

    desired_by_scope: dict[str, set[str]] = {}
    for record in records:
        desired_by_scope.setdefault(_scope_of_record(record), set()).add(record.source_item_id)
    with db.read_conn() as con:
        active_rows = repo.active_scoped_items(con, source)
    active_by_scope: dict[str, set[str]] = {}
    for row in active_rows:
        active_by_scope.setdefault(_row_scope(source, row), set()).add(row["source_item_id"])

    if grouped:
        scopes = {scope for scope, ok in (groups or {}).items() if ok}
    else:
        # 无组级信息：按库里/本次出现的 scope 逐个判断，等价于旧的整源语义，
        # 但空 scope 也能被单独守卫生效（评审 P1-2）。
        scopes = set(desired_by_scope) | set(active_by_scope)
    guarded = sorted(
        scope for scope in scopes
        if not desired_by_scope.get(scope) and active_by_scope.get(scope)
    )
    guarded_set = set(guarded)
    missing_ids: set[str] = set()
    for row in active_rows:
        scope = _row_scope(source, row)
        if scope in guarded_set:
            continue
        if grouped and scope not in scopes:
            continue
        if row["source_item_id"] in seen:
            continue
        missing_ids.add(row["catalog_id"])
    with db.write_tx() as con:
        counts["missing"] = repo.mark_missing(
            con, source, seen, now, catalog_ids=missing_ids
        )
        # 有组被守卫时，本轮冻结该源的删除推进：连之前 missing 的旧行也留到
        # 下次确认完整再判 deleted，避免“组数据都还没确认就先清历史”。
        if not guarded_set:
            counts["deleted"] = repo.mark_deleted(
                con, now, settings.catalog_retention_days, source=source
            )
    if guarded:
        counts["guarded_groups"] = guarded
        if not grouped:
            counts["missing_blocked"] = 1
    return counts


def _clean(record: CatalogRecord) -> CatalogRecord:
    title = str(record.title or "").strip()
    if not title:
        raise ValueError("missing title")
    record.title = title[:500]
    record.overview = str(record.overview or "")[:8000]
    # 内网/回环地址不能交给模型（0005/0085）。
    from .net import looks_internal

    if record.deep_link and looks_internal(record.deep_link):
        record.deep_link = ""
        record.deep_link_level = "none"
        record.deep_link_note = "公网地址未配置"
    if record.cover_url and looks_internal(record.cover_url):
        record.cover_url = ""
    return record


def _sync_state_write(source: str, *, ok: bool, counts: dict[str, Any], error: str = "",
                      cursor: str = "", full: bool = False) -> None:
    with db.write_tx() as con:
        repo.write_sync_state(
            con, source, now=_now(), ok=ok, cursor=cursor, error=error, counts=counts,
            full=full,
        )


def _doc_title(record: CatalogRecord) -> str:
    display = str(record.title).replace("::", "：")[:200]
    return weknora.doc_title(record.source, record.source_item_id, display)


def _doc_content(record: CatalogRecord) -> str:
    """只由家庭展示字段拼成；不接收 user_id，也不含任何个人数据。"""
    lines = [f"{record.title}（{record.year}）" if record.year else record.title]
    lines.append(f"类别：{record.kind} · 来源：{record.source}")
    aliases = [a for a in (record.original_title, record.sort_title)
               if a and repo.normalize_text(a) != repo.normalize_text(record.title)]
    if aliases:
        lines.append("别名：" + "；".join(aliases))
    people = [f"{c.get('role')}: {c.get('name')}" for c in record.contributors if c.get("name")]
    if people:
        lines.append("作者/主演/旁白/歌手：" + "；".join(people))
    if record.series_name:
        seq = f" 第{record.series_sequence}部" if record.series_sequence else ""
        lines.append(f"丛书/系列：{record.series_name}{seq}")
    if record.genres or record.tags:
        lines.append("类型/标签：" + " / ".join(
            [*record.genres, *record.tags]
        ))
    if record.overview:
        lines.append("简介：" + str(record.overview)[:2000])
    return "\n".join(lines)


async def _kb_docs_full(kb_id: str) -> list[dict[str, str]]:
    """列文档，并用 batch 接口给缺正文的文档补 `content`（best-effort）。

    生产列表接口若不回 `metadata.content`，只靠列表会把每篇都判成“无法核对”，
    导致 apply 永久 verified=false、每次 update（评审 P3-10）。batch 也不回正文时
    保持 None，复查仍会 fail-closed，不会假成功。
    """
    docs = await weknora.kb_documents(settings, kb_id)
    missing = [str(d.get("id")) for d in docs if d.get("content") is None]
    for chunk in _chunks(missing, 200):
        try:
            extra = await weknora.docs_by_ids(settings, chunk)
        except Exception as exc:  # noqa: BLE001 - 补正文失败只影响复查精度
            log.warning("weknora content refill failed: %s", type(exc).__name__)
            break
        by_id = {
            str(d.get("id")): d.get("content")
            for d in extra if d.get("content") is not None
        }
        for doc in docs:
            if doc.get("content") is None and doc.get("id") in by_id:
                doc["content"] = by_id[doc["id"]]
    return docs


async def _read_weknora() -> tuple[dict[str, Any] | None, list[dict[str, str]], dict[str, str]]:
    """只读 WeKnora 现状；返回 (kb, docs, read_error)。"""
    if not (settings.weknora_url and settings.weknora_api_key):
        return None, [], {"weknora": "not_configured"}
    try:
        for kb in await weknora.list_knowledge_bases(settings):
            if kb["name"] == weknora.DECK_KB_NAME:
                kb["embedding_model"] = await weknora.embedding_model_name(
                    settings, str(kb.get("embedding_model_id") or "")
                )
                return kb, await _kb_docs_full(kb["id"]), {}
    except Exception as exc:  # noqa: BLE001
        log.warning("weknora read failed: %s", type(exc).__name__)
        return None, [], {"weknora": type(exc).__name__}
    return None, [], {}


def _dedupe_docs(docs: list[dict[str, str]]) -> tuple[dict[tuple[str, str], dict[str, str]],
                                                       list[dict[str, str]]]:
    """按 (source,id) 归并历史重复文档，返回 canonical 与待删重复。"""
    canonical: dict[tuple[str, str], dict[str, str]] = {}
    deletes: list[dict[str, str]] = []
    for doc in docs:
        title = str(doc.get("title") or "")
        if not title.startswith(DECK_PREFIX):
            continue
        source, item_id, _ = weknora.parse_ref_title(title)
        if not (source and item_id):
            continue
        key = (source, item_id)
        current = canonical.get(key)
        if current is None:
            canonical[key] = doc
            continue
        # 保留标题更接近目标格式的那篇；无法判断时保留 id 最小的。
        if str(doc.get("id")) < str(current.get("id")):
            deletes.append(current)
            canonical[key] = doc
        else:
            deletes.append(doc)
    return canonical, deletes


def _in_delete_scope(
    source: str,
    key: tuple[str, str],
    existing: dict[tuple[str, str], dict[str, Any]],
    delete_scopes: dict[str, set[str] | None],
) -> bool:
    """该文档是否属于本次确认完整的组/源，可以被删除。

    `delete_scopes[source] is None` = 整源完整（旧路径）；set = 只删这些
    scope 的文档。DB 里查不到 kind/library 的旧文档一律保留，宁可留陈旧
    文档也不误删（评审 P1-1）。
    """
    if source not in delete_scopes:
        return False
    scopes = delete_scopes[source]
    if scopes is None:
        return True
    current = existing.get(key)
    if current is None:
        return False
    return _row_scope(source, current) in scopes


def _index_plan(
    records: list[CatalogRecord],
    existing: dict[tuple[str, str], dict[str, Any]],
    canonical: dict[tuple[str, str], dict[str, str]],
    delete_scopes: dict[str, set[str] | None],
    protected_keys: set[tuple[str, str]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """索引计划。`delete_scopes` 只含拿到完整快照的组/源。

    增量源仍会 create/update，但绝不会因为「这次没返回」而 delete。
    `protected_keys` 是被 SQLite 校验跳过的键：既不建新文档，也不能删旧文档。
    `existing` 必须是数据库里的真实状态（indexed_hash/index_status），
    否则解析失败的文档永远不会被重推，dry-run 与 apply 也会对不上。
    """
    protected = protected_keys or set()
    creates, updates, deletes = [], [], []
    desired_keys = set()
    for record in records:
        key = (record.source, record.source_item_id)
        desired_keys.add(key)
        current = existing.get(key)
        title = _doc_title(record)
        content = _doc_content(record)
        doc = canonical.get(key)
        if doc is None:
            creates.append({"record": record, "title": title, "content": content})
            continue
        if doc.get("title") != title or doc.get("content") != content:
            updates.append({"record": record, "title": title,
                            "content": content, "doc_id": doc["id"]})
            continue
        needs_repair = (
            current is None
            or current.get("indexed_hash") != repo.metadata_hash(record)
            or current.get("index_status") == "failed"
            or current.get("status") != "active"
        )
        if needs_repair:
            # 正文一致但 DB 索引状态落后 / 上次解析失败：补一次 update，
            # 让 WeKnora 重新解析。apply 必须用 DB 真实状态，不能伪造
            # indexed_hash=metadata_hash（评审 P2-1）。
            updates.append({"record": record, "title": title,
                            "content": content, "doc_id": doc["id"]})
    for key, doc in canonical.items():
        if not _in_delete_scope(key[0], key, existing, delete_scopes):
            continue
        if key in desired_keys or key in protected:
            continue
        deletes.append(doc)
    return {"creates": creates, "updates": updates, "deletes": deletes}


def _parse_status(value: str) -> str:
    text = str(value or "").lower()
    if text in {"completed", "complete", "success", "succeeded", "parsed", "ready"}:
        return "completed"
    if text in {"failed", "error", "parse_failed"}:
        return "failed"
    if text in {"pending", "processing", "queued", "running"}:
        return "pending"
    return "pending"


async def _apply_index(
    records: list[CatalogRecord],
    *,
    delete_scopes: dict[str, set[str] | None],
    now: str,
    protected_keys: set[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    protected = protected_keys or set()
    read_error: dict[str, str] = {}
    kb, docs, read_error = await _read_weknora()
    if kb is None and not read_error:
        # 首次 apply：建库由这里唯一负责（不自动删/重建已有库）。
        try:
            kb = await weknora.ensure_deck_kb(settings)
            docs = []
        except Exception as exc:  # noqa: BLE001
            log.warning("weknora ensure_deck_kb failed: %s", type(exc).__name__)
            return {"ok": False, "applied": False, "creates": 0, "updates": 0,
                    "deletes": 0, "pending": len(records),
                    "read_error": {"weknora": type(exc).__name__}, "verified": False}
    if kb is None:
        return {"ok": False, "applied": False, "creates": 0, "updates": 0, "deletes": 0,
                "pending": len(records), "read_error": read_error, "verified": False}

    if not kb.get("embedding_model_id"):
        return {"ok": False, "applied": False, "creates": 0, "updates": 0, "deletes": 0,
                "pending": len(records), "error": "embedding_model_missing", "verified": False}

    embedding_model = str(kb.get("embedding_model") or "")
    if embedding_model:
        log.info("weknora embedding model in use: %s", embedding_model)

    def _source_of(doc: dict[str, str]) -> str:
        return weknora.parse_ref_title(str(doc.get("title") or ""))[0]

    canonical, dup_deletes = _dedupe_docs(docs)
    # apply 的计划必须读 SQLite 写入之后的真实状态：前面刚 upsert 过的
    # 条目 indexed_hash 可能已被清空，解析失败的 index_status='failed' 也要
    # 触发重推。用 metadata_hash 伪造 indexed_hash 会让失败永远不重试，
    # 而且 dry-run 与 apply 的 updates 计数对不上（评审 P2-1）。
    existing_snapshot, _states, _personal = _read_snapshot()

    def _deletable(doc: dict[str, str]) -> bool:
        source, item_id, _ = weknora.parse_ref_title(str(doc.get("title") or ""))
        if not (source and item_id):
            return False
        return _in_delete_scope(source, (source, item_id), existing_snapshot, delete_scopes)

    # 增量/未确认完整的组不参与删除/陈旧判定，但新增与变更仍然要写。
    dup_deletes = [d for d in dup_deletes if _deletable(d)]
    plan = _index_plan(
        records, existing_snapshot, canonical, delete_scopes, protected_keys=protected
    )
    deletes = dup_deletes + plan["deletes"]
    failures: list[str] = []
    sem = asyncio.Semaphore(5)

    async def _run(op: str, fn, *args) -> bool:
        async with sem:
            try:
                await fn(*args)
                return True
            except Exception as exc:  # noqa: BLE001
                log.warning("weknora %s failed: %s", op, type(exc).__name__)
                failures.append(f"{op}:{type(exc).__name__}")
                return False

    tasks = [
        _run("create", weknora.create_manual_doc, settings, kb["id"], d["title"], d["content"])
        for d in plan["creates"]
    ]
    tasks += [
        _run("update", weknora.update_manual_doc, settings, d["doc_id"], d["title"], d["content"])
        for d in plan["updates"]
    ]
    tasks += [
        _run("delete", weknora.delete_doc, settings, d["id"])
        for d in deletes[: max(0, len(deletes))]
    ]
    await asyncio.gather(*tasks) if tasks else None
    # 复查：重新拉全量，核对 stale / 重复 / 解析状态。
    try:
        after_docs = await _kb_docs_full(kb["id"])
    except Exception as exc:  # noqa: BLE001
        log.warning("weknora verify read failed: %s", type(exc).__name__)
        return {
            "ok": False, "applied": True, "creates": len(plan["creates"]),
            "updates": len(plan["updates"]), "deletes": len(deletes),
            "failures": failures, "verified": False, "embedding_model": embedding_model,
            "read_error": {"weknora": type(exc).__name__},
        }
    desired = {
        (r.source, r.source_item_id): (_doc_title(r), _doc_content(r)) for r in records
    }
    # 解析是异步的：按配置超时轮询，pending 不宣称“可语义搜索”。
    desired_keys = set(desired)
    deadline = time.monotonic() + max(0, settings.catalog_index_parse_timeout)
    while settings.catalog_index_parse_timeout > 0 and time.monotonic() < deadline:
        current_map, _ = _dedupe_docs(after_docs)
        waiting = [
            doc for key, doc in current_map.items()
            if key in desired_keys and _parse_status(str(doc.get("parse_status") or "")) != "completed"
        ]
        if not waiting:
            break
        await asyncio.sleep(min(2.0, max(0.1, deadline - time.monotonic())))
        try:
            after_docs = await _kb_docs_full(kb["id"])
        except Exception as exc:  # noqa: BLE001
            log.warning("weknora parse poll failed: %s", type(exc).__name__)
            break
    after_canonical, after_dups = _dedupe_docs(after_docs)
    after_dups = [d for d in after_dups if _deletable(d)]
    # 逐条比较标题与正文：上游 PUT 返回 200 但没生效时必须报 verified=False，
    # 不能只看标题（评审 P2-3）。正文缺失也按“无法核对”计 stale。
    stale_left = 0
    for key, (want_title, want_content) in desired.items():
        doc = after_canonical.get(key)
        if doc is None:
            stale_left += 1
            continue
        if doc.get("title") != want_title or doc.get("content") != want_content:
            stale_left += 1
    for key, doc in after_canonical.items():
        if key in desired or key in protected:
            continue
        if not _in_delete_scope(key[0], key, existing_snapshot, delete_scopes):
            continue
        stale_left += 1
    titles = [
        str(d.get("title")) for d in after_docs
        if _deletable(d)
    ]
    duplicate_count = len(titles) - len(set(titles))
    verified = not failures and stale_left == 0 and not after_dups and duplicate_count == 0

    pending = 0
    with db.write_tx() as con:
        for record in records:
            key = (record.source, record.source_item_id)
            doc = after_canonical.get(key)
            if doc is None:
                status = "pending"
            else:
                want_title, want_content = desired[key]
                matches = (
                    doc.get("title") == want_title
                    and doc.get("content") == want_content
                )
                status = _parse_status(str(doc.get("parse_status") or "")) if matches else "pending"
            if status == "completed":
                con.execute(
                    "UPDATE catalog_items SET indexed_hash=?, index_status='completed', "
                    "indexed_at=?, updated_at=? WHERE source=? AND source_item_id=?",
                    (repo.metadata_hash(record), now, now, record.source, record.source_item_id),
                )
            elif status == "failed":
                con.execute(
                    "UPDATE catalog_items SET indexed_hash='', index_status='failed', "
                    "indexed_at=?, updated_at=? WHERE source=? AND source_item_id=?",
                    (now, now, record.source, record.source_item_id),
                )
                pending += 1
            else:
                con.execute(
                    "UPDATE catalog_items SET index_status='pending', updated_at=? "
                    "WHERE source=? AND source_item_id=?",
                    (now, record.source, record.source_item_id),
                )
                pending += 1
    if failures:
        verified = False
    return {
        "ok": bool(verified) and pending == 0,
        "applied": True,
        "creates": len(plan["creates"]),
        "updates": len(plan["updates"]),
        "deletes": len(deletes),
        "failed_ops": len(failures),
        "failures": failures[:5],
        "stale_left": stale_left,
        "pending": pending,
        "docs_now": len(after_docs),
        "embedding_model": embedding_model,
        "verified": verified,
        "index_ready": pending == 0 and bool(verified),
    }


def _invoke_fetcher(fn: Any, *, full: bool, cursor: str) -> Any:
    """调用测试/自定义 fetcher；只给它声明了的参数，避免 TypeError 掩盖真错。"""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        params = {}
    accepts_cursor = "cursor" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    if accepts_cursor:
        return fn(full=full, cursor=cursor or None)
    return fn(full=full)


async def run(
    *,
    apply: bool = False,
    source: str = "all",
    full: bool = False,
    fetchers: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行一次同步。返回可直接 JSON 化的报告；CLI 据 `exit_code` 决定退出码。"""
    selected = list(SOURCES) if source in ("all", "", None) else [source]
    if any(s not in SOURCES for s in selected):
        raise SyncError(f"未知来源：{source}")
    if apply:
        owner = _owner()
        if not _acquire_lock(owner):
            raise SyncError("已有同步在跑（catalog_sync_lock 未释放）")
    else:
        owner = ""

    now = _now()
    schema_version = _schema_version()
    reports: dict[str, dict[str, Any]] = {}
    records: dict[str, list[CatalogRecord]] = {}
    protected: dict[str, set[tuple[str, str]]] = {}
    source_errors: list[dict[str, str]] = []
    try:
        # 现状要在采集前读：Calibre 的增量游标来自上一次成功状态。
        existing, states, _personal = _read_snapshot()

        async def _fetch(src: str) -> tuple[str, CatalogFetch, bool]:
            state = states.get(src) or {}
            cursor = str(state.get("cursor") or "")
            use_full = bool(full)
            if src == "calibre" and not use_full and cursor:
                # 删除只能靠全量对账发现；默认每 N 小时自动全量一次。
                use_full = _full_due(
                    str(state.get("last_full_at") or ""),
                    settings.catalog_calibre_full_hours,
                )
            fn = (fetchers or {}).get(src)
            if fn is None:
                adapter = _ADAPTERS[src](settings)
                return src, await adapter.fetch_catalog(full=use_full, cursor=cursor or None), use_full
            got = _invoke_fetcher(fn, full=use_full, cursor=cursor)
            if asyncio.iscoroutine(got):
                got = await got
            return src, got, use_full

        got = await asyncio.gather(*(_fetch(src) for src in selected), return_exceptions=True)
        for idx, result in enumerate(got):
            src = selected[idx]
            if isinstance(result, Exception):
                source_errors.append({"source": src, "phase": "collect",
                                      "reason": type(result).__name__})
                continue
            _, fetch, full_used = result
            raw_items = list(fetch.items or [])
            invalid_keys = set(getattr(fetch, "invalid_keys", set()) or set())
            valid, skipped, protected_keys = _prepare_records(
                src, raw_items, invalid_keys,
            )
            records[src] = valid
            protected[src] = protected_keys
            reports[src] = {
                "source": src,
                "complete": bool(fetch.complete),
                "snapshot": bool(fetch.full_snapshot),
                "groups": dict(fetch.groups or {}),
                "full_used": bool(full_used),
                "full_snapshot": bool(
                    fetch.complete and fetch.full_snapshot and not (fetch.errors or [])
                ),
                "items": len(raw_items),
                "valid": len(valid),
                "skipped": skipped,
                "invalid": len(invalid_keys),
                "warnings": list(getattr(fetch, "warnings", []) or []),
                "errors": list(fetch.errors or []),
                "next_cursor": str(fetch.next_cursor or ""),
            }
            for err in fetch.errors or []:
                source_errors.append({"source": src, "phase": str(err.get("phase") or "collect"),
                                      "reason": str(err.get("reason") or "error")})

        def _grouped_sources() -> set[str]:
            return {src for src in selected if (reports.get(src) or {}).get("groups")}

        def _complete_group_scopes() -> dict[str, set[str]]:
            out: dict[str, set[str]] = {}
            for src in selected:
                report = reports.get(src) or {}
                groups = report.get("groups") or {}
                if groups and report.get("snapshot"):
                    out[src] = {scope for scope, ok in groups.items() if ok}
            return out

        def _snapshot_sources() -> set[str]:
            out: set[str] = set()
            for src in selected:
                report = reports.get(src) or {}
                if report.get("groups"):
                    # 组级源：适配器确认全量即可；不完整的组由 scope 过滤，
                    # 不能因为一个组坏了就放弃其他组的对账（评审 P1-1）。
                    if report.get("snapshot"):
                        out.add(src)
                elif report.get("complete") and report.get("full_snapshot"):
                    out.add(src)
            return out

        def _planned_guards() -> dict[str, set[str]]:
            """dry-run/apply 共用的空组/空 scope 守卫。

            - 组级源：只检查本次完整（`groups[scope]=True`）且 0 条的组；
            - 无组级信息的旧/自定义源：与 `_write_source` 一样，按
              `desired | active` 的 scope 逐个判断。
            被守卫的 scope 不标 missing；被守卫的源整源冻结 deleted，
            dry-run 与 apply 必须用同一份结果（评审 P2-1/P3-1）。
            """
            desired_by_scope: dict[tuple[str, str], set[str]] = {}
            for src, items in records.items():
                for rec in items:
                    desired_by_scope.setdefault(
                        (src, _scope_of_record(rec)), set()
                    ).add(rec.source_item_id)
            active_by_scope: dict[tuple[str, str], set[str]] = {}
            for (src, _item_id), current in existing.items():
                if current.get("status") != "active":
                    continue
                active_by_scope.setdefault(
                    (src, _row_scope(src, current)), set()
                ).add(_item_id)
            guarded: dict[str, set[str]] = {}
            for src in selected:
                report = reports.get(src) or {}
                if report.get("groups"):
                    if not report.get("snapshot"):
                        continue
                    scopes = {
                        scope for scope, ok in (report.get("groups") or {}).items()
                        if ok
                    }
                else:
                    if not (report.get("complete") and report.get("full_snapshot")):
                        continue
                    scopes = {
                        scope for (s, scope) in desired_by_scope if s == src
                    } | {
                        scope for (s, scope) in active_by_scope if s == src
                    }
                for scope in scopes:
                    if (
                        not desired_by_scope.get((src, scope))
                        and active_by_scope.get((src, scope))
                    ):
                        guarded.setdefault(src, set()).add(scope)
            return guarded

        all_protected = set().union(*protected.values()) if protected else set()
        # 采集“成功”但一条有效记录都没有、而库里仍有 active 条目：本轮不允许
        # 标 missing，并把该源降级/计入 source_errors（评审 P1-2）。
        empty_guarded = _empty_snapshot_sources(
            records, existing, _snapshot_sources(), _grouped_sources()
        )
        for src in sorted(empty_guarded):
            report = reports.get(src)
            if report is not None:
                report["complete"] = False
                report["full_snapshot"] = False
            source_errors.append(
                {"source": src, "phase": "missing_guard", "reason": "empty_snapshot"}
            )
        planned_guards = _planned_guards()
        catalog_plan = _dry_plan(
            records,
            existing,
            snapshot_sources=_snapshot_sources(),
            group_scopes=_complete_group_scopes(),
            guarded_scopes=planned_guards,
            protected_keys=all_protected,
            now=now,
            retention_days=settings.catalog_retention_days,
        )
        catalog_plan["skipped"] = sum(
            int((report or {}).get("skipped") or 0) for report in reports.values()
        )

        write_failed: set[str] = set()
        if apply:
            counts = {"created": 0, "updated": 0, "unchanged": 0, "missing": 0,
                      "deleted": 0, "rows": 0, "skipped": 0}
            for src in selected:
                report = reports.get(src)
                if report is None:
                    continue
                fetch_ok = bool(report.get("complete"))
                grouped = bool(report.get("groups"))
                try:
                    got_counts = _write_source(
                        src,
                        records.get(src, []),
                        complete=fetch_ok,
                        full_snapshot=(
                            bool(report.get("snapshot")) if grouped
                            else bool(report.get("full_snapshot"))
                        ),
                        errors=list(report.get("errors") or []),
                        skipped=int(report.get("skipped") or 0),
                        now=now,
                        protected_keys=protected.get(src) or set(),
                        groups=report.get("groups") or None,
                    )
                except Exception as exc:  # noqa: BLE001 - 单源数据库错误不中断其他源
                    log.warning("catalog write failed for %s: %s", src, type(exc).__name__)
                    source_errors.append({"source": src, "phase": "write",
                                          "reason": type(exc).__name__})
                    report["complete"] = False
                    report["full_snapshot"] = False
                    write_failed.add(src)
                    continue
                for key in counts:
                    counts[key] += got_counts.get(key, 0)
                guarded = list(got_counts.get("guarded_groups") or [])
                report["guarded_groups"] = guarded
                if guarded:
                    reason = "empty_group" if grouped else "empty_snapshot"
                    source_errors.append({
                        "source": src, "phase": "missing_guard", "reason": reason,
                        "groups": guarded,
                    })
                    report["complete"] = False
                    report["full_snapshot"] = False
                state_ok = fetch_ok and not guarded
                try:
                    _sync_state_write(
                        src,
                        ok=state_ok,
                        counts=got_counts,
                        error="" if state_ok else (
                            "empty_group" if guarded else "source_incomplete"
                        ),
                        cursor=str(report.get("next_cursor") or ""),
                        full=bool(report.get("full_used")),
                    )
                except Exception as exc:  # noqa: BLE001 - 状态写失败不推翻已写入的 Catalog
                    log.warning("catalog state write failed for %s: %s", src, type(exc).__name__)
                    source_errors.append({"source": src, "phase": "state",
                                          "reason": type(exc).__name__})
            catalog_plan = {
                "created": counts["created"], "updated": counts["updated"],
                "unchanged": counts["unchanged"], "missing": counts["missing"],
                "deleted": counts["deleted"], "skipped": counts["skipped"],
            }
        else:
            counts = catalog_plan

        def _delete_scopes() -> dict[str, set[str] | None]:
            """本次允许从 WeKnora 删除/判陈旧的 源→组 scope。

            `None` = 整源完整（无组级信息的旧路径）；set = 只处理这些组。
            被空组守卫的 scope 必须排除，否则库里保留的旧条目仍在，文档却先被删了。
            守卫用 apply 前算好的同一份 `planned_guards`（apply 会把 report.complete
            改成 false，事后重算会丢掉非组级源的守卫）；apply 实际发现的守卫
            （`report.guarded_groups`）合并进来，保证与 `_write_source` 一致。
            """
            guards = {src: set(scopes) for src, scopes in planned_guards.items()}
            for src in selected:
                report = reports.get(src) or {}
                for scope in report.get("guarded_groups") or []:
                    guards.setdefault(src, set()).add(scope)
            out: dict[str, set[str] | None] = {}
            for src in selected:
                report = reports.get(src) or {}
                if not report or src in write_failed:
                    continue
                groups = report.get("groups") or {}
                if groups:
                    if not report.get("snapshot"):
                        continue
                    out[src] = {
                        scope for scope, ok in groups.items()
                        if ok and scope not in guards.get(src, set())
                    }
                else:
                    if guards.get(src):
                        # 无组级信息且有守卫：整源冻结文档删除，与 apply 的
                        # `_write_source` 冻结一致，宁可留陈旧文档也不误删。
                        out[src] = set()
                    elif report.get("complete") and report.get("full_snapshot"):
                        out[src] = None
            return out

        indexable = [
            r for src in selected
            if src not in write_failed and (reports.get(src) is not None)
            for r in records.get(src, [])
        ]
        index: dict[str, Any]
        if apply:
            index = await _apply_index(
                indexable,
                delete_scopes=_delete_scopes(),
                now=now,
                protected_keys=all_protected,
            )
        else:
            kb, docs, read_error = await _read_weknora()
            canonical, dup_deletes = _dedupe_docs(docs)
            delete_scopes = _delete_scopes()
            dup_deletes = [
                d for d in dup_deletes
                if _in_delete_scope(
                    weknora.parse_ref_title(str(d.get("title") or ""))[0],
                    (
                        weknora.parse_ref_title(str(d.get("title") or ""))[0],
                        weknora.parse_ref_title(str(d.get("title") or ""))[1],
                    ),
                    existing,
                    delete_scopes,
                )
            ]
            plan = _index_plan(
                indexable, existing, canonical, delete_scopes,
                protected_keys=all_protected,
            )
            index = {
                "ok": not read_error,
                "applied": False,
                "creates": len(plan["creates"]),
                "updates": len(plan["updates"]),
                "deletes": len(plan["deletes"]) + len(dup_deletes),
                "current_docs": len(docs),
                "embedding_model": str((kb or {}).get("embedding_model") or ""),
                "read_error": read_error,
                "pending": len(plan["creates"]) + len(plan["updates"]),
            }
            # dry-run 与 apply 用同一份组级守卫：预览必须暴露被冻结的组并退 2，
            # 不能出现“dry-run 绿、apply 红”的两套口径（评审 P2-1）。
            for src, scopes in _planned_guards().items():
                report = reports.get(src)
                if report is not None:
                    report["guarded_groups"] = sorted(scopes)
                    report["complete"] = False
                    report["full_snapshot"] = False
                source_errors.append({
                    "source": src,
                    "phase": "missing_guard",
                    "reason": "empty_group" if (report or {}).get("groups")
                    else "empty_snapshot",
                    "groups": sorted(scopes),
                })

        if apply:
            pending = int(index.get("pending") or 0)
            bad_index = (
                not index.get("verified")
                or pending > 0
                or bool(index.get("failed_ops"))
                or bool(index.get("read_error"))
            )
        else:
            # dry-run 只把读失败当红；计划里的下线是预览信息，不是失败。
            bad_index = bool(index.get("read_error"))
        incomplete = [src for src in selected if not (reports.get(src) or {}).get("complete")]
        if not reports:
            exit_code = 1
        elif incomplete or source_errors or write_failed or bad_index:
            exit_code = 2
        else:
            exit_code = 0
        # apply 会先迁移 schema；报告要反映迁移后的版本，不能报读到的旧 v2。
        reported_schema_version = _schema_version() if apply else schema_version
        note = "dry-run: 未写 SQLite/WeKnora" if not apply else ""
        if (
            not apply
            and reported_schema_version is not None
            and reported_schema_version < db.SCHEMA_VERSION
        ):
            note += (
                f"；当前库 schema v{reported_schema_version} 未迁移到 v{db.SCHEMA_VERSION}，"
                "dry-run 现状按空处理（会显示全部 created）；先运行 --apply 或 "
                "db_cli migrate"
            )
        return {
            "ok": exit_code == 0,
            "applied": bool(apply),
            "sources": [reports.get(src) for src in selected if reports.get(src)],
            "catalog": catalog_plan,
            "index": index,
            "source_errors": source_errors,
            "exit_code": exit_code,
            "schema_version": reported_schema_version,
            "note": note,
        }
    finally:
        if apply and owner:
            _release_lock()
