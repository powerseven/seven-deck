from __future__ import annotations

import asyncio
from typing import Any

from .adapters.abs import AbsAdapter
from .adapters.calibre import CalibreAdapter
from .adapters.emby import EmbyAdapter
from .config import settings
from .models import SearchHit

# 只有这三个库能搜。qBittorrent 没有内容检索的意义，不进搜索。
SEARCHABLE: dict[str, type] = {
    "emby": EmbyAdapter,
    "abs": AbsAdapter,
    "calibre": CalibreAdapter,
}

# 语义命中回到哪个库 → 条目类型（SearchHit.kind）
KIND_OF = {"emby": "video", "abs": "audio", "calibre": "book"}

#: 媒体知识层（Orca item 10）的可替换缝：接口就绪后只替换这个函数，
#: 不双写索引。默认返回 None = 继续走现有适配器（decisions/0091）。
async def knowledge_search(query: str, limit: int = 10):
    return None


async def search_semantic(query: str, limit: int = 10) -> tuple[list[SearchHit], str]:
    """按意思搜：把 query 交给 WeKnora 的语义混合检索（decisions/0020）。

    命中的是 deck-library 里我们自己的文档 → 用三段式标题拆回条目 →
    按 source 组 deep_link。返回 (hits, note)；note 说明当次行为
    （未同步/不可用之类），供调用方在响应里透明标注。
    """
    from .adapters import weknora

    note = ""
    try:
        kbs = [k for k in await weknora.list_knowledge_bases(settings) if k["name"] == weknora.DECK_KB_NAME]
        if not kbs:
            return [], "语义索引还没建：先调 sync_library_index（apply=true）"
        raw = [
            h
            for h in await weknora.semantic_search(settings, query, limit, [kbs[0]["id"]])
            if h["score"] > 0
        ]
        raw = raw[:limit]
        if not raw:
            return [], ""
        # hybrid 快路命中自带 title；缺了才反查一次（旧路径兜底）
        by_id: dict[str, str] = {}
        if any(not h.get("title") for h in raw):
            docs = await weknora.docs_by_ids(settings, [h["knowledge_id"] for h in raw])
            by_id = {d["id"]: d.get("title") or "" for d in docs}
        # emby 的深链要 serverId（recon/emby.md）；拿不到就退化为不带 serverId 的链接
        server = ""
        try:
            from .adapters.emby import get_server_id as emby_server_id

            server = await emby_server_id(settings)
        except Exception:  # noqa: BLE001
            server = ""

        hits: list[SearchHit] = []
        for h in raw:
            title = h.get("title") or by_id.get(h["knowledge_id"], "")
            source, item_id, display = weknora.parse_ref_title(title)
            if not source or source not in SEARCHABLE or not display:
                continue
            base = getattr(settings, f"{source}_public", "") or getattr(settings, f"{source}_url", "")
            link = ""
            media_type = str((h.get("media_type") if isinstance(h, dict) else "") or "")
            if source == "emby":
                # 2026-11-05: 落详情页，不自动开播（见 decisions/0074 末节）
                # 2026-11-29：serverId 以前误拼成 `?id=x_sid`（把下划线当分隔符），
                # 与 adapters/emby.py 的形态不一致，Emby 打不开详情页（0083）。
                link = f"{base}/web/index.html#!/item?id={item_id}"
                if server:
                    link += f"&serverId={server}"
            elif source == "abs":
                # 语义索引拿不到 media_type → 默认听书（ting）深链。
                portal = getattr(
                    settings,
                    "pod_public" if media_type == "podcast" else "ting_public",
                    "",
                ) or ""
                portal = portal.rstrip("/")
                route = "show" if media_type == "podcast" else "item"
                # 未配置门户地址时按媒体类型退回对应外壳，播客不能落到听书
                # 的 `/ting/#/item/`（评审 P3-4）。
                fallback = "pod" if media_type == "podcast" else "ting"
                link = (
                    f"{portal}/#/{route}/{item_id}"
                    if portal
                    else f"{base}/{fallback}/#/{route}/{item_id}"
                )
            else:
                link = f"{base}/book/{item_id}"
            # 0021：封面直链，emby/abs 免鉴权，calibre 要会话（前端降级）
            if source == "emby":
                image = f"{base}/Items/{item_id}/Images/Primary?maxHeight=300"
            elif source == "abs":
                image = f"{base}/api/items/{item_id}/cover?width=300"
            else:
                image = f"{base}/cover/{item_id}"
            hits.append(
                SearchHit(
                    source=source,
                    kind=KIND_OF.get(source, ""),
                    title=display,
                    deep_link=link,
                    id=item_id,
                    image_url=image,
                )
            )
        return hits, note
    except Exception as exc:  # noqa: BLE001 - 语义层挂了不算整页失败
        note = f"语义检索不可用（{type(exc).__name__}），退回字面搜索"
        return [], note


async def search_all(query: str, limit: int = 10, source: str | None = None, mode: str = "auto") -> dict[str, Any]:
    """跨库搜索。任一库失败只影响该库，其余照常返回（AGENTS.md 硬规则 3）。

    `mode`（decisions/0020）：
    - "auto"（默认）：先按意思搜（语义索引可用就上）；没命中/不可用时
      自动退回字面搜，并把退回原因写进 `mode_note`；
    - "rule"：只用字面搜（0007 的原行为）；
    - "semantic"：只要语义结果，没有给空计数（不回落）。
    """
    query = (query or "").strip()
    empty = {"ok": True, "query": query, "count": 0, "hits": [], "errors": [], "mode": mode, "note": ""}
    if not query:
        empty["note"] = "关键词为空"
        return empty

    if source:
        if source not in SEARCHABLE:
            return {
                "ok": False,
                "query": query,
                "count": 0,
                "hits": [],
                "errors": [{"source": source, "error": f"未知来源，可选：{', '.join(SEARCHABLE)}"}],
            }
        names = [source]
    else:
        names = list(SEARCHABLE)

    mode = mode if mode in ("auto", "rule", "semantic") else "auto"

    semantic = await knowledge_search(query, limit)
    if semantic is not None:
        hits_k = list(semantic)
        if source:
            hits_k = [h for h in hits_k if h.source == source]
        return {
            "ok": True,
            "query": query,
            "mode": "knowledge",
            "count": len(hits_k),
            "hits": [h.to_dict() for h in hits_k],
            "errors": [],
        }

    async def _rule_pass() -> tuple[list[SearchHit], list[dict[str, str]]]:
        adapters = {name: SEARCHABLE[name](settings) for name in names}
        results = await asyncio.gather(
            *(adapters[name].search(query, limit) for name in names), return_exceptions=True
        )
        hits_r: list[SearchHit] = []
        errors_r: list[dict[str, str]] = []
        for name, item in zip(names, results):
            if isinstance(item, Exception):
                errors_r.append({"source": name, "error": f"{type(item).__name__}: {item}"})
                continue
            hits_r.extend(item)
        return hits_r, errors_r

    mode_note = ""
    if mode in ("auto", "semantic"):
        # auto 时语义和字面一起跑（语义 ~2s 是大头，字面 0.02s 几乎免费，
        # 串行等两次 miss 白亏 2s+）；角度不同，最后按 mode 说用了哪路
        coro = asyncio.gather(_rule_pass(), search_semantic(query, limit), return_exceptions=True)
        try:
            (hits, errors), sem = await coro
        except Exception as exc:  # noqa: BLE001 - 整体挂了按失败处理
            return {**empty, "ok": False, "errors": [{"error": f"{type(exc).__name__}: {exc}"}]}
        if isinstance(sem, Exception):
            sem_hits, sem_note = [], f"语义检索不可用（{type(sem).__name__}）"
        else:
            sem_hits, sem_note = sem
        if source:
            sem_hits = [h for h in sem_hits if h.source == source]
        if sem_hits:
            return {
                "ok": True,
                "query": query,
                "mode": "semantic",
                "count": len(sem_hits),
                "hits": [h.to_dict() for h in sem_hits],
                "errors": [],
            }
        if mode == "semantic":
            return empty  # mode_note 已含原因
        mode_note = sem_note or "语义搜索没命中这个词，按字面返回结果"

    if mode == "rule":
        hits, errors = await _rule_pass()

    out = {
        "ok": True,
        "query": query,
        "mode": "rule",
        "count": len(hits),
        "limit_per_source": limit,
        "hits": [h.to_dict() for h in hits],
        "errors": errors,
    }
    if mode_note:
        out["mode_note"] = mode_note
    return out
