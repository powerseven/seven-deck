"""家庭百科的业务层（decisions/0098）。

- 家庭层查询：Catalog 是事实源，WeKnora 语义候选只用于排序/召回；
- 个人层：所有入口都显式接收 `user_id`，SQL 必带该条件；没有任何跨账号参数；
- 输出白名单：不返回 `source_item_id`、库 id、原始 JSON 或上游令牌。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import sqlite3
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

from .. import db
from ..adapters import weknora
from ..adapters.abs import AbsAdapter, pick_chapter
from ..config import settings
from ..models import CatalogRecord
from ..repository import library as lib_repo
from ..repository import media_catalog as repo
from .net import looks_internal

FRESHNESS_TTL = timedelta(hours=24)
log = logging.getLogger(__name__)


class CatalogError(ValueError):
    """可安全返回给模型的业务错误（不含堆栈/SQL/上游响应）。"""

    def __init__(self, code: str, message: str, *, field: str = "", status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.field = field
        self.status = status

    def envelope(self, scope: str = "family") -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": False,
            "scope": scope,
            "error": {"code": self.code, "message": self.message},
        }
        if self.field:
            out["error"]["field"] = self.field
        return out


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _condition_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:24]


def _encode_cursor(offset: int, cond: str) -> str:
    raw = json.dumps({"o": int(offset), "q": cond}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str, cond: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4))
        data = json.loads(raw)
        if data.get("q") != cond or not isinstance(data.get("o"), int) or data["o"] < 0:
            raise ValueError
        return int(data["o"])
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        raise CatalogError(
            "invalid_argument", "cursor 无效或查询条件已变化", field="cursor"
        ) from exc


def _validate_common(
    *,
    kind: str | None,
    source: str | None,
    role: str | None,
    year_from: int | None,
    year_to: int | None,
    limit: int,
) -> None:
    if kind is not None and kind not in repo.KINDS:
        raise CatalogError("invalid_argument", "kind 不在允许值内", field="kind")
    if source is not None and source not in repo.SOURCES:
        raise CatalogError("invalid_argument", "source 不在允许值内", field="source")
    if role is not None and role not in repo.ROLES:
        raise CatalogError("invalid_argument", "role 不在允许值内", field="role")
    if year_from is not None and (not isinstance(year_from, int) or isinstance(year_from, bool)):
        raise CatalogError("invalid_argument", "year_from 必须是整数", field="year_from")
    if year_to is not None and (not isinstance(year_to, int) or isinstance(year_to, bool)):
        raise CatalogError("invalid_argument", "year_to 必须是整数", field="year_to")
    if year_from is not None and year_to is not None and year_from > year_to:
        raise CatalogError("invalid_argument", "year_from 不能大于 year_to", field="year_from")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 50:
        raise CatalogError("invalid_argument", "limit 必须在 1..50", field="limit")


def _freshness(states: dict[str, dict[str, Any]], source: str) -> tuple[str, list[dict[str, str]]]:
    state = states.get(source)
    if state is None:
        return "stale", [{"source": source, "reason": "never_synced"}]
    # 首次同步就失败时 last_ok_at 为空；先看 last_error，才能报出「上次失败」
    # 而不是误导成「还没同步过」（评审 P3-3）。
    if state.get("last_error"):
        return "stale", [{"source": source, "reason": "sync_failed"}]
    if not state.get("last_ok_at"):
        return "stale", [{"source": source, "reason": "never_synced"}]
    try:
        ok_at = datetime.fromisoformat(str(state["last_ok_at"]))
        if ok_at.tzinfo is None:
            ok_at = ok_at.replace(tzinfo=timezone.utc)
    except ValueError:
        return "stale", [{"source": source, "reason": "bad_sync_time"}]
    if datetime.now(timezone.utc) - ok_at > FRESHNESS_TTL:
        return "stale", [{"source": source, "reason": "stale"}]
    return "cached", []


def catalog_freshness(source: str = "calibre") -> tuple[str, str]:
    """家庭书库快照的新鲜度与可操作提示（不访问网络、不回显地址）。

    返回 `(freshness, hint)`：`cached` / `stale` / `empty`。
    `empty` 只表示「快照新鲜且整个 active 库确实为 0 条」，不是同步失败。
    """
    try:
        with db.read_conn() as con:
            state = repo.sync_state(con, source)
            total = int(
                con.execute(
                    "SELECT COUNT(*) FROM catalog_items "
                    "WHERE source=? AND status='active'",
                    (source,),
                ).fetchone()[0]
            )
    except Exception as exc:  # noqa: BLE001 - 新鲜度是提示，不是硬依赖
        log.warning("catalog freshness read failed: %s", type(exc).__name__)
        return "stale", "家庭书库快照读取失败，请稍后重试"
    if state is not None and state.get("last_error"):
        return "stale", "家庭书库上次同步失败，已保留旧快照；请查看 catalog_sync --status"
    if state is None or not state.get("last_ok_at"):
        return "stale", "家庭书库尚未同步，请先执行 python -m seven_deck.catalog_sync --apply --source calibre"
    try:
        ok_at = datetime.fromisoformat(str(state["last_ok_at"]))
        if ok_at.tzinfo is None:
            ok_at = ok_at.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return "stale", "家庭书库同步时间不可解析；请查看 catalog_sync --status"
    if datetime.now(timezone.utc) - ok_at > FRESHNESS_TTL:
        return "stale", "家庭书库快照超过 24 小时，可能不是最新；可重新执行 catalog_sync"
    if total == 0:
        return "empty", ""
    return "cached", ""


def _family_view(
    con: sqlite3.Connection,
    item: dict[str, Any],
    *,
    matched_by: str,
    freshness: str,
) -> dict[str, Any]:
    cid = str(item["catalog_id"])
    return {
        "catalog_id": cid,
        "title": item["title"],
        "kind": item["kind"],
        "source": item["source"],
        "year": item.get("year"),
        "subtitle": item.get("subtitle") or "",
        "contributors": repo.contributors_of(con, cid),
        "series": (
            {"name": item.get("series_name"), "sequence": item.get("series_sequence")}
            if item.get("series_name")
            else None
        ),
        "genres": repo.tags_of(con, cid)[0],
        "tags": repo.tags_of(con, cid)[1],
        "availability": item.get("availability", "available"),
        "deep_link": item.get("deep_link") or "",
        "deep_link_level": item.get("deep_link_level") or "none",
        "cover_url": _public_url(item.get("cover_url") or ""),
        "matched_by": matched_by,
        "freshness": freshness,
        "visibility": "shared",
    }


def _public_url(url: str) -> str:
    """只把公网地址交给模型；内网/回环地址一律清空。"""
    value = str(url or "").strip()
    if not value:
        return ""
    return "" if looks_internal(value) else value


def _public_link(item: dict[str, Any]) -> tuple[str, str, str]:
    link = str(item.get("deep_link") or "").strip()
    level = str(item.get("deep_link_level") or "item")
    if not link or looks_internal(link):
        return "", "none", "公网地址未配置"
    return link, level, str(item.get("deep_link_note") or "")


async def semantic_candidates(query: str, *, limit: int = 20) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """WeKnora 语义候选 → Catalog 行；失败只降级，不影响结构化/FTS。"""
    if not (query and settings.weknora_url and settings.weknora_api_key):
        # 未配置语义索引：结构化/FTS 仍可用，不算降级。
        return [], []
    try:
        kbs = await weknora.list_knowledge_bases(settings)
    except Exception as exc:  # noqa: BLE001 - 语义只是加分项
        log.warning("weknora kb list failed: %s", type(exc).__name__)
        return [], [{"source": "weknora", "reason": "index_stale"}]
    kb = next((k for k in kbs if k["name"] == weknora.DECK_KB_NAME), None)
    if kb is None or not kb.get("embedding_model_id"):
        return [], [{"source": "weknora", "reason": "index_stale"}]
    try:
        hits = await weknora.semantic_search(settings, query, limit, [kb["id"]])
    except Exception as exc:  # noqa: BLE001
        log.warning("weknora semantic search failed: %s", type(exc).__name__)
        return [], [{"source": "weknora", "reason": "index_stale"}]
    # hybrid 快路通常自带 title；缺了要按 knowledge_id 批量反查，不能把
    # 命中静默丢掉（评审 P2-4，和 search.py 的旧路径保持一致）。
    by_id: dict[str, str] = {}
    if any(not str(h.get("title") or "") for h in hits):
        try:
            docs = await weknora.docs_by_ids(
                settings, [str(h["knowledge_id"]) for h in hits if not h.get("title")]
            )
            by_id = {str(d["id"]): str(d.get("title") or "") for d in docs}
        except Exception as exc:  # noqa: BLE001 - 反查失败只少几个候选
            log.warning("weknora docs_by_ids fallback failed: %s", type(exc).__name__)
    out: list[dict[str, Any]] = []
    with db.read_conn() as con:
        for hit in hits:
            title = str(hit.get("title") or "") or by_id.get(str(hit.get("knowledge_id") or ""), "")
            source, item_id, _ = weknora.parse_ref_title(title)
            if not (source and item_id):
                continue
            item = repo.get_by_source_item(con, source, item_id)
            if item:
                out.append({"item": item, "score": float(hit.get("score") or 0.0)})
    return out, []


async def search_family_media(
    *,
    query: str | None = None,
    kind: str | None = None,
    source: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    contributor: str | None = None,
    role: str | None = None,
    genre: str | None = None,
    tag: str | None = None,
    series: str | None = None,
    limit: int = 10,
    cursor: str | None = None,
) -> dict[str, Any]:
    _validate_common(
        kind=kind, source=source, role=role, year_from=year_from,
        year_to=year_to, limit=limit,
    )
    q = str(query or "").strip() or None
    filters = (kind, source, year_from, year_to, contributor, role, genre, tag, series)
    if not q and not any(v is not None and v != "" for v in filters):
        raise CatalogError("invalid_argument", "至少给 query 或一个结构化过滤", field="query")

    cond = _condition_hash({
        "q": repo.normalize_text(q or ""),
        "kind": kind, "source": source, "year_from": year_from, "year_to": year_to,
        "contributor": repo.normalize_text(contributor or ""), "role": role,
        "genre": repo.normalize_text(genre or ""), "tag": repo.normalize_text(tag or ""),
        "series": repo.normalize_text(series or ""),
    })
    offset = _decode_cursor(cursor, cond) if cursor else 0

    degraded: list[dict[str, str]] = []
    semantic: list[dict[str, Any]] = []
    if q:
        semantic, sem_deg = await semantic_candidates(q)
        degraded.extend(sem_deg)
    # cursor 是 offset 封装；按 offset+limit 重新查询，而不是先取一个固定
    # 候选池再截断。超出 MAX_RESULTS 时明确 degraded + 无 next_cursor
    # （评审 P3-7：契约写清“最多 N 条”，不再让大结果集提前静默结束）。
    max_results = 500
    need = offset + limit + 1
    # 上限附近要多取一条用于判断“还有没有”，否则 fetch_limit 被夹在 500 时
    # len(candidates) 永远不可能 > offset+limit，result_cap 分支不可达
    # （评审 P2-2）。501 条只在需要探测上限时取，正常分页不受影响。
    fetch_limit = max_results + 1 if need > max_results else max(50, need)
    with db.read_conn() as con:
        candidates = repo.search_items(
            con,
            query=q, kind=kind, source=source, year_from=year_from, year_to=year_to,
            contributor=contributor, role=role, genre=genre, tag=tag, series=series,
            limit=fetch_limit, semantic=semantic,
        )
        states = repo.all_sync_states(con)
        page = candidates[offset: offset + limit]
        items = []
        for item in page:
            fresh, deg = _freshness(states, item["source"])
            degraded.extend(d for d in deg if d not in degraded)
            view = _family_view(con, item, matched_by=str(item.get("matched_by") or ""), freshness=fresh)
            link, level, note = _public_link(item)
            view["deep_link"] = link
            view["deep_link_level"] = level
            if note:
                view["deep_link_note"] = note
            items.append(view)
        more = len(candidates) > offset + limit
        capped = offset + limit >= max_results
        if capped and more:
            degraded.append({"source": "catalog", "reason": "result_cap",
                             "max": max_results})
        next_cursor = _encode_cursor(offset + limit, cond) if more and not capped else ""
    modes = {str(i.get("matched_by")) for i in candidates}
    if "exact" in modes:
        mode = "structured"
    elif "keyword" in modes:
        mode = "keyword"
    elif "semantic" in modes:
        mode = "semantic"
    elif "structured" in modes:
        mode = "structured"
    else:
        mode = "structured"
    if semantic and "semantic" in modes and ("keyword" in modes or "exact" in modes):
        mode = "mixed"
    # 去重 + 稳定顺序
    degraded = list({json.dumps(d, sort_keys=True): d for d in degraded}.values())
    return {
        "ok": True,
        "scope": "family",
        "mode": mode,
        "count": len(items),
        "items": items,
        "next_cursor": next_cursor,
        "degraded": degraded,
    }


def get_family_media(catalog_id: str) -> dict[str, Any]:
    cid = str(catalog_id or "").strip()
    if cid.count(":") < 2:
        raise CatalogError("invalid_argument", "catalog_id 格式不对", field="catalog_id")
    with db.read_conn() as con:
        item = repo.get_active_item(con, cid)
        if item is None:
            raise CatalogError("not_found", "没有这个条目，或它已下架", status=404)
        states = repo.all_sync_states(con)
        fresh, _ = _freshness(states, item["source"])
        view = _family_view(con, item, matched_by="exact", freshness=fresh)
        view.update(
            {
                "original_title": item.get("original_title") or "",
                "release_date": item.get("release_date") or "",
                "runtime_sec": item.get("runtime_sec"),
                "language": item.get("language") or "",
                "region": item.get("region") or "",
                "publisher": item.get("publisher") or "",
                "identifiers": {
                    k: v for k, v in (item.get("identifiers") or {}).items()
                    if isinstance(v, (str, int, float)) and k.lower() in {"isbn", "imdb", "tmdb", "tvdb"}
                },
                "overview": item.get("overview") or "",
                "series_name": item.get("series_name") or "",
                "series_sequence": item.get("series_sequence") or "",
            }
        )
        link, level, note = _public_link(item)
        view["deep_link"], view["deep_link_level"] = link, level
        if note:
            view["deep_link_note"] = note
    return {"ok": True, "scope": "family", "item": view}


# ── 个人层 ──────────────────────────────────────────────────────────────


def _mine_view(con: sqlite3.Connection, item: dict[str, Any], **extra: Any) -> dict[str, Any]:
    # 链接与 level 必须一起过公网过滤：清空内网链接后 level 若是 item，
    # 模型会误以为“有可打开链接”（评审 P3-1）。
    link, level, note = _public_link(item)
    view = {
        "catalog_id": item["catalog_id"],
        "title": item["title"],
        "kind": item["kind"],
        "source": item["source"],
        "year": item.get("year"),
        "subtitle": item.get("subtitle") or "",
        "deep_link": link,
        "deep_link_level": level,
        "visibility": "mine",
    }
    if note:
        view["deep_link_note"] = note
    view.update(extra)
    return view


def list_my_shelf(user_id: str, status: str | None = None) -> dict[str, Any]:
    if not user_id:
        raise CatalogError("unauthorized", "缺少当前身份", status=401)
    if status is not None and status not in repo.SHELF_STATUSES:
        raise CatalogError("invalid_argument", "status 只能是 wishlist/in_progress/finished", field="status")
    with db.read_conn() as con:
        items = repo.shelf_list(con, user_id, status)
        out = [
            _mine_view(con, item, shelf_status=item["shelf_status"], note=item["note"],
                       updated_at=item["updated_at"])
            for item in items
        ]
    return {"ok": True, "scope": "mine", "count": len(out), "items": out}


def update_my_shelf(user_id: str, catalog_id: str, status: str, note: str | None = None) -> dict[str, Any]:
    if status not in repo.SHELF_ALL:
        raise CatalogError("invalid_argument", "status 只能是 wishlist/in_progress/finished/none", field="status")
    now = _now()
    with db.write_tx() as con:
        item = repo.get_active_item(con, str(catalog_id or ""))
        if item is None:
            raise CatalogError("not_found", "没有这个条目，或它已下架", status=404)
        current = repo.shelf_get(con, user_id, item["catalog_id"])
        # note=None 表示不改备注；给空串才清空（绝对值写）。
        text = (str(current["note"]) if current else "") if note is None else str(note)[:2000]
        row = repo.shelf_upsert(con, user_id, item["catalog_id"], status, text, now)
    from .. import audit

    audit.record("family.update_my_shelf", {"catalog_id": item["catalog_id"], "status": status},
                 {"ok": True}, user=user_id)
    # 输出白名单：不返回内部 user_id，只给展示字段。
    public_row = {k: v for k, v in row.items() if k != "user_id"}
    return {"ok": True, "scope": "mine", "item": {**public_row, "title": item["title"]}}


def get_my_notes(user_id: str, catalog_id: str | None = None) -> dict[str, Any]:
    """家庭 MCP 备注视图（decisions/0098/0099）。

    已上架 Calibre 书的备注以 `catalog_user_shelf.note` 为准；其余条目仍读
    legacy `catalog_user_notes`。HTTP 书架只读写 shelf.note，两套状态不打架。
    """
    if not user_id:
        raise CatalogError("unauthorized", "缺少当前身份", status=401)
    wanted = str(catalog_id) if catalog_id else None
    with db.read_conn() as con:
        rows = repo.notes_list(con, user_id, wanted)
        shelves = repo.shelf_list(con, user_id)
    merged = {str(row["catalog_id"]): row for row in rows}
    for item in shelves:
        if (
            str(item.get("source") or "") != "calibre"
            or str(item.get("kind") or "") != "book"
            or str(item.get("shelf_status") or "") in ("", "none")
        ):
            continue
        cid = str(item["catalog_id"])
        if wanted and cid != wanted:
            continue
        merged[cid] = {
            "catalog_id": cid,
            "title": str(item.get("title") or ""),
            "source": "calibre",
            "kind": "book",
            "note": str(item.get("note") or ""),
            "updated_at": str(item.get("updated_at") or ""),
        }
    out = sorted(
        merged.values(),
        key=lambda row: (str(row.get("updated_at") or ""), str(row.get("catalog_id") or "")),
        reverse=True,
    )
    return {"ok": True, "scope": "mine", "count": len(out), "items": out}


def set_my_note(user_id: str, catalog_id: str, note: str) -> dict[str, Any]:
    text = unicodedata.normalize("NFKC", str(note or "")).strip()[:2000]
    now = _now()
    with db.write_tx() as con:
        item = repo.get_active_item(con, str(catalog_id or ""))
        if item is None:
            raise CatalogError("not_found", "没有这个条目，或它已下架", status=404)
        shelf = repo.shelf_get(con, user_id, item["catalog_id"])
        on_shelf = bool(
            shelf
            and str(shelf.get("status") or "") != "none"
            and item.get("source") == "calibre"
            and item.get("kind") == "book"
        )
        if on_shelf:
            repo.shelf_set_note(con, user_id, item["catalog_id"], text, now)
            row = {
                "catalog_id": item["catalog_id"],
                "note": text,
                "updated_at": now,
            }
        else:
            row = repo.note_upsert(con, user_id, item["catalog_id"], text, now)
    from .. import audit

    audit.record("family.set_my_note", {"catalog_id": item["catalog_id"], "note_len": len(text)},
                 {"ok": True}, user=user_id)
    return {"ok": True, "scope": "mine", "item": {**row, "title": item["title"]}}


def list_my_music_favorites(user_id: str) -> dict[str, Any]:
    if not user_id:
        raise CatalogError("unauthorized", "缺少当前身份", status=401)
    rows = lib_repo.favorites_listing(user_id)
    out = []
    with db.read_conn() as con:
        for row in rows:
            item = repo.get_by_source_item(con, "emby", str(row.get("ref") or ""))
            if item and item["kind"] in ("music_track", "music_album"):
                out.append(_mine_view(con, item, image=_public_url(item.get("cover_url") or "")))
            else:
                out.append({
                    "catalog_id": "",
                    "title": str(row.get("title") or ""),
                    "kind": "music_track",
                    "source": "emby",
                    "subtitle": str(row.get("sub") or ""),
                    "deep_link": "",
                    "deep_link_level": "none",
                    "visibility": "mine",
                    "image": _public_url(str(row.get("image") or "")),
                })
    return {"ok": True, "scope": "mine", "count": len(out), "items": out}


def set_my_music_favorite(user_id: str, catalog_id: str, on: bool) -> dict[str, Any]:
    with db.read_conn() as con:
        item = repo.get_active_item(con, str(catalog_id or ""))
    if item is None:
        raise CatalogError("not_found", "没有这个条目，或它已下架", status=404)
    if item["source"] != "emby" or item["kind"] not in ("music_track", "music_album"):
        raise CatalogError("invalid_argument", "只能收藏 Emby 的音乐条目", field="catalog_id")
    lib_repo.favorite_set(
        user_id,
        {"ref": item["source_item_id"], "title": item["title"], "sub": item.get("subtitle") or "",
         "image": item.get("cover_url") or ""},
        bool(on),
    )
    from .. import audit

    audit.record("family.set_my_music_favorite", {"catalog_id": item["catalog_id"], "on": bool(on)},
                 {"ok": True}, user=user_id)
    return {"ok": True, "scope": "mine", "catalog_id": item["catalog_id"], "on": bool(on)}


# ── ABS 个人进度 ────────────────────────────────────────────────────────


def _abs_identity(user_id: str) -> tuple[str, str]:
    """返回 (remote_id, user_token)。只认本人绑定，绝不回退 ABS_USER_ID。"""
    from .. import vault
    from ..repository.users import bindings_of

    remote_id = str(bindings_of(user_id).get("abs") or "")
    cred = vault.get_credential(user_id, "abs") or {}
    token = str(cred.get("token") or "")
    if not remote_id:
        remote_id = str(cred.get("token_user_id") or "")
    return remote_id, token


def _ensure_unique_abs_identity(remote_id: str) -> None:
    """两个 deck 账号绑同一个 ABS 用户时，进度在 ABS 侧无法再细分。

    这种配置下继续读/写会把同一个人的进度显示给另一个账号。宁可 403 让
    管理员改正绑定，也不冒充“本人进度”（评审 P2-6）。
    """
    from ..repository.users import count_shared_identity

    if remote_id and count_shared_identity("abs", remote_id) > 1:
        raise CatalogError(
            "forbidden_shared_abs_identity",
            "多个 deck 账号绑定了同一个 Audiobookshelf 用户，个人进度无法隔离；"
            "请先改为各自绑定本人 ABS 账号",
            status=403,
        )


def _progress_view(con: sqlite3.Connection, raw: dict[str, Any]) -> dict[str, Any] | None:
    item_id = str(raw.get("episodeId") or raw.get("libraryItemId") or "")
    if not item_id:
        return None
    item = repo.get_by_source_item(con, "abs", item_id)
    current = float(raw.get("currentTime") or 0)
    duration = float(raw.get("duration") or 0)
    link, link_level, _ = _public_link(item) if item else ("", "none", "")
    return {
        "catalog_id": item["catalog_id"] if item else "",
        "title": (item or {}).get("title") or raw.get("displayTitle") or "",
        "kind": (item or {}).get("kind") or "audiobook",
        "chapter": "",
        "episode_title": str(raw.get("displayTitle") or "") if raw.get("episodeId") else "",
        "position_sec": round(current, 1),
        "duration_sec": round(duration, 1) if duration else None,
        "progress": round(min(1.0, max(0.0, float(raw.get("progress") or (current / duration if duration else 0)))), 4),
        "last_update": str(raw.get("lastUpdate") or ""),
        "finished": bool(raw.get("isFinished")),
        "deep_link": link,
        "deep_link_level": link_level,
        "visibility": "mine",
    }


async def get_my_listening_progress(user_id: str, catalog_id: str | None = None, limit: int = 10) -> dict[str, Any]:
    if not user_id:
        raise CatalogError("unauthorized", "缺少当前身份", status=401)
    if not isinstance(limit, int) or not 1 <= limit <= 50:
        raise CatalogError("invalid_argument", "limit 必须在 1..50", field="limit")
    remote_id, token = _abs_identity(user_id)
    if not remote_id:
        return {"ok": True, "scope": "mine", "count": 0, "items": [],
                "degraded": [{"source": "abs", "reason": "not_bound"}]}
    _ensure_unique_abs_identity(remote_id)
    adapter = AbsAdapter(settings)
    try:
        raws = await adapter.fetch_progress(remote_id=remote_id, user_token=token)
    except Exception as exc:  # noqa: BLE001
        log.warning("abs progress read failed: %s", type(exc).__name__)
        return {"ok": True, "scope": "mine", "count": 0, "items": [],
                "degraded": [{"source": "abs", "reason": "upstream_failed"}]}
    out = []
    with db.read_conn() as con:
        for raw in sorted(raws, key=lambda r: float(r.get("lastUpdate") or 0), reverse=True):
            view = _progress_view(con, raw)
            if view is None:
                continue
            if catalog_id and view["catalog_id"] != catalog_id:
                continue
            out.append(view)
    page = out[:limit]
    # 章节名不在进度条目里；按 design §7.4 用 media.chapters 的
    # start<=currentTime<end 反查。只对当前页的听书/课程拉详情，失败留空并
    # 标 degraded，绝不编造章节（评审 P3-1）。
    degraded: list[dict[str, str]] = []
    sem = asyncio.Semaphore(5)

    async def enrich(view: dict[str, Any]) -> None:
        if view.get("kind") not in ("audiobook", "course") or not view.get("catalog_id"):
            return
        parts = str(view["catalog_id"]).split(":", 2)
        if len(parts) != 3:
            return
        async with sem:
            try:
                detail = await adapter.fetch_item_detail(parts[2])
            except Exception as exc:  # noqa: BLE001 - 章节补全失败不影响进度本体
                log.warning("abs chapter lookup failed: %s", type(exc).__name__)
                degraded.append({"source": "abs", "reason": "chapter_unavailable",
                                 "detail": type(exc).__name__})
                return
        chapters = (detail.get("media") or {}).get("chapters") or []
        chapter = pick_chapter(chapters, float(view.get("position_sec") or 0))
        if chapter:
            view["chapter"] = str(chapter)

    if page:
        await asyncio.gather(*(enrich(view) for view in page))
    return {
        "ok": True, "scope": "mine", "count": len(page), "items": page,
        **({"degraded": list({json.dumps(d, sort_keys=True): d for d in degraded}.values())}
           if degraded else {}),
    }


async def update_my_listening_progress(
    user_id: str, catalog_id: str, position_sec: float, apply: bool = False
) -> dict[str, Any]:
    remote_id, token = _abs_identity(user_id)
    if not remote_id or not token:
        raise CatalogError(
            "not_bound",
            "当前账号没有绑定 Audiobookshelf 的用户令牌，无法写本人进度",
            status=403,
        )
    _ensure_unique_abs_identity(remote_id)
    with db.read_conn() as con:
        item = repo.get_active_item(con, str(catalog_id or ""))
    if item is None:
        raise CatalogError("not_found", "没有这个条目，或它已下架", status=404)
    if item["source"] != "abs" or item["kind"] not in ("audiobook", "course", "podcast_episode"):
        raise CatalogError("invalid_argument", "只能更新 ABS 听书/课程/播客单集的进度", field="catalog_id")
    if not isinstance(position_sec, (int, float)) or isinstance(position_sec, bool) or position_sec < 0:
        raise CatalogError("invalid_argument", "position_sec 必须是非负数", field="position_sec")
    adapter = AbsAdapter(settings)
    before = await adapter.fetch_progress(remote_id=remote_id, user_token=token)
    current = 0.0
    for raw in before:
        if str(raw.get("libraryItemId")) == item["source_item_id"] or str(raw.get("episodeId") or "") == item["source_item_id"]:
            current = float(raw.get("currentTime") or 0)
            break
    duration = float(item.get("runtime_sec") or 0)
    if not duration:
        raise CatalogError("upstream_failed", "条目缺少时长，暂时不能写进度", status=502)
    after = {"currentTime": round(float(position_sec), 1),
             "duration": round(duration, 1),
             "progress": round(min(1.0, max(0.0, float(position_sec) / duration)), 4)}
    if not apply:
        return {
            "ok": True, "scope": "mine", "preview": True,
            "before": {"position_sec": round(current, 1)},
            "after": after,
            "hint": "确认无误后加 apply=true 才会真的写 ABS。",
        }
    is_episode = item["kind"] == "podcast_episode"
    library_item_id = (
        item.get("parent_source_item_id") if is_episode else item["source_item_id"]
    ) or item["source_item_id"]
    ok = await adapter.patch_progress(
        remote_id=remote_id, user_token=token, item_id=library_item_id,
        position_sec=float(position_sec), duration_sec=duration,
        episode_id=item["source_item_id"] if is_episode else "",
    )
    if not ok:
        raise CatalogError("upstream_failed", "ABS 没有接受这次进度写入", status=502)
    from .. import audit

    audit.record(
        "family.update_my_listening_progress",
        {"catalog_id": item["catalog_id"], "before": round(current, 1),
         "after": round(float(position_sec), 1)},
        {"ok": True}, user=user_id,
    )
    return {"ok": True, "scope": "mine", "applied": True, "item": {
        "catalog_id": item["catalog_id"], "position_sec": round(float(position_sec), 1),
        "duration_sec": round(duration, 1),
    }}


# ── 写入侧辅助（media_sync 用） ─────────────────────────────────────────


def make_record(raw: CatalogRecord) -> CatalogRecord:
    """统一清洗：标题必填、深链/封面只保留公网地址。"""
    title = str(raw.title or "").strip()
    if not title:
        raise ValueError("目录条目缺少标题")
    raw.title = title[:500]
    raw.overview = str(raw.overview or "")[:8000]
    raw.deep_link, level, note = _public_link(
        {"deep_link": raw.deep_link, "deep_link_level": raw.deep_link_level,
         "deep_link_note": raw.deep_link_note}
    )
    raw.deep_link_level = level
    raw.deep_link_note = note
    raw.cover_url = _public_url(raw.cover_url)
    return raw


def status_snapshot() -> dict[str, Any]:
    """`catalog_sync --status` 的只读快照（库不存在时不建库）。"""
    if not db.db_path().is_file():
        return {"ok": True, "sources": {}, "items": {}, "index_pending": 0,
                "generated_at": str(int(time.time())), "db_exists": False}
    try:
        with db.read_existing() as con:
            states = repo.all_sync_states(con)
            counts = {
                str(r["source"]): {
                    "active": int(r["active"] or 0),
                    "missing": int(r["missing"] or 0),
                    "deleted": int(r["deleted"] or 0),
                }
                for r in con.execute(
                    "SELECT source, "
                    "SUM(status='active') AS active, SUM(status='missing') AS missing, "
                    "SUM(status='deleted') AS deleted FROM catalog_items GROUP BY source"
                )
            }
            pending = repo.pending_index_count(con)
    except (db.DatabaseError, sqlite3.Error):
        return {"ok": False, "sources": {}, "items": {}, "index_pending": 0,
                "db_exists": True, "error": "storage_unavailable"}
    return {"ok": True, "sources": states, "items": counts, "index_pending": pending,
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "db_exists": True}
