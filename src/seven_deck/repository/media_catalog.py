"""家庭媒体目录 / 个人层的 SQL 层（decisions/0098）。

这一层只做「统一记录 ↔ SQLite」的转换与参数化查询，不碰网络、不做业务话术。
家庭层与个人层物理分开：`catalog_items` 全家共享，`catalog_user_*` 全部带
`user_id`；本模块没有、也不允许出现「不带 user_id 的个人查询」。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from datetime import datetime, timedelta
from typing import Any

from ..models import CatalogRecord

SOURCES = ("emby", "abs", "calibre")
KINDS = (
    "movie",
    "series",
    "episode",
    "book",
    "audiobook",
    "course",
    "podcast",
    "podcast_episode",
    "music_album",
    "music_track",
)
ROLES = (
    "actor",
    "director",
    "author",
    "narrator",
    "artist",
    "composer",
    "writer",
    "producer",
)
SHELF_STATUSES = ("wishlist", "in_progress", "finished")
SHELF_ALL = ("wishlist", "in_progress", "finished", "none")

_ITEM_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,200}$")


def normalize_text(value: Any) -> str:
    """NFKC + casefold + 折叠空白。标题/人名/标签共用一个口径。"""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.casefold()
    return " ".join(text.split())


def valid_item_id(value: str) -> bool:
    return bool(_ITEM_ID_RE.match(str(value or "")))


def make_catalog_id(source: str, kind: str, source_item_id: str) -> str:
    if source not in SOURCES:
        raise ValueError(f"未知来源：{source}")
    if kind not in KINDS:
        raise ValueError(f"未知类型：{kind}")
    if not valid_item_id(source_item_id):
        raise ValueError("source_item_id 只允许字母、数字、点、下划线与连字符")
    return f"{source}:{kind}:{source_item_id}"


def _stable_json(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )


def metadata_hash(record: CatalogRecord) -> str:
    """业务字段的稳定哈希；排除 status/indexed_* 等运行态字段。"""
    payload = {
        "source": record.source,
        "source_item_id": record.source_item_id,
        "kind": record.kind,
        "title": record.title,
        "original_title": record.original_title,
        "sort_title": record.sort_title,
        "subtitle": record.subtitle,
        "year": record.year,
        "release_date": record.release_date,
        "overview": record.overview,
        "series": [record.series_name, record.series_sequence],
        "contributors": sorted(
            (
                [str(c.get("role") or ""), str(c.get("name") or ""),
                 str(c.get("source_person_id") or "")]
                for c in record.contributors
            ),
            key=lambda x: (x[0], x[1], x[2]),
        ),
        "genres": sorted({str(g) for g in record.genres}),
        "tags": sorted({str(t) for t in record.tags}),
        "rating": record.rating,
        "runtime_sec": record.runtime_sec,
        "language": record.language,
        "region": record.region,
        "publisher": record.publisher,
        "identifiers": record.identifiers,
        "cover_url": record.cover_url,
        "deep_link": record.deep_link,
        "deep_link_level": record.deep_link_level,
        "parent_source_item_id": record.parent_source_item_id,
        "library_ids": sorted({str(x) for x in record.library_ids}),
    }
    return hashlib.sha256(_stable_json(payload).encode("utf-8")).hexdigest()


def _fts_text(record: CatalogRecord) -> tuple[str, str, str, str]:
    aliases = sorted(
        {
            str(a).strip()
            for a in (record.original_title, record.sort_title)
            if str(a).strip() and normalize_text(a) != normalize_text(record.title)
        }
    )
    contrib = sorted({f"{c.get('name')}" for c in record.contributors if c.get("name")})
    tags = sorted({*record.genres, *record.tags})
    return " ".join(aliases), " ".join(contrib), " ".join(tags), record.series_name


def _replace_children(con: sqlite3.Connection, catalog_id: str, record: CatalogRecord) -> None:
    con.execute("DELETE FROM catalog_contributors WHERE catalog_id=?", (catalog_id,))
    for c in record.contributors:
        role = str(c.get("role") or "")
        name = str(c.get("name") or "").strip()
        if role not in ROLES or not name:
            continue
        con.execute(
            "INSERT OR IGNORE INTO catalog_contributors"
            "(catalog_id, role, name, name_norm, source_person_id) VALUES(?,?,?,?,?)",
            (catalog_id, role, name, normalize_text(name), str(c.get("source_person_id") or "")),
        )
    con.execute("DELETE FROM catalog_tags WHERE catalog_id=?", (catalog_id,))
    for tag_kind, values in (("genre", record.genres), ("tag", record.tags)):
        for value in sorted({str(v).strip() for v in values if str(v).strip()}):
            con.execute(
                "INSERT OR IGNORE INTO catalog_tags(catalog_id, tag_kind, value, value_norm) "
                "VALUES(?,?,?,?)",
                (catalog_id, tag_kind, value, normalize_text(value)),
            )
    con.execute("DELETE FROM catalog_aliases WHERE catalog_id=?", (catalog_id,))
    aliases = {
        str(a).strip()
        for a in (record.original_title, record.sort_title)
        if str(a).strip() and normalize_text(a) != normalize_text(record.title)
    }
    for alias in sorted(aliases):
        con.execute(
            "INSERT OR IGNORE INTO catalog_aliases(catalog_id, alias, alias_norm) VALUES(?,?,?)",
            (catalog_id, alias, normalize_text(alias)),
        )
    con.execute("DELETE FROM catalog_fts WHERE catalog_id=?", (catalog_id,))
    aliases_text, contrib_text, tags_text, series_text = _fts_text(record)
    con.execute(
        "INSERT INTO catalog_fts(catalog_id, title, aliases, contributors, tags, series, overview) "
        "VALUES(?,?,?,?,?,?,?)",
        (
            catalog_id,
            record.title,
            aliases_text,
            contrib_text,
            tags_text,
            series_text,
            record.overview,
        ),
    )


_COLUMNS = (
    "catalog_id", "source", "source_item_id", "source_server_id", "kind",
    "title", "title_norm", "original_title", "sort_title", "subtitle", "year",
    "release_date", "overview", "series_name", "series_sequence", "rating_json",
    "runtime_sec", "language", "region", "publisher", "identifiers_json",
    "cover_url", "deep_link", "deep_link_level", "deep_link_note",
    "parent_source_item_id", "parent_catalog_id", "library_ids_json", "status",
    "source_rev", "metadata_hash", "indexed_hash", "index_status", "indexed_at",
    "synced_at", "missing_at", "created_at", "updated_at",
)


def upsert_record(con: sqlite3.Connection, record: CatalogRecord, now: str) -> str:
    """按 (source, source_item_id) 幂等写入。返回 created/updated/unchanged。"""
    catalog_id = make_catalog_id(record.source, record.kind, record.source_item_id)
    digest = metadata_hash(record)
    existing = con.execute(
        "SELECT catalog_id, metadata_hash, indexed_hash, status FROM catalog_items "
        "WHERE source=? AND source_item_id=?",
        (record.source, record.source_item_id),
    ).fetchone()
    values = (
        catalog_id,
        record.source,
        record.source_item_id,
        "",
        record.kind,
        record.title,
        normalize_text(record.title),
        record.original_title,
        record.sort_title,
        record.subtitle,
        record.year,
        record.release_date or None,
        record.overview,
        record.series_name,
        record.series_sequence,
        _stable_json(record.rating or {}),
        record.runtime_sec,
        record.language,
        record.region,
        record.publisher,
        _stable_json(record.identifiers or {}),
        record.cover_url,
        record.deep_link,
        record.deep_link_level,
        record.deep_link_note,
        record.parent_source_item_id,
        "",
        _stable_json(list(record.library_ids)),
        "active",
        record.source_rev,
        digest,
    )
    if existing is None:
        con.execute(
            f"INSERT INTO catalog_items({','.join(_COLUMNS[:31])},indexed_hash,index_status,"
            "indexed_at,synced_at,missing_at,created_at,updated_at) "
            "VALUES(" + ",".join("?" * 38) + ")",
            (*values, "", "", "", now, "", now, now),
        )
        _replace_children(con, catalog_id, record)
        return "created"

    old_id = str(existing["catalog_id"])
    was_active = str(existing["status"]) == "active"
    if old_id != catalog_id:
        # 子表有 ON UPDATE CASCADE；FTS 是虚表、没有外键，必须自己搬。
        con.execute("DELETE FROM catalog_fts WHERE catalog_id=?", (old_id,))
    if str(existing["metadata_hash"]) == digest:
        restore = (not was_active) or old_id != catalog_id
        if restore:
            # 条目从 missing/deleted 回到源清单：只清 missing_at 不够，
            # 必须恢复 active 并把 mark_missing 删掉的 FTS/子表重建回来，
            # 否则它会永远搜不到、也无法再被清理（评审 P1-1）。
            con.execute(
                "UPDATE catalog_items SET catalog_id=?, kind=?, source_rev=?, synced_at=?, "
                "status='active', missing_at='', indexed_hash='', index_status='', "
                "updated_at=? WHERE source=? AND source_item_id=?",
                (catalog_id, record.kind, record.source_rev, now, now,
                 record.source, record.source_item_id),
            )
            _replace_children(con, catalog_id, record)
            return "updated"
        con.execute(
            "UPDATE catalog_items SET catalog_id=?, kind=?, source_rev=?, synced_at=?, "
            "missing_at='' WHERE source=? AND source_item_id=?",
            (catalog_id, record.kind, record.source_rev, now, record.source, record.source_item_id),
        )
        return "unchanged"

    # kind 变化会改 catalog_id；必须显式写回 id，依赖 ON UPDATE CASCADE 让
    # 子表/个人书架/备注一起跟随，再重建 FTS（评审 P1-3）。
    sets = ",".join(f"{c}=?" for c in _COLUMNS[4:31])
    con.execute(
        f"UPDATE catalog_items SET catalog_id=?, {sets}, status='active', missing_at='', "
        "index_status='', indexed_hash='', updated_at=?, synced_at=? "
        "WHERE source=? AND source_item_id=?",
        (
            catalog_id,
            *values[4:31],
            now,
            now,
            record.source,
            record.source_item_id,
        ),
    )
    _replace_children(con, catalog_id, record)
    return "updated"


def resolve_parents(con: sqlite3.Connection, source: str) -> int:
    """把 parent_source_item_id 回填成 parent_catalog_id（同源内）。

    父条目可能不在本次快照（Emby 电影的 ParentId 常是库/文件夹），也可能在
    后续批次才写入。子查询找不到父时必须落空串（列是 NOT NULL），不能让
    `IntegrityError` 把整个源的回滚掉（评审 P1-1）。后批次写完会再调用一次，
    届时父条目已在库里，会补上真实 `parent_catalog_id`。
    """
    cur = con.execute(
        "UPDATE catalog_items AS child SET parent_catalog_id = COALESCE(("
        "  SELECT parent.catalog_id FROM catalog_items AS parent "
        "  WHERE parent.source=child.source AND parent.source_item_id=child.parent_source_item_id"
        "), '') WHERE child.source=? AND child.parent_source_item_id<>''",
        (source,),
    )
    return int(cur.rowcount or 0)


def active_scoped_items(con: sqlite3.Connection, source: str) -> list[dict[str, Any]]:
    """该源当前 active 条目 + 组级归属（kind/library_ids），供按组 missing 判定。

    组级完整性是评审 P1-1 的修复点：media_sync 不能再用“整源”粒度决定
    哪些历史条目可以标 missing。`library_ids` 从 JSON 解出；坏 JSON 当空。
    """
    rows = con.execute(
        "SELECT catalog_id, source_item_id, kind, library_ids_json FROM catalog_items "
        "WHERE source=? AND status='active'",
        (source,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            libs = json.loads(row["library_ids_json"] or "[]")
        except (json.JSONDecodeError, TypeError):
            libs = []
        if not isinstance(libs, list):
            libs = []
        out.append(
            {
                "catalog_id": str(row["catalog_id"]),
                "source_item_id": str(row["source_item_id"]),
                "kind": str(row["kind"]),
                "library_ids": [str(x) for x in libs if x],
            }
        )
    return out


def mark_missing(
    con: sqlite3.Connection,
    source: str,
    seen: set[str],
    now: str,
    *,
    catalog_ids: set[str] | None = None,
) -> int:
    """只在该源/该组确认完整时调用；不删行，保留个人书架外键。

    `catalog_ids` 非空时只处理这些 id（组级判定）；None = 整源（旧路径）。
    """
    rows = con.execute(
        "SELECT catalog_id, source_item_id FROM catalog_items "
        "WHERE source=? AND status='active'",
        (source,),
    ).fetchall()
    missing = 0
    for row in rows:
        cid = str(row["catalog_id"])
        if catalog_ids is not None and cid not in catalog_ids:
            continue
        if str(row["source_item_id"]) in seen:
            continue
        con.execute(
            "UPDATE catalog_items SET status='missing', missing_at=?, updated_at=?, "
            "indexed_hash='', index_status='' WHERE catalog_id=? AND status='active'",
            (now, now, cid),
        )
        con.execute("DELETE FROM catalog_fts WHERE catalog_id=?", (cid,))
        missing += 1
    return missing


def mark_deleted(
    con: sqlite3.Connection, now: str, retention_days: int, source: str | None = None
) -> int:
    try:
        cutoff = (datetime.fromisoformat(now) - timedelta(days=max(0, int(retention_days)))).isoformat()
    except ValueError:
        cutoff = now
    where = "status='missing' AND missing_at<>'' AND datetime(missing_at) <= datetime(?)"
    params: list[Any] = [now, cutoff]
    if source:
        where += " AND source=?"
        params.append(source)
    cur = con.execute(
        f"UPDATE catalog_items SET status='deleted', updated_at=? WHERE {where}",
        params,
    )
    return int(cur.rowcount or 0)


def row_to_item(row: sqlite3.Row, *, matched_by: str = "") -> dict[str, Any]:
    def _json(value: Any, default: Any) -> Any:
        try:
            return json.loads(value) if value else default
        except (json.JSONDecodeError, TypeError):
            return default

    return {
        "catalog_id": str(row["catalog_id"]),
        "source": str(row["source"]),
        "source_item_id": str(row["source_item_id"]),
        "kind": str(row["kind"]),
        "title": str(row["title"]),
        "title_norm": str(row["title_norm"]),
        "original_title": str(row["original_title"]),
        "subtitle": str(row["subtitle"]),
        "year": row["year"] if isinstance(row["year"], int) else None,
        "release_date": str(row["release_date"] or ""),
        "overview": str(row["overview"]),
        "series_name": str(row["series_name"]),
        "series_sequence": str(row["series_sequence"]),
        "runtime_sec": row["runtime_sec"] if isinstance(row["runtime_sec"], int) else None,
        "language": str(row["language"]),
        "region": str(row["region"]),
        "publisher": str(row["publisher"]),
        "rating": _json(row["rating_json"], {}),
        "identifiers": _json(row["identifiers_json"], {}),
        "cover_url": str(row["cover_url"]),
        "deep_link": str(row["deep_link"]),
        "deep_link_level": str(row["deep_link_level"]),
        "deep_link_note": str(row["deep_link_note"]),
        "parent_catalog_id": str(row["parent_catalog_id"]),
        "status": str(row["status"]),
        "availability": {"active": "available", "missing": "missing", "deleted": "deleted"}.get(
            str(row["status"]), "missing"
        ),
        "index_status": str(row["index_status"]),
        "matched_by": matched_by,
    }


def get_item(con: sqlite3.Connection, catalog_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM catalog_items WHERE catalog_id=?", (catalog_id,)
    ).fetchone()
    return row_to_item(row) if row else None


def get_active_item(con: sqlite3.Connection, catalog_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM catalog_items WHERE catalog_id=? AND status='active'", (catalog_id,)
    ).fetchone()
    return row_to_item(row) if row else None


def get_by_source_item(con: sqlite3.Connection, source: str, item_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM catalog_items WHERE source=? AND source_item_id=? AND status='active'",
        (source, item_id),
    ).fetchone()
    return row_to_item(row) if row else None


def contributors_of(con: sqlite3.Connection, catalog_id: str) -> list[dict[str, str]]:
    return [
        {"role": str(r["role"]), "name": str(r["name"])}
        for r in con.execute(
            "SELECT role, name FROM catalog_contributors WHERE catalog_id=? "
            "ORDER BY role, name",
            (catalog_id,),
        )
    ]


def tags_of(con: sqlite3.Connection, catalog_id: str) -> tuple[list[str], list[str]]:
    genres, tags = [], []
    for row in con.execute(
        "SELECT tag_kind, value FROM catalog_tags WHERE catalog_id=? ORDER BY tag_kind, value",
        (catalog_id,),
    ):
        (genres if row["tag_kind"] == "genre" else tags).append(str(row["value"]))
    return genres, tags


def aliases_of(con: sqlite3.Connection, catalog_id: str) -> list[str]:
    return [
        str(r["alias"])
        for r in con.execute(
            "SELECT alias FROM catalog_aliases WHERE catalog_id=? ORDER BY alias", (catalog_id,)
        )
    ]


# ── 查询 ────────────────────────────────────────────────────────────────


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _base_where(
    *,
    kind: str | None,
    source: str | None,
    year_from: int | None,
    year_to: int | None,
    contributor: str | None,
    role: str | None,
    genre: str | None,
    tag: str | None,
    series: str | None,
) -> tuple[list[str], list[Any]]:
    where = ["i.status='active'"]
    params: list[Any] = []
    if kind:
        where.append("i.kind=?")
        params.append(kind)
    if source:
        where.append("i.source=?")
        params.append(source)
    if year_from is not None:
        where.append("i.year>=?")
        params.append(int(year_from))
    if year_to is not None:
        where.append("i.year<=?")
        params.append(int(year_to))
    if contributor:
        where.append(
            "EXISTS(SELECT 1 FROM catalog_contributors c WHERE c.catalog_id=i.catalog_id "
            "AND c.name_norm LIKE ? ESCAPE '\\'"
            + (" AND c.role=?" if role else "")
            + ")"
        )
        params.append(f"%{_escape_like(normalize_text(contributor))}%")
        if role:
            params.append(role)
    elif role:
        where.append(
            "EXISTS(SELECT 1 FROM catalog_contributors c WHERE c.catalog_id=i.catalog_id "
            "AND c.role=?)"
        )
        params.append(role)
    if genre:
        where.append(
            "EXISTS(SELECT 1 FROM catalog_tags t WHERE t.catalog_id=i.catalog_id "
            "AND t.tag_kind='genre' AND t.value_norm LIKE ? ESCAPE '\\')"
        )
        params.append(f"%{_escape_like(normalize_text(genre))}%")
    if tag:
        where.append(
            "EXISTS(SELECT 1 FROM catalog_tags t WHERE t.catalog_id=i.catalog_id "
            "AND t.tag_kind='tag' AND t.value_norm LIKE ? ESCAPE '\\')"
        )
        params.append(f"%{_escape_like(normalize_text(tag))}%")
    if series:
        where.append("i.series_name LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape_like(series)}%")
    return where, params


def _query(
    con: sqlite3.Connection,
    where: list[str],
    params: list[Any],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    sql = (
        "SELECT i.* FROM catalog_items i WHERE "
        + " AND ".join(where)
        + " ORDER BY COALESCE(i.year, 0) DESC, i.title_norm, i.catalog_id LIMIT ?"
    )
    return [row_to_item(r) for r in con.execute(sql, (*params, int(limit)))]


def _alias_exists(con: sqlite3.Connection, catalog_id: str, norm: str, prefix: bool) -> bool:
    if prefix:
        row = con.execute(
            "SELECT 1 FROM catalog_aliases WHERE catalog_id=? AND alias_norm LIKE ? ESCAPE '\\' LIMIT 1",
            (catalog_id, f"{_escape_like(norm)}%"),
        ).fetchone()
    else:
        row = con.execute(
            "SELECT 1 FROM catalog_aliases WHERE catalog_id=? AND alias_norm=?",
            (catalog_id, norm),
        ).fetchone()
    return row is not None


def search_items(
    con: sqlite3.Connection,
    *,
    query: str | None,
    kind: str | None = None,
    source: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    contributor: str | None = None,
    role: str | None = None,
    genre: str | None = None,
    tag: str | None = None,
    series: str | None = None,
    limit: int = 50,
    semantic: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """结构化 + 精确/前缀 + 关键词/FTS + 语义候选合并。

    返回已按优先级去重排序的条目；`matched_by` 取值 exact/structured/
    keyword/semantic。事实以 Catalog 为准，语义分只用于排序。
    """
    base, base_params = _base_where(
        kind=kind, source=source, year_from=year_from, year_to=year_to,
        contributor=contributor, role=role, genre=genre, tag=tag, series=series,
    )
    merged: dict[str, dict[str, Any]] = {}
    priority = {"exact": 0, "structured": 1, "keyword": 2, "semantic": 3}

    def _add(items: list[dict[str, Any]], matched_by: str) -> None:
        for item in items:
            cid = item["catalog_id"]
            current = merged.get(cid)
            if current is None or priority[matched_by] < priority.get(current["matched_by"], 99):
                item = dict(item)
                item["matched_by"] = matched_by
                merged[cid] = item

    qnorm = normalize_text(query) if query else ""

    if qnorm:
        exact = _query(
            con,
            base + ["(i.title_norm=? OR EXISTS(SELECT 1 FROM catalog_aliases a "
                    "WHERE a.catalog_id=i.catalog_id AND a.alias_norm=?))"],
            [*base_params, qnorm, qnorm],
            limit=limit,
        )
        _add(exact, "exact")
        prefix = _query(
            con,
            base + ["(i.title_norm LIKE ? ESCAPE '\\' OR EXISTS(SELECT 1 FROM catalog_aliases a "
                    "WHERE a.catalog_id=i.catalog_id AND a.alias_norm LIKE ? ESCAPE '\\'))"],
            [*base_params, f"{_escape_like(qnorm)}%", f"{_escape_like(qnorm)}%"],
            limit=limit,
        )
        _add(prefix, "keyword")
        like = f"%{_escape_like(qnorm)}%"
        keyword = _query(
            con,
            base + [
                "(i.title_norm LIKE ? ESCAPE '\\' OR i.overview LIKE ? ESCAPE '\\' "
                "OR i.series_name LIKE ? ESCAPE '\\' "
                "OR EXISTS(SELECT 1 FROM catalog_aliases a WHERE a.catalog_id=i.catalog_id "
                "AND a.alias_norm LIKE ? ESCAPE '\\') "
                "OR EXISTS(SELECT 1 FROM catalog_contributors c WHERE c.catalog_id=i.catalog_id "
                "AND c.name_norm LIKE ? ESCAPE '\\') "
                "OR EXISTS(SELECT 1 FROM catalog_tags t WHERE t.catalog_id=i.catalog_id "
                "AND t.value_norm LIKE ? ESCAPE '\\'))"
            ],
            [*base_params, like, like, like, like, like, like],
            limit=limit,
        )
        _add(keyword, "keyword")
        if len(qnorm) >= 3:
            fts_query = '"' + qnorm.replace('"', '""') + '"'
            try:
                ids = [
                    str(r["catalog_id"])
                    for r in con.execute(
                        "SELECT catalog_id FROM catalog_fts WHERE catalog_fts MATCH ? LIMIT ?",
                        (fts_query, int(limit)),
                    )
                ]
            except sqlite3.Error:
                ids = []
            if ids:
                placeholders = ",".join("?" * len(ids))
                fts_rows = con.execute(
                    "SELECT i.* FROM catalog_items i WHERE i.catalog_id IN ("
                    + placeholders
                    + ") AND "
                    + " AND ".join(base),
                    (*ids, *base_params),
                ).fetchall()
                _add([row_to_item(r) for r in fts_rows], "keyword")
    else:
        structured = _query(con, base, base_params, limit=limit)
        _add(structured, "structured")

    for hit in semantic or []:
        item = hit.get("item")
        if not item:
            continue
        # 语义候选也必须服从结构化过滤；这里用一次 Catalog 重读保证 status=active。
        fresh = get_active_item(con, str(item.get("catalog_id") or ""))
        if not fresh:
            continue
        if not _matches_filters(
            con, fresh, kind=kind, source=source, year_from=year_from,
            year_to=year_to, contributor=contributor, role=role,
            genre=genre, tag=tag, series=series,
        ):
            continue
        fresh["_score"] = float(hit.get("score") or 0.0)
        _add([fresh], "semantic")

    items = list(merged.values())
    items.sort(
        key=lambda x: (
            priority.get(str(x.get("matched_by")), 99),
            -float(x.get("_score") or 0.0),
            -(x.get("year") or 0),
            str(x.get("title_norm") or ""),
            str(x.get("catalog_id") or ""),
        )
    )
    return items


def _matches_filters(
    con: sqlite3.Connection,
    item: dict[str, Any],
    *,
    kind: str | None,
    source: str | None,
    year_from: int | None,
    year_to: int | None,
    contributor: str | None,
    role: str | None,
    genre: str | None,
    tag: str | None,
    series: str | None,
) -> bool:
    cid = str(item["catalog_id"])
    if kind and item["kind"] != kind:
        return False
    if source and item["source"] != source:
        return False
    if year_from is not None and (item.get("year") or 0) < year_from:
        return False
    if year_to is not None and (item.get("year") or 0) > year_to:
        return False
    if series and normalize_text(series) not in normalize_text(item.get("series_name")):
        return False
    if contributor:
        names = [normalize_text(c["name"]) for c in contributors_of(con, cid)
                 if not role or c["role"] == role]
        if not any(normalize_text(contributor) in n for n in names):
            return False
    if genre or tag:
        genres, tags = tags_of(con, cid)
        if genre and not any(normalize_text(genre) in normalize_text(g) for g in genres):
            return False
        if tag and not any(normalize_text(tag) in normalize_text(t) for t in tags):
            return False
    return True


# ── 同步状态 ────────────────────────────────────────────────────────────


def sync_state(con: sqlite3.Connection, source: str) -> dict[str, Any] | None:
    row = con.execute("SELECT * FROM catalog_sync_state WHERE source=?", (source,)).fetchone()
    if row is None:
        return None
    try:
        counts = json.loads(row["last_counts_json"] or "{}")
    except (json.JSONDecodeError, TypeError):
        counts = {}
    return {
        "source": str(row["source"]),
        "cursor": str(row["cursor"]),
        "last_run_at": str(row["last_run_at"]),
        "last_ok_at": str(row["last_ok_at"]),
        "last_full_at": str(row["last_full_at"] or ""),
        "last_error": str(row["last_error"]),
        "counts": counts,
    }


def all_sync_states(con: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    return {
        source: state
        for source in SOURCES
        if (state := sync_state(con, source)) is not None
    }


def write_sync_state(
    con: sqlite3.Connection,
    source: str,
    *,
    now: str,
    ok: bool,
    cursor: str = "",
    error: str = "",
    counts: dict[str, Any] | None = None,
    full: bool = False,
) -> None:
    con.execute(
        "INSERT INTO catalog_sync_state(source, cursor, last_run_at, last_ok_at, last_error, "
        "last_counts_json, last_full_at, updated_at) VALUES(?,?,?,?,?,?,?,?) "
        "ON CONFLICT(source) DO UPDATE SET cursor=excluded.cursor, "
        "last_run_at=excluded.last_run_at, "
        "last_ok_at=CASE WHEN excluded.last_ok_at<>'' THEN excluded.last_ok_at "
        "ELSE catalog_sync_state.last_ok_at END, "
        "last_full_at=CASE WHEN excluded.last_full_at<>'' THEN excluded.last_full_at "
        "ELSE catalog_sync_state.last_full_at END, "
        "last_error=excluded.last_error, last_counts_json=excluded.last_counts_json, "
        "updated_at=excluded.updated_at",
        (
            source,
            cursor,
            now,
            now if ok else "",
            (error or "")[:300],
            _stable_json(counts or {}),
            now if (ok and full) else "",
            now,
        ),
    )


def pending_index_count(con: sqlite3.Connection) -> int:
    return int(
        con.execute(
            "SELECT COUNT(*) FROM catalog_items WHERE status='active' "
            "AND (indexed_hash='' OR indexed_hash<>metadata_hash "
            "OR index_status IN ('pending','processing','failed'))"
        ).fetchone()[0]
    )


# ── 个人层 ──────────────────────────────────────────────────────────────


def shelf_list(con: sqlite3.Connection, user_id: str, status: str | None = None) -> list[dict[str, Any]]:
    where = ["s.user_id=?", "s.status<>'none'"]
    params: list[Any] = [user_id]
    if status:
        where.append("s.status=?")
        params.append(status)
    rows = con.execute(
        "SELECT s.status AS shelf_status, s.note AS shelf_note, s.updated_at AS shelf_updated, "
        "i.* FROM catalog_user_shelf s JOIN catalog_items i ON i.catalog_id=s.catalog_id "
        "WHERE " + " AND ".join(where) + " ORDER BY s.updated_at DESC, i.title_norm",
        params,
    ).fetchall()
    out = []
    for row in rows:
        item = row_to_item(row)
        item["shelf_status"] = str(row["shelf_status"])
        item["note"] = str(row["shelf_note"])
        item["updated_at"] = str(row["shelf_updated"])
        out.append(item)
    return out


def shelf_upsert(
    con: sqlite3.Connection,
    user_id: str,
    catalog_id: str,
    status: str,
    note: str,
    now: str,
) -> dict[str, Any]:
    """家庭 MCP 的旧入口：只写 status/note，不改变已有阅读进度。

    新行补 `added_at`；状态进入 in_progress/finished 时，`last_read_at` 跟着
    本次更新时间走。HTTP 书架走 `shelf_upsert_reading`，不依赖这个兼容函数。
    """
    con.execute(
        "INSERT INTO catalog_user_shelf(user_id, catalog_id, status, note, updated_at, "
        "added_at, last_read_at) VALUES(?,?,?,?,?,?,?) "
        "ON CONFLICT(user_id, catalog_id) DO UPDATE SET "
        "status=excluded.status, note=excluded.note, updated_at=excluded.updated_at, "
        "last_read_at=CASE WHEN excluded.status IN ('in_progress','finished') "
        "THEN excluded.updated_at ELSE catalog_user_shelf.last_read_at END",
        (user_id, catalog_id, status, note, now, now,
         now if status in ("in_progress", "finished") else ""),
    )
    # 冲突更新不重置 added_at：必须回读真实行，不能把本次 now 冒充加入时间
    # （评审 P3-3）。
    row = shelf_get(con, user_id, catalog_id)
    if row is None:  # pragma: no cover - 刚 upsert 必然存在
        return {
            "user_id": user_id,
            "catalog_id": catalog_id,
            "status": status,
            "note": note,
            "updated_at": now,
            "added_at": now,
            "last_read_at": now if status in ("in_progress", "finished") else "",
        }
    return {
        "user_id": user_id,
        "catalog_id": catalog_id,
        "status": row["status"],
        "note": row["note"],
        "updated_at": row["updated_at"],
        "added_at": row["added_at"],
        "last_read_at": row["last_read_at"],
    }


def shelf_get(con: sqlite3.Connection, user_id: str, catalog_id: str) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT * FROM catalog_user_shelf WHERE user_id=? AND catalog_id=?",
        (user_id, catalog_id),
    ).fetchone()
    if row is None:
        return None
    return {
        "catalog_id": str(row["catalog_id"]),
        "status": str(row["status"]),
        "note": str(row["note"]),
        "updated_at": str(row["updated_at"]),
        "progress_percent": row["progress_percent"] if isinstance(row["progress_percent"], int) else None,
        "progress_text": str(row["progress_text"] or ""),
        "added_at": str(row["added_at"] or ""),
        "last_read_at": str(row["last_read_at"] or ""),
    }


def notes_list(con: sqlite3.Connection, user_id: str, catalog_id: str | None = None) -> list[dict[str, Any]]:
    where = ["n.user_id=?"]
    params: list[Any] = [user_id]
    if catalog_id:
        where.append("n.catalog_id=?")
        params.append(catalog_id)
    rows = con.execute(
        "SELECT n.catalog_id, n.note, n.updated_at, i.title, i.source, i.kind "
        "FROM catalog_user_notes n JOIN catalog_items i ON i.catalog_id=n.catalog_id "
        "WHERE " + " AND ".join(where) + " ORDER BY n.updated_at DESC",
        params,
    ).fetchall()
    return [
        {
            "catalog_id": str(r["catalog_id"]),
            "title": str(r["title"]),
            "source": str(r["source"]),
            "kind": str(r["kind"]),
            "note": str(r["note"]),
            "updated_at": str(r["updated_at"]),
        }
        for r in rows
    ]


def note_upsert(
    con: sqlite3.Connection, user_id: str, catalog_id: str, note: str, now: str
) -> dict[str, Any]:
    # 空串语义是「清空备注」：保留一条 note='' 的行（design §7.8），
    # 这样“清空”本身也有 updated_at/审计可追溯；列表仍会显示空备注。
    con.execute(
        "INSERT INTO catalog_user_notes(user_id, catalog_id, note, updated_at) "
        "VALUES(?,?,?,?) ON CONFLICT(user_id, catalog_id) DO UPDATE SET "
        "note=excluded.note, updated_at=excluded.updated_at",
        (user_id, catalog_id, note, now),
    )
    return {"catalog_id": catalog_id, "note": note, "updated_at": now}


# ── 个人书架 / 阅读记录（decisions/0099） ──────────────────────────────


def _shelf_fields(row: sqlite3.Row) -> dict[str, Any]:
    """个人行的阅读字段；只给服务层用，不直接下发。"""
    return {
        "shelf_status": str(row["shelf_status"]),
        "shelf_note": str(row["shelf_note"] or ""),
        "shelf_updated": str(row["shelf_updated"] or ""),
        "progress_percent": (
            int(row["progress_percent"])
            if isinstance(row["progress_percent"], int)
            else None
        ),
        "progress_text": str(row["progress_text"] or ""),
        "added_at": str(row["added_at"] or ""),
        "last_read_at": str(row["last_read_at"] or ""),
    }


_SHELF_SELECT = (
    "s.status AS shelf_status, s.note AS shelf_note, s.updated_at AS shelf_updated, "
    "s.progress_percent, s.progress_text, s.added_at, s.last_read_at, i.*"
)


def shelf_list_books(
    con: sqlite3.Connection, user_id: str, status: str | None = None
) -> list[dict[str, Any]]:
    """当前用户的 Calibre 书清单；包含已下架条目，供首页保留记录。"""
    where = ["s.user_id=?", "s.status<>'none'", "i.source='calibre'", "i.kind='book'"]
    params: list[Any] = [user_id]
    if status:
        where.append("s.status=?")
        params.append(status)
    rows = con.execute(
        f"SELECT {_SHELF_SELECT} FROM catalog_user_shelf s "
        "JOIN catalog_items i ON i.catalog_id=s.catalog_id WHERE "
        + " AND ".join(where)
        + " ORDER BY COALESCE(NULLIF(s.last_read_at,''), s.updated_at) DESC, i.title_norm",
        params,
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = row_to_item(row)
        item.update(_shelf_fields(row))
        out.append(item)
    return out


def shelf_get_any(
    con: sqlite3.Connection, user_id: str, catalog_id: str
) -> dict[str, Any] | None:
    """本人某条书架记录 + 书籍快照；不按 active 过滤，用于详情/下架展示。"""
    row = con.execute(
        f"SELECT {_SHELF_SELECT} FROM catalog_user_shelf s "
        "JOIN catalog_items i ON i.catalog_id=s.catalog_id "
        "WHERE s.user_id=? AND s.catalog_id=?",
        (user_id, catalog_id),
    ).fetchone()
    if row is None:
        return None
    item = row_to_item(row)
    item.update(_shelf_fields(row))
    return item


def shelf_upsert_reading(
    con: sqlite3.Connection,
    user_id: str,
    catalog_id: str,
    *,
    status: str,
    progress_percent: int | None,
    progress_text: str,
    note: str,
    added_at: str,
    updated_at: str,
    last_read_at: str,
) -> None:
    """创建/重新加入：写入完整阅读记录（调用方已校验并算好时间）。"""
    con.execute(
        "INSERT INTO catalog_user_shelf(user_id, catalog_id, status, note, progress_percent, "
        "progress_text, added_at, updated_at, last_read_at) "
        "VALUES(?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(user_id, catalog_id) DO UPDATE SET "
        "status=excluded.status, note=excluded.note, "
        "progress_percent=excluded.progress_percent, progress_text=excluded.progress_text, "
        "added_at=excluded.added_at, updated_at=excluded.updated_at, "
        "last_read_at=excluded.last_read_at",
        (
            user_id, catalog_id, status, note, progress_percent, progress_text,
            added_at, updated_at, last_read_at,
        ),
    )


_PATCH_COLUMNS = ("status", "progress_percent", "progress_text", "note")


def shelf_patch_reading(
    con: sqlite3.Connection,
    user_id: str,
    catalog_id: str,
    changes: dict[str, Any],
    now: str,
    last_read_at: str,
) -> bool:
    """按白名单列做绝对值更新；列名不来自请求，值全部参数化。"""
    cols = [c for c in _PATCH_COLUMNS if c in changes]
    if not cols:
        return False
    sets = ", ".join(f"{c}=?" for c in cols)
    cur = con.execute(
        f"UPDATE catalog_user_shelf SET {sets}, updated_at=?, last_read_at=? "
        "WHERE user_id=? AND catalog_id=?",
        (
            *(changes[c] for c in cols),
            now,
            last_read_at,
            user_id,
            catalog_id,
        ),
    )
    return bool(cur.rowcount)


def shelf_set_note(
    con: sqlite3.Connection, user_id: str, catalog_id: str, note: str, now: str
) -> bool:
    """只改备注，不刷新 last_read_at（阅读时间只跟状态/进度走）。"""
    cur = con.execute(
        "UPDATE catalog_user_shelf SET note=?, updated_at=? "
        "WHERE user_id=? AND catalog_id=?",
        (note, now, user_id, catalog_id),
    )
    return bool(cur.rowcount)


def shelf_delete_reading(
    con: sqlite3.Connection, user_id: str, catalog_id: str
) -> bool:
    """删除本人书架行，并在同一事务清掉 legacy 备注行。"""
    cur = con.execute(
        "DELETE FROM catalog_user_shelf WHERE user_id=? AND catalog_id=?",
        (user_id, catalog_id),
    )
    con.execute(
        "DELETE FROM catalog_user_notes WHERE user_id=? AND catalog_id=?",
        (user_id, catalog_id),
    )
    return bool(cur.rowcount)


def shelf_other_active_exists(
    con: sqlite3.Connection, user_id: str, catalog_id: str
) -> bool:
    """DELETE 越权分支的存在性判断：只返回 bool，不读他人字段。"""
    row = con.execute(
        "SELECT 1 FROM catalog_user_shelf WHERE catalog_id=? AND user_id<>? "
        "AND status<>'none' LIMIT 1",
        (catalog_id, user_id),
    ).fetchone()
    return row is not None


def shelf_candidates(
    con: sqlite3.Connection, user_id: str, q: str, offset: int, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """只查 active 的 Calibre 书；LEFT JOIN 本人书架得到 in_shelf。"""
    match = ""
    params: list[Any] = [user_id]
    if q:
        needle = f"%{_escape_like(normalize_text(q))}%"
        match = (
            " AND (i.title_norm LIKE ? ESCAPE '\\' OR i.subtitle LIKE ? ESCAPE '\\' "
            "OR EXISTS(SELECT 1 FROM catalog_contributors c WHERE c.catalog_id=i.catalog_id "
            "AND c.role='author' AND c.name_norm LIKE ? ESCAPE '\\'))"
        )
        params.extend([needle, needle, needle])
    base = (
        "FROM catalog_items i LEFT JOIN catalog_user_shelf s "
        "ON s.catalog_id=i.catalog_id AND s.user_id=? AND s.status<>'none' "
        "WHERE i.source='calibre' AND i.kind='book' AND i.status='active'"
        + match
    )
    total = int(con.execute("SELECT COUNT(*) " + base, params).fetchone()[0])
    rows = con.execute(
        "SELECT i.*, CASE WHEN s.user_id IS NULL THEN 0 ELSE 1 END AS in_shelf "
        + base
        + " ORDER BY i.title_norm, i.catalog_id LIMIT ? OFFSET ?",
        (*params, int(limit), int(offset)),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = row_to_item(row)
        item["in_shelf"] = bool(row["in_shelf"])
        out.append(item)
    return out, total


def authors_for(
    con: sqlite3.Connection, catalog_ids: list[str]
) -> dict[str, str]:
    """按 id 批量取作者，避免个人书架逐条查询造成 N+1。"""
    ids = [str(c) for c in catalog_ids if c]
    if not ids:
        return {}
    grouped: dict[str, list[str]] = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        marks = ",".join("?" * len(chunk))
        for row in con.execute(
            "SELECT catalog_id, name FROM catalog_contributors "
            f"WHERE role='author' AND catalog_id IN ({marks}) ORDER BY name",
            chunk,
        ):
            grouped.setdefault(str(row["catalog_id"]), []).append(str(row["name"]))
    return {cid: " / ".join(names) for cid, names in grouped.items()}


def note_get(
    con: sqlite3.Connection, user_id: str, catalog_id: str
) -> dict[str, Any] | None:
    row = con.execute(
        "SELECT catalog_id, note, updated_at FROM catalog_user_notes "
        "WHERE user_id=? AND catalog_id=?",
        (user_id, catalog_id),
    ).fetchone()
    if row is None:
        return None
    return {
        "catalog_id": str(row["catalog_id"]),
        "note": str(row["note"]),
        "updated_at": str(row["updated_at"]),
    }
