from __future__ import annotations

import asyncio
import time

from ..config import settings
from ..models import AdapterResult, CatalogFetch, CatalogRecord, ResumeItem, SearchHit, Signal
from .base import Adapter, AuthError, SearchError, WriteError, get_retry, make_client


def pick_chapter(chapters: list[dict], current: float) -> str | None:
    """章节名不在进度条目里，按 start/end 反查（recon/audiobookshelf.md §3）。"""
    for ch in chapters or []:
        start = ch.get("start")
        end = ch.get("end")
        if isinstance(start, (int, float)) and isinstance(end, (int, float)):
            if start <= current < end:
                return ch.get("title")
    return None


def normalize(progress: dict, detail: dict | None, base: str) -> ResumeItem:
    detail = detail or {}
    media = detail.get("media") or {}
    meta = media.get("metadata") or {}
    current = float(progress.get("currentTime") or 0)

    # 播客单集的 media.metadata.title 是「节目名」而不是单集标题，必须优先用 displayTitle
    is_podcast = progress.get("mediaItemType") == "podcastEpisode"
    if is_podcast:
        title = progress.get("displayTitle") or meta.get("title") or "未命名"
        subtitle = progress.get("displaySubtitle") or "播客"
    else:
        title = meta.get("title") or "未命名"
        author = meta.get("authorName") or ", ".join(
            a.get("name", "") for a in (meta.get("authors") or []) if a.get("name")
        )
        chapter = pick_chapter(media.get("chapters") or [], current)
        subtitle = " · ".join(x for x in [author, chapter] if x) or "有声书"

    duration = progress.get("duration") or media.get("duration")
    item_id = progress.get("libraryItemId")

    return ResumeItem(
        source="abs",
        kind="audio",
        title=title,
        subtitle=subtitle,
        image_url=f"{base}/api/items/{item_id}/cover?width=400" if item_id else None,
        progress=progress.get("progress"),
        position_sec=round(current, 1) if current else None,
        duration_sec=round(float(duration), 1) if duration else None,
        deep_link=f"{base}/audiobookshelf/item/{item_id}",
        is_finished=bool(progress.get("isFinished")),
        raw_extra={
            "libraryItemId": item_id,
            "mediaItemType": progress.get("mediaItemType"),
            "episodeId": progress.get("episodeId"),
        },
    )


def search_hit(hit: dict, kind: str, base: str) -> SearchHit | None:
    """把 ABS 搜索结果统一成 SearchHit。`kind` = book | podcast。"""
    item = hit.get("libraryItem") or {}
    meta = ((item.get("media") or {}).get("metadata")) or {}
    item_id = item.get("id")
    title = meta.get("title") or item.get("relPath") or ""
    if not title or not item_id:
        return None

    if kind == "book":
        subtitle = " · ".join(x for x in [meta.get("authorName"), meta.get("seriesName")] if x)
    else:
        # 播客命中的是「某一集」，但 ABS 的 metadata.title 给的是节目名
        subtitle = "播客"

    year = meta.get("publishedYear")
    # 2026-12（decisions/0091）：听书主入口是 ting / pod，不再把搜索结果
    # 一律甩进 ABS 后台。未配置门户地址时退回 ABS 域名，至少不产生死链。
    portal = (settings.pod_public if kind == "podcast" else settings.ting_public) or ""
    route = "show" if kind == "podcast" else "item"
    portal = portal.rstrip("/")
    deep_link = (
        f"{portal}/#/{route}/{item_id}"
        if portal
        else f"{base}/audiobookshelf/item/{item_id}"
    )
    return SearchHit(
        source="abs",
        kind="audio",
        title=title,
        subtitle=subtitle,
        deep_link=deep_link,
        year=year if isinstance(year, int) else None,
        id=str(item_id),
        image_url=f"{base}/api/items/{item_id}/cover?width=300",  # 实测免鉴权 200
        media_type=kind,
    )


# ── 页面内播放器（decisions/0039）────────────────────────────────────
# 这里只出「内部统一格式」：轨道用序号指代，上游协议字段（audioFiles/ino
# 等）不出本文件；代理转发用的上游地址与鉴权头也在这里拼好。


def _settings():
    from ..config import settings

    return settings


async def audio_item(item_id: str, episode_id: str = "") -> dict | None:
    """一本有声书 / 一集播客的可播信息。

    `tracks[i]` 按书内顺序编号（1..n），`arr[i]` 是该轨在全书的起点秒；
    `current_sec` 取「继续卡读的那个人」（st.abs_user）的进度；没有配置
    其本人的播放密钥（ABS_ROOT_API_KEY）时 `can_sync` 为 False——
    进度只在本页跳，不写回（写回去才是错的，见 decisions/0039）。
    """
    st = _settings()
    if not (st.abs_url and st.abs_key and item_id):
        return None
    headers = {"Authorization": f"Bearer {st.abs_key}"}
    path = f"/api/items/{item_id}/episode/{episode_id}" if episode_id else f"/api/items/{item_id}"
    async with make_client(st) as client:
        detail = await get_retry(client, f"{st.abs_url}{path}", headers=headers)
        if detail.status_code != 200:
            return None
        media = (detail.json() or {}).get("media") or {}
        if episode_id:
            single = media.get("audioFile")
            files = [single] if single else []
        else:
            files = media.get("audioFiles") or []
        tracks, arr, cur = [], 0.0, 0.0
        for n, f in enumerate(files, 1):
            dur = float(f.get("duration") or 0)
            tracks.append(
                {
                    "index": n,
                    "dur": round(dur, 1) if dur else None,
                    "arr": round(arr, 1),
                    "url": f"{st.abs_url}/api/items/{item_id}/file/{f.get('ino')}",
                }
            )
            arr += dur
        if not episode_id and tracks:
            user = await get_retry(client, f"{st.abs_url}/api/users/{st.abs_user}", headers=headers)
            if user.status_code == 200:
                for p in user.json().get("mediaProgress") or []:
                    if p.get("libraryItemId") == item_id:
                        cur = float(p.get("currentTime") or 0)
                        break
    if not tracks:
        return None
    total = round(arr, 1) or None
    return {
        "tracks": tracks,
        "total": total,
        "current_sec": round(cur, 1) if cur else 0.0,
        "can_sync": bool(st.abs_root_key),
        "auth": headers,
    }


async def save_progress(
    item_id: str, position_sec: float, duration_sec: float, episode_id: str = ""
) -> bool:
    """把播放进度写回「继续卡读的那个人」。

    关键的坑：适配器管理员 key 的主人是 tinyseven，`/api/me/*` 只能写
    key 主人的进度（recon 实测），所以这里必须用继续卡用户自己的 key。
    没配就如实返回 False——宁可不记，不能记到别人头上。
    """
    st = _settings()
    if not (st.abs_url and st.abs_root_key and item_id):
        return False
    tail = f"/{episode_id}" if episode_id else ""
    ratio = position_sec / duration_sec if duration_sec > 0 else 0.0
    try:
        async with make_client(st) as client:
            r = await client.patch(
                f"{st.abs_url}/api/me/progress/{item_id}{tail}",
                headers={"Authorization": f"Bearer {st.abs_root_key}"},
                json={
                    "currentTime": round(float(position_sec), 1),
                    "duration": round(float(duration_sec), 1),
                    "progress": round(min(1.0, max(0.0, ratio)), 4),
                },
            )
            return r.status_code in (200, 201)
    except Exception:  # noqa: BLE001 - 进度写不回去不该影响播放
        return False


def _portal_link(st: object, portal: str, route: str, item_id: str) -> str:
    base = str(portal or "").rstrip("/")
    if base:
        return f"{base}/#/{route}/{item_id}"
    fallback = str(getattr(st, "abs_public", "") or "").rstrip("/")
    return f"{fallback}/audiobookshelf/item/{item_id}" if fallback else ""


def _is_course_library(st: object, library: dict) -> bool:
    wanted = tuple(getattr(st, "catalog_course_library_ids", ()) or ())
    if str(library.get("id") or "") in wanted:
        return True
    name = str(library.get("name") or "").casefold()
    return "课程" in name or "course" in name


def _book_record(st: object, raw: dict, library: dict) -> CatalogRecord | None:
    item_id = str(raw.get("id") or "")
    media = raw.get("media") or {}
    meta = media.get("metadata") or {}
    title = str(meta.get("title") or raw.get("relPath") or "").strip()
    if not (item_id and title):
        return None
    course = _is_course_library(st, library)
    authors = tuple(
        {"role": "author", "name": str(a.get("name")), "source_person_id": str(a.get("id") or "")}
        for a in (meta.get("authors") or []) if isinstance(a, dict) and a.get("name")
    )
    narrators = tuple(
        {"role": "narrator", "name": str(n.get("name")), "source_person_id": str(n.get("id") or "")}
        for n in (meta.get("narrators") or []) if isinstance(n, dict) and n.get("name")
    )
    duration = media.get("duration")
    return CatalogRecord(
        source="abs",
        source_item_id=item_id,
        kind="course" if course else "audiobook",
        title=title,
        subtitle=" · ".join(x for x in [str(meta.get("authorName") or ""), str(library.get("name") or "")] if x),
        year=meta.get("publishedYear") if isinstance(meta.get("publishedYear"), int) else None,
        release_date=str(meta.get("publishedDate") or ""),
        overview=str(meta.get("description") or ""),
        series_name=str(meta.get("seriesName") or ""),
        series_sequence=str(meta.get("seriesSequence") or ""),
        contributors=authors + narrators,
        genres=tuple(str(g) for g in (meta.get("genres") or []) if g),
        tags=tuple(str(t) for t in (meta.get("tags") or []) if t),
        runtime_sec=int(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
        language=str(meta.get("language") or ""),
        publisher=str(meta.get("publisher") or ""),
        identifiers={
            k: str(meta[k]) for k in ("isbn", "asin") if meta.get(k)
        },
        cover_url=f"{str(getattr(st, 'abs_public', '') or '').rstrip('/')}/api/items/{item_id}/cover?width=300",
        deep_link=_portal_link(st, getattr(st, "ting_public", ""), "item", item_id),
        deep_link_level="item",
        library_ids=(str(library.get("id") or ""),),
        source_rev=str(raw.get("updatedAt") or ""),
    )


def _podcast_record(st: object, raw: dict, library: dict) -> tuple[CatalogRecord | None, str]:
    item_id = str(raw.get("id") or "")
    media = raw.get("media") or {}
    meta = media.get("metadata") or {}
    title = str(meta.get("title") or "").strip()
    if not (item_id and title):
        return None, ""
    link = _portal_link(st, getattr(st, "pod_public", ""), "show", item_id)
    show = CatalogRecord(
        source="abs",
        source_item_id=item_id,
        kind="podcast",
        title=title,
        subtitle="播客",
        year=meta.get("publishedYear") if isinstance(meta.get("publishedYear"), int) else None,
        overview=str(meta.get("description") or ""),
        contributors=tuple(
            {"role": "author", "name": str(a.get("name")), "source_person_id": str(a.get("id") or "")}
            for a in (meta.get("authors") or []) if isinstance(a, dict) and a.get("name")
        ),
        genres=tuple(str(g) for g in (meta.get("genres") or []) if g),
        tags=tuple(str(t) for t in (meta.get("tags") or []) if t),
        language=str(meta.get("language") or ""),
        cover_url=f"{str(getattr(st, 'abs_public', '') or '').rstrip('/')}/api/items/{item_id}/cover?width=300",
        deep_link=link,
        deep_link_level="show",
        library_ids=(str(library.get("id") or ""),),
        source_rev=str(raw.get("updatedAt") or ""),
    )
    return show, link


def _podcast_episodes(
    st: object,
    show: CatalogRecord,
    detail: dict,
    *,
    invalid_keys: set[tuple[str, str]] | None = None,
) -> list[CatalogRecord]:
    media = detail.get("media") or {}
    show_title = show.title
    out: list[CatalogRecord] = []
    for ep in media.get("episodes") or []:
        if not isinstance(ep, dict):
            # 元素形状不对时无法按 key 保护这一集；不能静默丢弃，否则旧单集
            # 会被标 missing 并删文档（评审第六轮 P1）。由调用方冻结该库。
            raise SearchError("episode_unavailable")
        ep_id = str(ep.get("id") or ep.get("episodeId") or "")
        title = str(ep.get("title") or "").strip()
        if not ep_id:
            # 有 id 才能按 key 保护；没有 id 的集数同样按库冻结（fail-closed）。
            raise SearchError("episode_unavailable")
        if not title:
            # 有 id 但标题空：交给同步层保护，不能当“这集已消失”（评审 P1-1）。
            if invalid_keys is not None:
                invalid_keys.add(("abs", ep_id))
            continue
        audio_file = ep.get("audioFile") if isinstance(ep.get("audioFile"), dict) else {}
        duration = ep.get("duration") or audio_file.get("duration")
        out.append(
            CatalogRecord(
                source="abs",
                source_item_id=ep_id,
                kind="podcast_episode",
                title=title,
                subtitle=show_title,
                release_date=str(ep.get("publishedAt") or ""),
                overview=str(ep.get("description") or ""),
                runtime_sec=int(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
                cover_url=show.cover_url,
                deep_link=show.deep_link,
                deep_link_level="show",
                parent_source_item_id=show.source_item_id,
                library_ids=show.library_ids,
                source_rev=show.source_rev,
            )
        )
    return out


async def _library_items(
    client: object, url: str, headers: dict[str, str]
) -> tuple[list[dict], bool, str]:
    """读一个 ABS 库的**完整**清单，返回 `(rows, complete, reason)`。

    recon 只验证过 `limit=0`（limit 被忽略、一次回全量），分页行为未知。
    因此以服务端声明的 `total` 为准：`total` 缺失按未知处理（fail-closed），
    `len(results) < total` 时先尝试 `page/limit` 翻页；翻不动就报
    `partial_list`，绝不把半截 200 当完整快照（评审 P1-2）。

    列表里出现非对象或缺 `id` 的行时无法按 key 保护，也不应依赖 `total`
    是否恰好对上：直接报 `malformed_page`、让调用方冻结该库（评审第六轮 P2）。
    已经合法的行仍然返回，避免丢掉本轮可用的元数据更新。
    """
    resp = await get_retry(
        client, url, params={"limit": 0, "minified": "1"}, headers=headers
    )
    resp.raise_for_status()
    payload = resp.json() or {}
    raw_rows = payload.get("results")
    malformed = False
    if isinstance(raw_rows, list):
        rows = []
        for raw in raw_rows:
            if not isinstance(raw, dict) or not str(raw.get("id") or ""):
                malformed = True
                continue
            rows.append(raw)
    else:
        rows = []
        # 声明有内容但 results 不是数组：形状不可信。
        malformed = bool(payload.get("total"))
    total = payload.get("total")
    if not isinstance(total, int) or isinstance(total, bool):
        return rows, False, "total_unknown"
    if malformed:
        return rows, False, "malformed_page"
    if total <= 0:
        # `total=0` 却带回非空行是自相矛盾的服务端快照（代理/上游异常）。
        # 不能当完整清单，否则未返回的旧条目会被标 missing 并删 WeKnora 文档。
        if rows:
            return rows, False, "total_unknown"
        return rows, True, ""

    by_id: dict[str, dict] = {
        str(raw.get("id")): raw for raw in rows if raw.get("id")
    }
    if len(by_id) >= total:
        return rows, True, ""
    page, size = 1, 200
    for _ in range(1000):
        if len(by_id) >= total:
            break
        extra = await get_retry(
            client,
            url,
            params={"page": page, "limit": size, "minified": "1"},
            headers=headers,
        )
        extra.raise_for_status()
        data = extra.json() or {}
        page_rows = data.get("results")
        if isinstance(page_rows, list):
            valid_rows = []
            malformed_page = False
            for raw in page_rows:
                if not isinstance(raw, dict) or not str(raw.get("id") or ""):
                    malformed_page = True
                    continue
                valid_rows.append(raw)
            page_rows = valid_rows
        else:
            page_rows = []
        if malformed_page:
            # 这一页有无法按 key 保护的行：整个库不能宣称完整（评审第六轮 P2）。
            return list(by_id.values()), False, "malformed_page"
        if isinstance(data.get("total"), int) and not isinstance(data.get("total"), bool):
            total = max(total, int(data["total"]))
        new = 0
        for raw in page_rows:
            item_id = str(raw.get("id") or "")
            if item_id and item_id not in by_id:
                by_id[item_id] = raw
                new += 1
        # 服务端忽略 page/limit 时会反复回同一页；没有新 id 就不能再翻。
        if not page_rows or new == 0:
            break
        page += 1
    if len(by_id) < total:
        return list(by_id.values()), False, "partial_list"
    return list(by_id.values()), True, ""


class AbsAdapter(Adapter):
    name = "abs"

    async def run(self) -> AdapterResult:
        st = self.st
        user_id = self.user_id("abs", st.abs_user)
        if not (st.abs_url and st.abs_key and user_id):
            return self.down("未配置 ABS_URL / ABS_API_KEY / ABS_USER_ID")

        headers = {"Authorization": f"Bearer {st.abs_key}"}
        items: list[ResumeItem] = []
        signals: list[Signal] = []
        try:
            async with make_client(st) as client:
                # 唯一能读到「真人」进度的入口：/api/users/{id}
                user = await get_retry(
                    client, f"{st.abs_url}/api/users/{user_id}", headers=headers
                )
                user.raise_for_status()
                raw = user.json().get("mediaProgress") or []

                usable = [
                    p
                    for p in raw
                    if not p.get("isFinished") and not p.get("hideFromContinueListening")
                ]
                usable.sort(key=lambda p: p.get("lastUpdate") or 0, reverse=True)

                # 同一 libraryItemId 只留最近一条：播客的多个单集共用一本书，
                # 而直达链接无法区分单集，重复卡片会指向同一页（见 decisions/0003）
                seen: set[str] = set()
                deduped = []
                for p in usable:
                    iid = p.get("libraryItemId")
                    if iid and iid in seen:
                        continue
                    if iid:
                        seen.add(iid)
                    deduped.append(p)

                async def fetch_detail(iid: str | None, media_type: str | None):
                    # 播客单集不必拉详情：标题/副标题已在 mediaProgress 的
                    # displayTitle/displaySubtitle 里，而详情会返回 2.7–4.5MB
                    # （把整档 2925 集都带上），实测单条耗时 3–4 秒。
                    if not iid or media_type == "podcastEpisode":
                        return None
                    try:
                        resp = await client.get(f"{st.abs_url}/api/items/{iid}", headers=headers)
                        return resp.json() if resp.status_code == 200 else None
                    except Exception:
                        return None

                picks = deduped[:2]
                details = await asyncio.gather(
                    *(fetch_detail(p.get("libraryItemId"), p.get("mediaItemType")) for p in picks)
                )
                for prog, detail in zip(picks, details):
                    try:
                        # 输出用公网基址：直达链接与封面由浏览器加载
                        items.append(normalize(prog, detail, st.abs_public))
                    except Exception:
                        continue

                if usable:
                    newest = max((p.get("lastUpdate") or 0) for p in usable) / 1000
                    days = int((time.time() - newest) // 86400)
                    if days >= 30:
                        signals.append(
                            Signal(
                                svc="Audiobookshelf",
                                severity="info",
                                text=f"{len(deduped)} 个内容停在半途，最近一次是 {days} 天前",
                                evidence=f"users/{user_id[:8]} mediaProgress.lastUpdate",
                            )
                        )
                else:
                    signals.append(
                        Signal(
                            svc="Audiobookshelf",
                            severity="ok",
                            # 只反映 ABS 这一个来源。以前写「没有停在半途的有声书」，
                            # 摆在其他来源的「N 个内容停在半途」下面会被读成"什么都没在途"
                            # （2026-11-03 ghost 首页三处互相打脸）。
                            text="听课/播客：没有停在半途的",
                            evidence="本人在 ABS 的 mediaProgress 过滤后为空",
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            return self.down(f"{type(exc).__name__}: {exc}")

        return AdapterResult(
            name=self.name, ok=True, items=items, signals=signals, in_progress=len(deduped)
        )

    async def fetch_catalog(
        self, *, full: bool = False, cursor: str | None = None
    ) -> CatalogFetch:
        """书/课程 + 播客节目/单集的完整清单（decisions/0098）。"""
        st = self.st
        if not (st.abs_url and st.abs_key):
            return CatalogFetch(
                source="abs", items=[], complete=False,
                errors=[{"source": "abs", "phase": "collect", "reason": "not_configured"}],
            )
        headers = {"Authorization": f"Bearer {st.abs_key}"}
        items: list[CatalogRecord] = []
        errors: list[dict[str, str]] = []
        invalid_keys: set[tuple[str, str]] = set()
        complete = True
        # 每个 book/podcast 库各自上报完整性：一个库 200 空不代表其他库也空
        # （评审 P1-1）。库列表本身失败时 groups 为空，退回源级语义。
        groups: dict[str, bool] = {}
        try:
            async with make_client(st) as client:
                libs_resp = await get_retry(client, f"{st.abs_url}/api/libraries", headers=headers)
                libs_resp.raise_for_status()
                libraries = libs_resp.json().get("libraries") or []
                for lib in libraries:
                    media_type = str(lib.get("mediaType") or "")
                    if media_type not in ("book", "podcast"):
                        continue
                    scope = f"library:{lib.get('id') or ''}"
                    groups[scope] = True
                    try:
                        rows, rows_ok, rows_reason = await _library_items(
                            client,
                            f"{st.abs_url}/api/libraries/{lib['id']}/items",
                            headers,
                        )
                    except Exception as exc:  # noqa: BLE001
                        complete = False
                        groups[scope] = False
                        errors.append({"source": "abs", "phase": "collect",
                                       "reason": f"{type(exc).__name__}"})
                        continue
                    if not rows_ok:
                        # total 未知或少于声明：不能宣称该库完整，否则未返回的
                        # 旧条目会被标 missing / 删文档（评审 P1-2）。
                        complete = False
                        groups[scope] = False
                        errors.append({"source": "abs", "phase": "collect",
                                       "reason": rows_reason})
                    if media_type == "book":
                        for raw in rows:
                            malformed = False
                            try:
                                record = _book_record(st, raw, lib)
                            except Exception:  # noqa: BLE001 - 行形状异常不能静默丢
                                record = None
                                malformed = True
                            if record:
                                items.append(record)
                            else:
                                item_id = str(raw.get("id") or "")
                                if item_id:
                                    invalid_keys.add(("abs", item_id))
                                if malformed:
                                    # 行形状坏到无法解析：库级分类不可信，冻结该库。
                                    # （单纯标题空只按 key 保护，不冻结整库。）
                                    complete = False
                                    groups[scope] = False
                                    errors.append({"source": "abs", "phase": "collect",
                                                   "reason": "invalid_record"})
                        continue
                    for raw in rows:
                        try:
                            show, _link = _podcast_record(st, raw, lib)
                        except Exception:  # noqa: BLE001 - 行形状异常按库冻结
                            show, _link = None, ""
                        if show is None:
                            item_id = str(raw.get("id") or "")
                            if item_id:
                                invalid_keys.add(("abs", item_id))
                            # 父节目无法产出记录时，它下面的旧单集既没被采集、
                            # 也无法按 key 保护；必须冻结整个库，否则同库其他
                            # 正常节目会让组仍算完整，旧单集被标 missing 并删
                            # 文档（评审第六轮 P1）。
                            complete = False
                            groups[scope] = False
                            errors.append({"source": "abs", "phase": "episodes",
                                           "reason": "show_unavailable"})
                            continue
                        items.append(show)
                        show_id = show.source_item_id
                        try:
                            detail = await get_retry(
                                client,
                                f"{st.abs_url}/api/items/{show_id}",
                                params={"expanded": 1},
                                headers=headers,
                            )
                            if detail.status_code != 200:
                                raise SearchError(f"HTTP {detail.status_code}")
                            detail_data = detail.json() or {}
                            media = detail_data.get("media")
                            episodes = media.get("episodes") if isinstance(media, dict) else None
                            if not isinstance(episodes, list):
                                # 节目存在但单集清单缺失/形状不对：不能当成
                                # “这个节目没有单集”，否则旧单集会 missing。
                                raise SearchError("episodes_unavailable")
                            items.extend(_podcast_episodes(
                                st, show, detail_data, invalid_keys=invalid_keys,
                            ))
                        except Exception as exc:  # noqa: BLE001 - 单档失败只丢单集
                            # 单档失败意味着该节目单集清单不完整，不能宣称
                            # 整源 complete，否则 media_sync 会把旧单集误标
                            # missing（评审 P1-2）。只降级当前库。
                            complete = False
                            groups[scope] = False
                            reason = (
                                "episode_unavailable"
                                if str(exc) in ("episodes_unavailable", "episode_unavailable")
                                else f"{type(exc).__name__}"
                            )
                            errors.append({"source": "abs", "phase": "episodes",
                                           "reason": reason})
        except Exception as exc:  # noqa: BLE001
            return CatalogFetch(
                source="abs", items=items, complete=False, groups=groups,
                invalid_keys=invalid_keys,
                errors=[*errors, {"source": "abs", "phase": "collect",
                                  "reason": f"{type(exc).__name__}"}],
            )
        return CatalogFetch(
            source="abs", items=items, complete=complete, errors=errors, groups=groups,
            invalid_keys=invalid_keys,
        )

    async def fetch_item_detail(self, item_id: str) -> dict:
        """读单档详情（含 media.chapters），只用于进度章节名补全。

        只读、用服务端只读 key；失败抛 WriteError，由调用方降级成空章节，
        绝不把章节名编出来。
        """
        st = self.st
        if not (st.abs_url and st.abs_key and item_id):
            raise WriteError("未配置 ABS_URL/ABS_API_KEY 或缺少条目 id")
        headers = {"Authorization": f"Bearer {st.abs_key}"}
        async with make_client(st) as client:
            resp = await get_retry(
                client,
                f"{st.abs_url}/api/items/{item_id}",
                params={"expanded": 1},
                headers=headers,
            )
            if resp.status_code != 200:
                raise WriteError(f"ABS 条目详情返回 HTTP {resp.status_code}")
            data = resp.json()
        return data if isinstance(data, dict) else {}

    async def fetch_progress(self, *, remote_id: str, user_token: str = "") -> list[dict]:
        """读本人进度。

        - 有本人用户 token：先 `/api/me` 验明身份，再读 `/api/me/progress`；
        - 没有 token：用服务端 `ABS_API_KEY` 只读 `/api/users/{remote_id}`；
        - **绝不**回退 `ABS_USER_ID` 或 `ABS_ROOT_API_KEY`。
        """
        st = self.st
        if not (st.abs_url and remote_id):
            raise WriteError("未配置 ABS_URL 或缺少本人 ABS 用户 id")
        async with make_client(st) as client:
            if user_token:
                me = await get_retry(
                    client, f"{st.abs_url}/api/me",
                    headers={"Authorization": f"Bearer {user_token}"},
                )
                if me.status_code != 200 or str((me.json() or {}).get("id") or "") != remote_id:
                    raise WriteError("ABS 用户令牌与本人绑定不一致")
                resp = await get_retry(
                    client, f"{st.abs_url}/api/me/progress",
                    headers={"Authorization": f"Bearer {user_token}"},
                )
                if resp.status_code != 200:
                    raise WriteError(f"ABS 进度读取返回 HTTP {resp.status_code}")
                data = resp.json() or {}
                return [p for p in (data.get("mediaProgress") or data.get("progress") or [])
                        if isinstance(p, dict)]
            if not st.abs_key:
                raise WriteError("缺少服务端 ABS 只读密钥")
            resp = await get_retry(
                client, f"{st.abs_url}/api/users/{remote_id}",
                headers={"Authorization": f"Bearer {st.abs_key}"},
            )
            if resp.status_code != 200:
                raise WriteError(f"ABS 用户进度读取返回 HTTP {resp.status_code}")
            return [p for p in ((resp.json() or {}).get("mediaProgress") or [])
                    if isinstance(p, dict)]

    async def patch_progress(
        self,
        *,
        remote_id: str,
        user_token: str,
        item_id: str,
        position_sec: float,
        duration_sec: float,
        episode_id: str = "",
    ) -> bool:
        """用**本人**用户令牌写绝对值进度；身份不一致直接拒绝。"""
        st = self.st
        if not (st.abs_url and user_token and item_id):
            return False
        tail = f"/{episode_id}" if episode_id else ""
        ratio = position_sec / duration_sec if duration_sec > 0 else 0.0
        async with make_client(st) as client:
            me = await client.get(
                f"{st.abs_url}/api/me",
                headers={"Authorization": f"Bearer {user_token}"},
            )
            if me.status_code != 200 or str((me.json() or {}).get("id") or "") != remote_id:
                return False
            resp = await client.patch(
                f"{st.abs_url}/api/me/progress/{item_id}{tail}",
                headers={"Authorization": f"Bearer {user_token}"},
                json={
                    "currentTime": round(float(position_sec), 1),
                    "duration": round(float(duration_sec), 1),
                    "progress": round(min(1.0, max(0.0, ratio)), 4),
                },
            )
            if resp.status_code not in (200, 201):
                return False
            # 写完重读核对（设计 §7.5）；读不到就当失败，不假装已写。
            check = await client.get(
                f"{st.abs_url}/api/me/progress",
                headers={"Authorization": f"Bearer {user_token}"},
            )
            if check.status_code != 200:
                return False
            data = check.json() or {}
            for row in data.get("mediaProgress") or data.get("progress") or []:
                if not isinstance(row, dict):
                    continue
                if str(row.get("episodeId") or row.get("libraryItemId") or "") != (
                    episode_id or item_id
                ):
                    continue
                return abs(float(row.get("currentTime") or 0) - float(position_sec)) <= 5.0
            return False

    # ── 管理端：列出服务器上的账号（decisions/0011，给页面分配绑定时用） ──


    async def list_items(self, limit: int = 2000) -> list[dict]:
        """全部有声书条目，给语义索引用（decisions/0020）。形状与 Emby 版一致。"""
        st = self.st
        if not (st.abs_url and st.abs_key):
            return []
        headers = {"Authorization": f"Bearer {st.abs_key}"}
        try:
            async with make_client(st) as client:
                libs_resp = await get_retry(client, f"{st.abs_url}/api/libraries", headers=headers)
                libs_resp.raise_for_status()
                libraries = libs_resp.json().get("libraries") or []
                if not libraries:
                    return []
                # limit=0 = 不限量（recon/audiobookshelf.md §清单）
                resps = await asyncio.gather(
                    *(
                        get_retry(
                            client,
                            f"{st.abs_url}/api/libraries/{lib['id']}/items",
                            params={"limit": 0, "minified": "1"},
                            headers=headers,
                        )
                        for lib in libraries
                    ),
                    return_exceptions=True,
                )
        except Exception as exc:  # noqa: BLE001
            raise SearchError(f"ABS 全库清单失败：{type(exc).__name__}: {exc}") from exc
        out = []
        for resp in resps:
            if isinstance(resp, Exception) or resp.status_code != 200:
                continue
            rows = resp.json().get("results") or []
            for item in rows:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                media = item.get("media") or {}
                meta = media.get("metadata") or {}
                title = meta.get("title") or item.get("relPath") or ""
                if not title:
                    continue
                subtitle = "、".join(
                    str(meta.get(k)) for k in ("authorName", "seriesName") if meta.get(k)
                )
                year = meta.get("publishedYear")
                out.append(
                    {
                        "id": str(item["id"]),
                        "title": title,
                        "subtitle": subtitle or "有声书",
                        "overview": str(meta.get("description") or ""),
                        "year": year if isinstance(year, int) else None,
                        "genres": [],
                    }
                )
        return out

    async def list_server_users(self) -> list[dict]:
        """Audiobookshelf 上的所有账号。用管理员的 key 拉清单，返回 id + 用户名。"""
        st = self.st
        if not (st.abs_url and st.abs_key):
            return []
        try:
            async with make_client(st) as client:
                resp = await get_retry(
                    client,
                    f"{st.abs_url}/api/users",
                    headers={"Authorization": f"Bearer {st.abs_key}"},
                )
                resp.raise_for_status()
                rows = resp.json().get("users") or resp.json()
        except Exception:  # noqa: BLE001
            return []
        if not isinstance(rows, list):
            return []
        return [
            {"id": u.get("id") or "", "name": u.get("username") or ""}
            for u in rows
            if isinstance(u, dict) and u.get("id")
        ]

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """ABS 的搜索是「按库」做的：每个 library 各查一次 `?q=`（recon/audiobookshelf.md §7）。"""
        st = self.st
        if not (st.abs_url and st.abs_key):
            return []
        headers = {"Authorization": f"Bearer {st.abs_key}"}
        try:
            async with make_client(st) as client:
                libs_resp = await get_retry(client, f"{st.abs_url}/api/libraries", headers=headers)
                libs_resp.raise_for_status()
                libraries = libs_resp.json().get("libraries") or []
                if not libraries:
                    return []
                resps = await asyncio.gather(
                    *(
                        get_retry(
                            client,
                            f"{st.abs_url}/api/libraries/{lib['id']}/search",
                            params={"q": query},
                            headers=headers,
                        )
                        for lib in libraries
                    ),
                    return_exceptions=True,
                )
        except Exception as exc:  # noqa: BLE001
            raise SearchError(f"ABS 搜索失败：{type(exc).__name__}: {exc}") from exc

        hits: list[SearchHit] = []
        failures: list[str] = []
        for resp in resps:
            if isinstance(resp, Exception):
                failures.append(f"{type(resp).__name__}: {resp}")
                continue
            if resp.status_code != 200:
                failures.append(f"HTTP {resp.status_code}")
                continue
            try:
                data = resp.json()
            except Exception as exc:  # noqa: BLE001
                failures.append(f"响应不是 JSON：{exc}")
                continue
            for key, kind in (("book", "book"), ("episodes", "podcast")):
                for raw in data.get(key) or []:
                    try:
                        hit = search_hit(raw, kind, st.abs_public)
                    except Exception:
                        continue
                    if hit:
                        hits.append(hit)

        # 一个库都没查成 = 这个库是坏的，要说出来；查了一部分就当部分成功
        if not hits and failures and len(failures) == len(resps):
            raise SearchError(f"ABS 搜索失败：{failures[0]}")
        return hits[:limit]


# ── 代登录（decisions/0012）──
# 实测事实（recon 2026-10-22）：
# - 登录端点：这台 NAS 装的是**老版**，挂在根路径 `POST /login`
#   （新版迁到 /auth/login），body {"username","password"} → {user:{id}, token}。
#   注意 `/api/login` 不存在——会被 auth 中间件拦成 401，别踩。
# - 老 /api/users 里没有 token 生效；token 属于这枚 JWT 持有人。
# - 验 token：GET /api/me 带 Bearer → 200=活着。
# - root 管理员 key 也换不出别的用户的 token，必须本人密码。

async def authenticate(st: object, username: str, password: str) -> dict:
    """替成员登录。先打老版根路径，404/405 时退到新版的 /auth/login。"""
    url = getattr(st, "abs_url", "")
    if not url:
        raise WriteError("未配置 ABS_URL")
    body = {"username": username, "password": password}
    try:
        async with make_client(st) as client:
            resp = await client.post(f"{url}/login", json=body)
            if resp.status_code in (404, 405):
                resp = await client.post(f"{url}/auth/login", json=body)
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Audiobookshelf：{type(exc).__name__}: {exc}") from exc
    if resp.status_code == 401:
        raise AuthError("Audiobookshelf 用户名或密码不对")
    if resp.status_code != 200:
        raise WriteError(f"Audiobookshelf 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("Audiobookshelf 登录响应不是 JSON") from exc
    user = data.get("user") or {}
    # 这台 ABS 的 /login 把 token 放在 **user.token** 里，顶层没有 token 字段
    # （2026-11-03 实测响应 keys = user/userDefaultLibraryId/serverSettings/ereaderDevices/Source）。
    # 老代码只读顶层，于是「登录 200 却报没有令牌」——建号验密这一步就是这么卡的。
    token = data.get("token") or data.get("accessToken") or user.get("token") or ""
    if not token or not user.get("id"):
        raise WriteError("Audiobookshelf 登录响应里没有令牌")
    return {"token": token, "user_id": str(user["id"]), "server_id": ""}


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """token 活着吗：GET /api/me 带 Bearer，200 即有效。网络异常上抛。"""
    url = getattr(st, "abs_url", "")
    if not (url and token):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{url}/api/me",
            headers={"Authorization": f"Bearer {token}"},
        )
    return resp.status_code == 200
