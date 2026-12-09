from __future__ import annotations

import asyncio
from typing import Any

from ..models import AdapterResult, CatalogFetch, CatalogRecord, ResumeItem, SearchHit, Signal
from .base import Adapter, AuthError, SearchError, WriteError, get_retry, make_client

TICKS = 10_000_000.0  # Emby 用 100ns 计时

TYPE_LABEL = {"Movie": "电影", "Episode": "剧集", "Audio": "音乐", "MusicVideo": "MV"}


def _settings():
    from ..config import settings

    return settings


def normalize(item: dict, base: str) -> ResumeItem:
    """把 Emby 条目统一成 ResumeItem。纯函数，便于单测。"""
    typ = item.get("Type") or ""
    ud = item.get("UserData") or {}
    runtime = (item.get("RunTimeTicks") or 0) / TICKS
    position = (ud.get("PlaybackPositionTicks") or 0) / TICKS

    if typ == "Episode":
        season = item.get("ParentIndexNumber")
        episode = item.get("IndexNumber")
        code = ""
        if season is not None and episode is not None:
            code = f" S{season:02d}E{episode:02d}"
        subtitle = f"{(item.get('SeriesName') or '')}{code}".strip(" ·")
        title = item.get("Name") or "未命名"
    elif typ == "Audio":
        artists = item.get("Artists") or []
        subtitle = " · ".join(x for x in [item.get("Album"), artists[0] if artists else None] if x)
        title = item.get("Name") or "未命名"
    else:
        subtitle = TYPE_LABEL.get(typ, typ)
        title = item.get("Name") or "未命名"

    # Audio 的 PlaybackPositionTicks 恒为 0 且没有 PlayedPercentage（recon/emby.md 坑 5）
    if typ == "Audio":
        progress = None
        position_sec = None
        duration_sec = None
        kind = "audio"
    else:
        pct = ud.get("PlayedPercentage")
        if isinstance(pct, (int, float)):
            progress = round(pct / 100, 4)
        elif runtime > 0:
            progress = round(position / runtime, 4)
        else:
            progress = None
        position_sec = round(position, 1) if position > 0 else None
        duration_sec = round(runtime, 1) if runtime > 0 else None
        kind = "video"

    tag = (item.get("ImageTags") or {}).get("Primary")
    image = f"{base}/Items/{item.get('Id')}/Images/Primary?maxHeight=400"
    if tag:
        image += f"&tag={tag}"

    server_id = item.get("ServerId") or ""
    # 2026-11-05: 原来是 ?appstart=item-<id>_<serverId>（PWA 启动协议），
    # 实测点进去只到 Emby 首页、还得自己翻片子。改用 web 客户端的条路由深链。
    # 2026-11-05 最终取舍：落**详情页**，不自动开播。
    # 「直接开播」技术可行（?appstart=play-<id>_<sid> → playbackManager.play），
    # 但产品上不采用：用户要先看简介/进度，再决定播不播。见 decisions/0074 末节。
    deep = f"{base}/web/index.html#!/item?id={item.get('Id')}"
    if server_id:
        deep += f"&serverId={server_id}"

    return ResumeItem(
        source="emby",
        kind=kind,
        title=title,
        subtitle=subtitle,
        image_url=image,
        progress=progress,
        position_sec=position_sec,
        duration_sec=duration_sec,
        deep_link=deep,
        is_finished=bool(ud.get("Played")),
        raw_extra={"id": item.get("Id"), "type": typ},
    )


def search_hit(item: dict, base: str) -> SearchHit | None:
    """把 Emby 搜索结果统一成 SearchHit。非媒体类型（标签/流派/工作室）返回 None。"""
    typ = item.get("Type") or ""
    if typ not in ("Movie", "Episode", "Audio"):
        return None

    if typ == "Episode":
        season, episode = item.get("ParentIndexNumber"), item.get("IndexNumber")
        code = ""
        if season is not None and episode is not None:
            code = f" S{season:02d}E{episode:02d}"
        title = item.get("Name") or "未命名"
        subtitle = f"{(item.get('SeriesName') or '')}{code}".strip(" ·")
        kind = "video"
    elif typ == "Audio":
        artists = item.get("Artists") or []
        # Artists 正常是字符串列表，但也有服务返回对象列表，两种都认
        artist = ""
        if artists:
            first = artists[0]
            artist = first.get("Name") or "" if isinstance(first, dict) else str(first)
        title = item.get("Name") or "未命名"
        subtitle = " · ".join(x for x in [item.get("Album"), artist or None] if x)
        kind = "audio"
    else:
        title = item.get("Name") or "未命名"
        subtitle = TYPE_LABEL.get(typ, typ)
        kind = "video"

    # 同上：直达条目而不是首页
    # 同上：详情页，不自动开播。
    deep = f"{base}/web/index.html#!/item?id={item.get('Id')}"
    if item.get("ServerId"):
        deep += f"&serverId={item['ServerId']}"

    year = item.get("ProductionYear")
    return SearchHit(
        source="emby",
        kind=kind,
        title=title,
        subtitle=subtitle,
        deep_link=deep,
        year=year if isinstance(year, int) else None,
        id=str(item.get("Id") or ""),
        image_url=(
            f"{base}/Items/{item.get('Id')}/Images/Primary?maxHeight=300"
            + (f"&tag={(item.get('ImageTags') or {}).get('Primary', '')}"
               if (item.get("ImageTags") or {}).get("Primary") else "")
        ),
    )


_CATALOG_PEOPLE_ROLE = {
    "Actor": "actor",
    "Director": "director",
    "Writer": "writer",
    "Producer": "producer",
    "Composer": "composer",
    "Artist": "artist",
}

_CATALOG_TYPES = {
    "Movie": "movie",
    "Series": "series",
    "Episode": "episode",
    "MusicAlbum": "music_album",
    "Audio": "music_track",
}


def _catalog_link(item_id: str, server_id: str, public: str) -> str:
    """已验证可落详情页的深链（不用旧代码里的 `#!/item` 形式）。"""
    base = str(public or "").rstrip("/")
    if not base:
        return ""
    tail = f"_{server_id}" if server_id else ""
    return f"{base}/web/index.html?appstart=item-{item_id}{tail}"


def _catalog_people(raw: dict) -> tuple[dict[str, str], ...]:
    out: list[dict[str, str]] = []
    for person in raw.get("People") or []:
        if not isinstance(person, dict):
            continue
        role = _CATALOG_PEOPLE_ROLE.get(str(person.get("Type") or ""))
        name = str(person.get("Name") or "").strip()
        if role and name:
            out.append({"role": role, "name": name,
                        "source_person_id": str(person.get("Id") or "")})
    return tuple(out)


def catalog_from_emby(raw: dict, st: object) -> CatalogRecord | None:
    """Emby 条目 → 统一 CatalogRecord。上游字段名只活在这里。"""
    if not isinstance(raw, dict):
        return None
    item_id = str(raw.get("Id") or "")
    title = str(raw.get("Name") or "").strip()
    kind = _CATALOG_TYPES.get(str(raw.get("Type") or ""))
    if not (item_id and title and kind):
        return None
    public = str(getattr(st, "emby_public", "") or getattr(st, "emby_url", "") or "")
    server_id = str(raw.get("ServerId") or "")
    series_name = str(raw.get("SeriesName") or "")
    seq = ""
    if kind == "episode" and raw.get("ParentIndexNumber") is not None and raw.get("IndexNumber") is not None:
        seq = f"S{int(raw['ParentIndexNumber']):02d}E{int(raw['IndexNumber']):02d}"
    if kind == "series":
        series_name = title
    artists = raw.get("Artists") or []
    artist = str(artists[0]) if artists and not isinstance(artists[0], dict) else ""
    people = list(_catalog_people(raw))
    if artist:
        people.append({"role": "artist", "name": artist, "source_person_id": ""})
    studios = raw.get("Studios") or []
    publisher = str((studios[0] or {}).get("Name") or "") if studios and isinstance(studios[0], dict) else ""
    rating = {}
    for key, out_key in (("CommunityRating", "community"), ("OfficialRating", "official"),
                         ("CriticRating", "critic")):
        if raw.get(key) is not None:
            rating[out_key] = raw[key]
    runtime = raw.get("RunTimeTicks")
    cover = ""
    if public:
        cover = f"{public.rstrip('/')}/Items/{item_id}/Images/Primary?maxHeight=400"
    tag = (raw.get("ImageTags") or {}).get("Primary")
    if tag and cover:
        cover += f"&tag={tag}"
    # 只有真正有父条目的类型才建父子关系：
    # - Episode → SeriesId
    # - 音乐曲目 → AlbumId
    # Movie/Series 的 ParentId 通常是库/文件夹根节点，不会出现在 Catalog 里，
    # 拿它当父关系既没有意义，也会在回填时触发空父/跨批次问题（评审 P1-1）。
    parent = ""
    if kind == "episode":
        parent = str(raw.get("SeriesId") or "")
    elif kind == "music_track":
        parent = str(raw.get("AlbumId") or "")
    return CatalogRecord(
        source="emby",
        source_item_id=item_id,
        kind=kind,
        title=title,
        original_title=str(raw.get("OriginalTitle") or ""),
        sort_title=str(raw.get("SortName") or ""),
        subtitle=(f"{series_name} {seq}".strip() if kind == "episode" else
                  ("剧集" if kind == "series" else ("音乐" if kind.startswith("music") else "电影"))),
        year=raw.get("ProductionYear") if isinstance(raw.get("ProductionYear"), int) else None,
        release_date=str(raw.get("PremiereDate") or ""),
        overview=str(raw.get("Overview") or ""),
        series_name=series_name,
        series_sequence=seq,
        contributors=tuple(people),
        genres=tuple(str(g) for g in (raw.get("Genres") or []) if g),
        tags=tuple(str(t) for t in (raw.get("Tags") or []) if t),
        rating=rating,
        runtime_sec=int(runtime / TICKS) if isinstance(runtime, (int, float)) and runtime > 0 else None,
        language=str(raw.get("PreferredMetadataLanguage") or ""),
        region=str(raw.get("ProductionLocations")[0] if raw.get("ProductionLocations") else ""),
        publisher=publisher,
        identifiers={str(k): str(v) for k, v in (raw.get("ProviderIds") or {}).items()},
        cover_url=cover,
        deep_link=_catalog_link(item_id, server_id, public),
        deep_link_level="item",
        parent_source_item_id=parent,
        source_rev=str(raw.get("DateLastSaved") or raw.get("DateCreated") or ""),
    )


class EmbyAdapter(Adapter):
    name = "emby"

    async def run(self) -> AdapterResult:
        st = self.st
        user_id = self.user_id("emby", st.emby_user)
        if not (st.emby_url and st.emby_key and user_id):
            return self.down("未配置 EMBY_URL / EMBY_API_KEY / EMBY_USER_ID")

        items: list[ResumeItem] = []
        signals: list[Signal] = []
        try:
            async with make_client(st) as client:
                base = f"{st.emby_url}/Users/{user_id}/Items/Resume"

                # 两个查询各司其职，不能合并：MediaTypes=Video 是 Emby 自己折叠过的
                # 「每剧一张」列表（实测 24 条），而 Video,Audio 混查会给出 30 条视频，
                # 两者算出来的东西不一样（recon/emby.md §4）。数字必须可追溯到确定的那个查询。
                video_req = get_retry(
                    client, base,
                    params={"Limit": 50, "MediaTypes": "Video", "api_key": st.emby_key},
                )
                audio_req = get_retry(
                    client, base,
                    params={"Limit": 200, "MediaTypes": "Video,Audio", "api_key": st.emby_key},
                )
                video_resp, mixed_resp = await asyncio.gather(video_req, audio_req)
                video_resp.raise_for_status()

                for raw in (video_resp.json().get("Items") or []):
                    try:
                        items.append(normalize(raw, st.emby_public))
                    except Exception:
                        continue

                # 音频只能从混合列表里捞：单写 MediaTypes=Audio 实测返回 0 条
                first_audio = next(
                    (
                        raw
                        for raw in (mixed_resp.json().get("Items") or [])
                        if raw.get("Type") == "Audio"
                    ),
                    None,
                )
                if first_audio:
                    try:
                        items.append(normalize(first_audio, st.emby_public))
                    except Exception:
                        pass

                try:
                    counts = await client.get(
                        f"{st.emby_url}/Items/Counts", params={"api_key": st.emby_key}
                    )
                    counts.raise_for_status()
                    c = counts.json()
                    signals.append(
                        Signal(
                            svc="Emby",
                            severity="ok",
                            text=(
                                f"影音库：{c.get('MovieCount', 0)} 部电影 · "
                                f"{c.get('EpisodeCount', 0)} 集剧 · {c.get('SongCount', 0)} 首歌"
                            ),
                            evidence="GET /Items/Counts",
                        )
                    )
                except Exception:
                    pass
        except Exception as exc:  # noqa: BLE001 - 降级优先
            return self.down(f"{type(exc).__name__}: {exc}")

        # 只有视频有秒级进度；音频条目是「最近在听」，不算停在半途（decisions/0003）
        in_progress = sum(1 for i in items if i.kind == "video" and i.progress is not None)
        return AdapterResult(
            name=self.name, ok=True, items=items, signals=signals, in_progress=in_progress
        )

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """跨库搜索的第一站：Emby 的 `SearchTerm` 查询（recon/emby.md §9）。"""
        st = self.st
        if not (st.emby_url and st.emby_key):
            return []
        base = (
            f"{st.emby_url}/Users/{self.user_id('emby', st.emby_user)}/Items" if st.emby_user else f"{st.emby_url}/Items"
        )
        try:
            async with make_client(st) as client:
                resp = await get_retry(
                    client,
                    base,
                    params={
                        "Recursive": "true",
                        "SearchTerm": query,
                        # 服务端是「先取 Limit 条再按类型过滤」，所以要多取一些，
                        # 否则 Tag/Genre/Studio 会把名额吃掉（recon/emby.md §9）
                        "Limit": limit * 3,
                        "IncludeItemTypes": "Movie,Episode,Audio",
                        "api_key": st.emby_key,
                    },
                )
                resp.raise_for_status()
                raw_items = resp.json().get("Items") or []
        except Exception as exc:  # noqa: BLE001 - 转换成可识别的搜索失败
            raise SearchError(f"Emby 搜索失败：{type(exc).__name__}: {exc}") from exc

        hits: list[SearchHit] = []
        for raw in raw_items:
            try:
                hit = search_hit(raw, st.emby_public)
            except Exception:
                continue
            if hit:
                hits.append(hit)
        return hits[:limit]

    async def list_items(self, limit: int = 2000) -> list[dict]:
        """全库条目清单，给语义索引用（decisions/0020）。

        统一内部形状 {id,title,subtitle,overview,year}；服务端字段名
        （Overview/Genres/ProductionYear…）只活在这个函数里。
        """
        st = self.st
        if not (st.emby_url and st.emby_key):
            return []
        base = (
            f"{st.emby_url}/Users/{self.user_id('emby', st.emby_user)}/Items"
            if st.emby_user
            else f"{st.emby_url}/Items"
        )
        try:
            async with make_client(st) as client:
                resp = await get_retry(
                    client,
                    base,
                    params={
                        "Recursive": "true",
                        "Limit": limit,
                        "IncludeItemTypes": "Movie,Series,Episode",
                        "Fields": "Overview,Genres,ProductionYear",
                        "SortBy": "SortName",
                        "api_key": st.emby_key,
                    },
                )
                resp.raise_for_status()
                items = resp.json().get("Items") or []
        except Exception as exc:  # noqa: BLE001
            raise SearchError(f"Emby 全库清单失败：{type(exc).__name__}: {exc}") from exc
        out = []
        for raw in items:
            if not isinstance(raw, dict) or not (raw.get("Id") and raw.get("Name")):
                continue
            itype = raw.get("Type") or ""
            subtitle = ""
            if itype == "Episode":
                subtitle = " · ".join(
                    str(raw.get(k) or "") for k in ("SeriesName",) if raw.get(k)
                )
            elif itype == "Series":
                subtitle = "剧集"
            else:
                subtitle = "电影"
            out.append(
                {
                    "id": str(raw["Id"]),
                    "title": str(raw["Name"]),
                    "subtitle": subtitle,
                    "overview": str(raw.get("Overview") or ""),
                    "year": raw.get("ProductionYear") if isinstance(raw.get("ProductionYear"), int) else None,
                    "genres": [str(g) for g in (raw.get("Genres") or [])][:6],
                    "server_id": str(raw.get("ServerId") or ""),
                }
            )
        return out

    async def fetch_catalog(
        self, *, full: bool = False, cursor: str | None = None
    ) -> CatalogFetch:
        """影视 + 音乐全量分页（decisions/0098）。

        不共用旧 `list_items()` 的 2000 上限：音乐 6010 首必须翻到底。
        `full` 本版只用于显式全量对账；默认也是分页全量读 + 本地 diff。
        """
        st = self.st
        if not (st.emby_url and st.emby_key):
            return CatalogFetch(
                source="emby", items=[], complete=False,
                errors=[{"source": "emby", "phase": "collect", "reason": "not_configured"}],
            )
        uid = self.user_id("emby", st.emby_user)
        video_base = f"{st.emby_url}/Users/{uid}/Items" if uid else f"{st.emby_url}/Items"
        # 音乐/专辑必须走 `/Items` + `UserId=`：recon 实测 `/Users/{uid}/Items`
        # 会无视 Audio/search 条件，恒返 10 个 CollectionFolder（评审 P1-2）。
        music_base = f"{st.emby_url}/Items"
        music_user = {"UserId": uid} if uid else {}
        fields = (
            "Overview,Genres,ProductionYear,People,Studios,OfficialRating,CommunityRating,"
            "RunTimeTicks,Tags,ProviderIds,ImageTags,DateCreated,DateLastSaved,SeriesName,"
            "SeriesId,ParentIndexNumber,IndexNumber,ServerId,PremiereDate,OriginalTitle,SortName,"
            "AlbumId,Artists"
        )
        groups = (
            ("Movie,Series,Episode", 200, video_base, {}, "video"),
            ("MusicAlbum", 200, music_base, music_user, "music_album"),
            ("Audio", 200, music_base, music_user, "music_track"),
        )
        records: list[CatalogRecord] = []
        video_raws: list[dict] = []
        errors: list[dict[str, str]] = []
        invalid_keys: set[tuple[str, str]] = set()
        warnings: list[dict[str, str]] = []
        complete = True
        group_status: dict[str, bool] = {}
        async with make_client(st) as client:
            for include, page_size, group_base, extra_params, scope in groups:
                group_ok = True
                expected = (
                    {"Movie", "Series", "Episode"}
                    if include == "Movie,Series,Episode"
                    else {include}
                )
                start = 0
                declared_total: int | None = None
                exhausted = False
                failed = False
                seen_page_ids: set[str] = set()
                unexpected_reported = False
                invalid_type_reported = False
                for _page in range(200):  # 防御：源异常时不无限翻页
                    params = {
                        "Recursive": "true",
                        "IncludeItemTypes": include,
                        "Fields": fields,
                        "SortBy": "SortName",
                        "StartIndex": start,
                        "Limit": page_size,
                        "api_key": st.emby_key,
                        **extra_params,
                    }
                    try:
                        resp = await get_retry(client, group_base, params=params)
                        resp.raise_for_status()
                        payload = resp.json()
                        rows = payload.get("Items") or []
                    except Exception as exc:  # noqa: BLE001 - 单组失败不拖垮其他组
                        complete = False
                        group_ok = False
                        failed = True
                        errors.append({"source": "emby", "phase": "collect",
                                       "reason": f"{type(exc).__name__}"})
                        break
                    if not isinstance(rows, list):
                        rows = []
                    page_ids = [
                        str(raw.get("Id")) for raw in rows
                        if isinstance(raw, dict) and raw.get("Id")
                    ]
                    # 唯一 id 才是完整性依据：页间重叠、服务端忽略 StartIndex、
                    # 或页内重复都会让 start 追上 total 而实际少拿条目。只要出现
                    # 任何重复，就冻结该组，绝不进入 missing 判定（评审 P1-1）。
                    duplicate = (
                        len(set(page_ids)) != len(page_ids)
                        or any(item_id in seen_page_ids for item_id in page_ids)
                    )
                    if duplicate:
                        complete = False
                        group_ok = False
                        failed = True
                        errors.append({"source": "emby", "phase": "collect",
                                       "reason": "pagination_duplicate"})
                        break
                    # 没有 id 的行无法与旧条目对账，同样按组失败处理（fail-closed）。
                    if len(page_ids) != len(rows):
                        complete = False
                        group_ok = False
                        failed = True
                        errors.append({"source": "emby", "phase": "collect",
                                       "reason": "malformed_page"})
                        break
                    seen_page_ids.update(page_ids)
                    unexpected: list[str] = []
                    invalid_type = False
                    for raw in rows:
                        if not isinstance(raw, dict):
                            continue
                        itype = str(raw.get("Type") or "")
                        item_id = str(raw.get("Id") or "")
                        if include == "Movie,Series,Episode":
                            if itype in expected:
                                video_raws.append(raw)
                            elif itype:
                                unexpected.append(itype)
                            else:
                                # 有 id 但 Type 缺失：按 key 保护，旧条目不得
                                # 被标 missing；组级分类不可信，同时冻结本组。
                                invalid_type = True
                                if item_id:
                                    invalid_keys.add(("emby", item_id))
                            continue
                        record = catalog_from_emby(raw, st)
                        if itype in expected:
                            if record:
                                records.append(record)
                            else:
                                # 有 id 但标题等字段非法：把键交给同步层保护，
                                # 不能静默当成“源里没有”（评审 P1-1）。
                                if item_id:
                                    invalid_keys.add(("emby", item_id))
                        elif itype:
                            unexpected.append(itype)
                        else:
                            invalid_type = True
                            if item_id:
                                invalid_keys.add(("emby", item_id))
                    if invalid_type and not invalid_type_reported:
                        # Type 都读不到时无法确认该组分类完整，按组失败处理；
                        # 逐 key 保护已保证旧条目不会被标 missing（评审 P1-2）。
                        invalid_type_reported = True
                        complete = False
                        group_ok = False
                        errors.append({"source": "emby", "phase": "collect",
                                       "reason": "invalid_type"})
                    if unexpected and not unexpected_reported:
                        # 端点把过滤条件吃掉（recon 的 CollectionFolder 形态）：
                        # 映射不出目标类型就不能宣称完整，绝不能因此标旧条目 missing。
                        unexpected_reported = True
                        complete = False
                        group_ok = False
                        errors.append({"source": "emby", "phase": "collect",
                                       "reason": "unexpected_types"})
                    total = payload.get("TotalRecordCount")
                    if isinstance(total, int) and not isinstance(total, bool) and total > 0:
                        declared_total = total
                    start += len(rows)
                    # `TotalRecordCount=0` 在带类型过滤时是“未知”，不是“到底”；
                    # 只有正数才可作为终止依据（recon/emby.md §9）。
                    if not rows or (declared_total is not None and start >= declared_total):
                        exhausted = True
                        break
                if (
                    exhausted and not failed and declared_total is not None
                    and len(seen_page_ids) < declared_total
                ):
                    # 有数据但不足服务端声明的总数（半截 200）：空页不是“到底”，
                    # 未返回的旧条目绝不能被标 missing / 删文档（评审 P1-2）。
                    complete = False
                    group_ok = False
                    errors.append({"source": "emby", "phase": "collect",
                                   "reason": "partial_page"})
                if not exhausted and not failed:
                    # 翻到 200 页还没到底：清单被截断，不能宣称 complete，
                    # 否则未返回的条目会被误标 missing（评审 P3-8）。
                    complete = False
                    group_ok = False
                    errors.append({"source": "emby", "phase": "collect",
                                   "reason": "page_limit"})
                group_status[scope] = group_ok
            # 列表没带回 People 的视频条目，按上限补详情；失败留空，不编造演员。
            # 上限可配置（CATALOG_EMBY_DETAIL_LIMIT，0=不补）；详情失败不再静默：
            # 标 complete=False，宁可保留旧条目也不能因为缺演员而误删（评审 P3-2）。
            detail_limit = max(0, int(getattr(st, "catalog_emby_detail_limit", 40) or 0))
            for index, raw in enumerate(video_raws):
                if "People" not in raw and index < detail_limit and raw.get("Id"):
                    try:
                        detail = await get_retry(
                            client,
                            f"{video_base}/{raw['Id']}",
                            params={"Fields": fields, "api_key": st.emby_key},
                        )
                        if detail.status_code == 200:
                            raw = {**raw, **(detail.json() or {})}
                        else:
                            raise SearchError(f"HTTP {detail.status_code}")
                    except Exception as exc:  # noqa: BLE001 - 详情失败不拖垮整个源
                        complete = False
                        group_status["video"] = False
                        errors.append({"source": "emby", "phase": "detail",
                                       "reason": type(exc).__name__})
                record = catalog_from_emby(raw, st)
                if record:
                    records.append(record)
                else:
                    item_id = str(raw.get("Id") or "")
                    if item_id:
                        invalid_keys.add(("emby", item_id))
            not_enriched = sum(
                1 for index, raw in enumerate(video_raws)
                if "People" not in raw and index >= detail_limit and raw.get("Id")
            )
            if not_enriched:
                # 非致命：仍可同步，但按人物查会缺这些条目。报告里显式说明，
                # 让运维按 CATALOG_EMBY_DETAIL_LIMIT 调整（评审 P3-3）。
                warnings.append({
                    "source": "emby", "phase": "detail", "reason": "detail_limit",
                    "limit": detail_limit, "not_enriched": not_enriched,
                })
        return CatalogFetch(
            source="emby", items=records, complete=complete, errors=errors,
            groups=group_status, invalid_keys=invalid_keys, warnings=warnings,
        )

    # ── 写操作（decisions/0008）────────────────────────────────────────
    # 路由来自 Emby 自带的 API 规范：/emby/openapi.json，
    # 写接口分别是 POST /Users/{uid}/Items/{id}/UserData、
    # POST /Users/{uid}/PlayedItems/{id}（+ /Delete）、
    # POST /Users/{uid}/FavoriteItems/{id}（+ /Delete）。

    # ── 管理端：列出服务器上的账号（decisions/0011，给页面分配绑定时用） ──

    async def list_server_users(self) -> list[dict]:
        """Emby 服务器上的所有账号。用管理员的 api_key 拉清单，返回 id + 姓名。"""
        st = self.st
        if not (st.emby_url and st.emby_key):
            return []
        try:
            async with make_client(st) as client:
                resp = await get_retry(
                    client, f"{st.emby_url}/Users", params={"api_key": st.emby_key}
                )
                resp.raise_for_status()
                rows = resp.json()
        except Exception:  # noqa: BLE001 - 管理页面读不到清单就显示空，别报错整页
            return []
        if not isinstance(rows, list):
            return []
        return [
            {"id": u.get("Id") or "", "name": u.get("Name") or ""}
            for u in rows
            if isinstance(u, dict) and u.get("Id")
        ]

    async def get_user_data(self, item_id: str) -> dict:
        """读条目当前状态：播放位置、是否已看、是否收藏。预览与写后核对都用它。"""
        st = self.st
        user_id = self.user_id("emby", st.emby_user)
        if not (st.emby_url and st.emby_key and user_id):
            raise WriteError("未配置 EMBY_URL / EMBY_API_KEY / EMBY_USER_ID")
        try:
            async with make_client(st) as client:
                resp = await get_retry(
                    client,
                    f"{st.emby_url}/Users/{user_id}/Items/{item_id}",
                    params={"api_key": st.emby_key},
                )
                resp.raise_for_status()
                item = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise WriteError(f"读不到条目 {item_id}：{type(exc).__name__}: {exc}") from exc

        ud = item.get("UserData")
        if not isinstance(ud, dict):
            # 拿不到用户状态就报错，**不能当成 0 秒**（decisions/0003 的老规矩）。
            # 预览里报「现在是 0 秒」会让人以为进度被清空了。
            raise WriteError(f"服务端没返回这条的用户状态，无法确认当前值：{item_id}")
        return {
            "id": item_id,
            "name": item.get("Name"),
            "type": item.get("Type"),
            "runtime_sec": (item.get("RunTimeTicks") or 0) / TICKS,
            "position_sec": (ud.get("PlaybackPositionTicks") or 0) / TICKS,
            "played": bool(ud.get("Played")),
            "favorite": bool(ud.get("IsFavorite")),
        }

    async def set_progress(
        self, item_id: str, position_sec: float, watched: bool | None = None
    ) -> None:
        """把播放位置设成绝对值。重复执行结果一样，所以可以安全重试。"""
        st = self.st
        user_id = self.user_id("emby", st.emby_user)
        body: dict = {"PlaybackPositionTicks": int(round(position_sec * TICKS))}
        if watched is not None:
            body["Played"] = bool(watched)
        try:
            async with make_client(st) as client:
                resp = await client.post(
                    f"{st.emby_url}/Users/{user_id}/Items/{item_id}/UserData",
                    params={"api_key": st.emby_key},
                    json=body,
                )
                resp.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            raise WriteError(f"写播放位置失败：{type(exc).__name__}: {exc}") from exc

    async def set_watched(self, item_id: str, watched: bool) -> None:
        """标记已看 / 未看。用 Emby 专用的 PlayedItems 路由，能同时处理播放日期。"""
        st = self.st
        suffix = "" if watched else "/Delete"
        url = f"{st.emby_url}/Users/{self.user_id('emby', st.emby_user)}/PlayedItems/{item_id}{suffix}"
        try:
            async with make_client(st) as client:
                resp = await client.post(url, params={"api_key": st.emby_key})
                resp.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            raise WriteError(f"标记已看失败：{type(exc).__name__}: {exc}") from exc

    async def set_favorite(self, item_id: str, favorite: bool) -> None:
        """收藏 / 取消收藏。"""
        st = self.st
        suffix = "" if favorite else "/Delete"
        url = f"{st.emby_url}/Users/{self.user_id('emby', st.emby_user)}/FavoriteItems/{item_id}{suffix}"
        try:
            async with make_client(st) as client:
                resp = await client.post(url, params={"api_key": st.emby_key})
                resp.raise_for_status()
        except Exception as exc:  # noqa: BLE001
            raise WriteError(f"改收藏失败：{type(exc).__name__}: {exc}") from exc


# ── 代登录（decisions/0012）：成员的一次密码换一枚自己的 AccessToken ──
# 实测事实（recon 2026-10-22）：
# - 登录端点 POST /Users/AuthenticateByName，body `{"Username","Pw"}`，
#   **必须带 X-Emby-Authorization 头**（openapi 列为 required）。
# - 返回 AuthenticationResult：User.Id + AccessToken + ServerId。
#   管理员的 api_key 换不出别人的 token（/Users/{Id}/Authenticate 需要本人密码）。
# - 验 token：GET /Users/{user_id} 带 `api_key=<用户token>` → 200=活着，401=失效。

_AUTH_USER_AGENT_HEADER = (
    'MediaBrowser Client="SevenDeck", Device="deck", DeviceId="seven-deck-sso", Version="1.0"'
)


async def authenticate(st: object, username: str, password: str) -> dict:
    """替成员登录。参数 `st` 用 EmbyAdapter 的 st：只吃 EMBY_URL。（模块级纯函数便于测试。）"""
    url = getattr(st, "emby_url", "")
    if not url:
        raise WriteError("未配置 EMBY_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(
                f"{url}/Users/AuthenticateByName",
                headers={"X-Emby-Authorization": _AUTH_USER_AGENT_HEADER},
                json={"Username": username, "Pw": password},
            )
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Emby：{type(exc).__name__}: {exc}") from exc
    if resp.status_code == 401:
        raise AuthError("Emby 用户名或密码不对")
    if resp.status_code != 200:
        raise WriteError(f"Emby 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("Emby 登录响应不是 JSON") from exc
    user = data.get("User") or {}
    token = data.get("AccessToken") or ""
    if not token or not user.get("Id"):
        raise WriteError("Emby 登录响应里没有令牌")
    server_id = (
        data.get("ServerId")
        or (data.get("SessionInfo") or {}).get("ServerId")
        or user.get("ServerId")
        or ""
    )
    return {"token": token, "user_id": str(user["Id"]), "server_id": str(server_id)}


async def check_token(st: object, token: str, user_id: str) -> bool:
    """用户 token 还活着吗。网络异常上抛，让调用方按「未知」处理。"""
    url = getattr(st, "emby_url", "")
    if not (url and token and user_id):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{url}/Users/{user_id}",
            params={"api_key": token},
            headers={"X-Emby-Authorization": _AUTH_USER_AGENT_HEADER},
        )
    return resp.status_code == 200


async def get_server_id(st: object) -> str:
    """站点 id（servercredentials3 里的 Server.Id 用）。登录响应里通常已带；
    管理员密钥播种没有登录响应，这里补一刀（GET /System/Info 管理员 200）。"""
    url = getattr(st, "emby_url", "")
    key = getattr(st, "emby_key", "")
    if not (url and key):
        return ""
    try:
        async with make_client(st) as client:
            resp = await client.get(f"{url}/System/Info", params={"api_key": key})
            if resp.status_code == 200:
                return str(resp.json().get("Id") or "")
    except Exception:  # noqa: BLE001 - 拿不到就空着，下次再补
        return ""
    return ""


# ── 页面内播放器（decisions/0039）────────────────────────────────────

async def audio_item(item_id: str, user_id: str = "") -> dict | None:
    """一首音乐的可播信息（decisions/0039）。

    实测（这版 Emby）：
    - `/Audio/{id}/stream.flac` 与 `/universal` 都要过 ffmpeg，偶发
      "Error starting ffmpeg" 500（Range 探测里 6 次挂 3 次），不可用；
    - `/Items/{id}/Download` 是**原文件静态端点**，Range 实测 6/6 稳定
      206，还能拖进度条——音质与库内文件一致。

    `api_key` 只出现在 deck→Emby 的内网一跳（query 里），浏览器永远
    只见 deck 自己的地址。进度不写回：Emby 对音乐的进度本来就是恒 0
    （recon/emby.md 坑 5），继续卡也不给音乐出秒级进度，两边口径一致。
    """
    st = _settings()
    # 播放身份必须和列表/专辑接口同源：优先当前成员映射，其次家庭默认库
    # （评审 P2-2）。只按成员绑定、没配 EMBY_USER_ID 的部署也能播。
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return None
    headers = {"X-Emby-Token": st.emby_key}
    async with make_client(st) as client:
        r = await get_retry(
            client,
            f"{st.emby_url}/Users/{uid}/Items",
            headers=headers,
            params={"Ids": item_id, "Fields": "MediaSources"},
        )
        if r.status_code != 200:
            return None
        items = (r.json() or {}).get("Items") or []
        if not items:
            return None
        dur = (items[0].get("RunTimeTicks") or 0) / TICKS
        # 见上面的实测：原文件端点，Range 稳定，不走 ffmpeg
        url = f"{st.emby_url}/Items/{item_id}/Download?api_key={st.emby_key}"
    return {
        "tracks": [{"index": 1, "dur": round(dur, 1) if dur else None, "arr": 0.0, "url": url}],
        "total": round(dur, 1) if dur else None,
        "current_sec": None,
        "can_sync": False,
        "auth": {},  # 静态端点：query 带 key 即可（带转码头反而进 ffmpeg 路径）
    }


# ── 一句话点歌（decisions/0041）────────────────────────────────────

async def music_search(query: str, limit: int = 12, user_id: str = "") -> list[dict[str, Any]]:
    """在 Emby 歌库里搜一条话：先按歌名/演唱者/专辑全文搜，空了再按歌手搜。

    返回内部统一格式（字段名不出适配器）：`ref` 是条目 id（配合
    /api/player/emby/{ref} 取流），`sub` 给播放条的第二行。
    """
    q = str(query or "").strip()
    if not q or limit <= 0:
        return []
    st = _settings()
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return []
    headers = {"X-Emby-Token": st.emby_key}

    def song(it: dict) -> dict[str, Any]:
        artists = it.get("Artists") or []
        sub = " · ".join(x for x in [(it.get("Album") or ""), artists[0] if artists else ""] if x)
        dur = (it.get("RunTimeTicks") or 0) / TICKS
        return {
            "src": "emby",
            "ref": str(it.get("Id")),
            "title": str(it.get("Name") or ""),
            "sub": sub or "Emby 音乐",
            "dur": round(dur, 1) if dur else None,
        }

    def _hit(s: dict, q: str) -> int:
        """词面校验：Emby 的全文搜太宽（目录名/路径都能命中），要在这一
        层把假阳性拦掉。返回相关度（0 = 不沾边）。"""
        ql = q.casefold()
        t = s["title"].casefold().replace('"', "").replace("'", "")
        fields = " ".join([s["title"], s["sub"]]).casefold().replace('"', "").replace("'", "")
        if t == ql:
            return 100
        if t.startswith(ql):
            return 80
        if ql in t:
            return 60
        if ql in fields:
            return 40
        return 0

    def _rank(songs: list[dict[str, Any]], q: str) -> list[dict[str, Any]]:
        scored = [(s, _hit(s, q)) for s in songs]
        hits = [(s, sc) for s, sc in scored if sc > 0]
        if not hits:
            return []
        hits.sort(key=lambda x: (-x[1], x[0]["title"]))
        return [s for s, _ in hits]

    async with make_client(st) as client:
        # 注意（实测这版 Emby）：/Users/{uid}/Items 无论什么条件都只回
        # 一批 CollectionFolder（电影片/记录片…），条件根本不生效；
        # 真正能搜歌的是 /Items + UserId + Recursive=true。
        r = await get_retry(
            client,
            f"{st.emby_url}/Items",
            headers=headers,
            params={
                "UserId": uid,
                "Recursive": "true",
                "IncludeItemTypes": "Audio",
                "searchTerm": q,
                "Limit": limit * 5,
            },
        )
        if r.status_code == 200:
            items = (r.json() or {}).get("Items") or []
            songs = _rank(
                [s for s in (song(it) for it in items) if s["ref"] and s["title"]], q
            )
            if songs:
                return songs[:limit]
        # 词面校验后没有真命中：按歌手来找（「听周杰伦」那类说法）
        ar = await get_retry(
            client,
            f"{st.emby_url}/Artists",
            headers=headers,
            params={"searchTerm": q, "Limit": 3},
        )
        if ar.status_code == 200:
            artists = (ar.json() or {}).get("Items") or []
            if artists:
                aid = str(artists[0].get("Id") or "")
                if aid:
                    by = await get_retry(
                        client,
                        f"{st.emby_url}/Items",
                        headers=headers,
                        params={
                            "UserId": uid,
                            "Recursive": "true",
                            "IncludeItemTypes": "Audio",
                            "ArtistIds": aid,
                            "SortBy": "SortName",
                            "Limit": limit,
                        },
                    )
                    if by.status_code == 200:
                        rows = (by.json() or {}).get("Items") or []
                        songs = [
                            s for s in (song(it) for it in rows) if s["ref"] and s["title"]
                        ]
                        if songs:
                            aname = str(artists[0].get("Name") or "")
                            first = songs[0]
                            if aname and aname not in first["sub"]:
                                first["sub"] = " · ".join(x for x in [first["sub"], aname] if x)
                        return songs[:limit]
    return []


async def music_lyrics(item_id: str, user_id: str = "") -> dict[str, Any] | None:
    """歌词（decisions/0042）：音频文件 FLAC 里内嵌的 LRC 字幕轨。

    实测这版 Emby：
    - 音源里带 Subtitle 流（Codec=lrc 带时间轴、text 纯文本）；
    - `/Audio/{id}/lyrics` 会走 ffmpeg 然后 500（recon/emby.md 坑），
      能干活的是通用字幕流端点 `/Videos/{id}/{ms}/Subtitles/{idx}/Stream.lrc`。

    没有内嵌歌词（没有 Subtitle 流）返回 None，页面不显示歌词区。
    """
    st = _settings()
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return None
    headers = {"X-Emby-Token": st.emby_key}
    async with make_client(st) as client:
        r = await get_retry(
            client,
            f"{st.emby_url}/Users/{uid}/Items",
            headers=headers,
            params={"Ids": str(item_id), "Fields": "MediaSources"},
        )
        if r.status_code != 200:
            return None
        it = ((r.json() or {}).get("Items") or [{}])[0]
        src = (it.get("MediaSources") or [{}])[0]
        mid = str(src.get("Id") or "")
        if not mid:
            return None
        sub = next(
            (
                s
                for s in src.get("MediaStreams") or []
                if s.get("Type") == "Subtitle" and s.get("Codec") == "lrc"
            ),
            None,
        )
        if sub is None or sub.get("Index") is None:
            return None
        lr = await get_retry(
            client,
            f"{st.emby_url}/Videos/{item_id}/{mid}/Subtitles/{sub['Index']}/Stream.lrc",
            headers=headers,
        )
        if lr.status_code != 200:
            return None
        text = (lr.text or "").replace("﻿", "").strip()
        if not text:
            return None
        return {"lrc": text}


# ── 音乐库浏览（decisions/0072）──────────────────────────────────────
#
# 与 music_search 同一层：只回内部统一字段（ref/title/sub/image/year），
# 上游字段名与地址不出适配器；封面走 `emby_public`（0005：输出用公网地址）。

def _music_image(item: dict, base: str, size: int = 400) -> str:
    tag = (item.get("ImageTags") or {}).get("Primary")
    url = f"{base}/Items/{item.get('Id')}/Images/Primary?maxHeight={size}"
    if tag:
        url += f"&tag={tag}"
    return url


def _album_row(item: dict, base: str) -> dict[str, Any]:
    artists = item.get("AlbumArtists") or []
    name = str(item.get("Name") or "未命名专辑")
    artist = ""
    if artists:
        artist = str(artists[0].get("Name") or "")
    elif item.get("AlbumArtist"):
        artist = str(item.get("AlbumArtist") or "")
    year = item.get("ProductionYear")
    bits = [x for x in [artist, str(year) if year else ""] if x]
    return {
        "ref": str(item.get("Id") or ""),
        "title": name,
        "sub": " · ".join(bits) or "未知艺人",
        "year": year,
        "image": _music_image(item, base),
        "count": item.get("ChildCount"),
    }


async def music_albums(limit: int = 120, start: int = 0, sort: str = "SortName", user_id: str = "") -> list[dict[str, Any]]:
    """专辑列表。排序：SortName（专辑名）/ DateCreated（最近添加）/ ProductionYear。"""
    st = _settings()
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return []
    headers = {"X-Emby-Token": st.emby_key}
    async with make_client(st) as client:
        r = await get_retry(
            client,
            f"{st.emby_url}/Items",
            headers=headers,
            params={
                "UserId": uid,
                "Recursive": "true",
                "IncludeItemTypes": "MusicAlbum",
                "SortBy": sort,
                "SortOrder": "Descending" if sort == "DateCreated" else "Ascending",
                "StartIndex": max(0, start),
                "Limit": max(1, min(limit, 300)),
                "Fields": "ProductionYear,AlbumArtist,AlbumArtists,ChildCount,ImageTags",
            },
        )
        if r.status_code != 200:
            return []
        return [_album_row(it, st.emby_public) for it in (r.json() or {}).get("Items") or []]


async def music_artists(limit: int = 120, user_id: str = "") -> list[dict[str, Any]]:
    st = _settings()
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return []
    headers = {"X-Emby-Token": st.emby_key}
    async with make_client(st) as client:
        r = await get_retry(
            client,
            f"{st.emby_url}/Artists",
            headers=headers,
            params={
                "UserId": uid,
                "Recursive": "true",
                "SortBy": "SortName",
                "Limit": max(1, min(limit, 300)),
                "Fields": "ImageTags",
            },
        )
        if r.status_code != 200:
            return []
        rows = []
        for it in (r.json() or {}).get("Items") or []:
            rows.append({
                "ref": str(it.get("Id") or ""),
                "title": str(it.get("Name") or "未知艺人"),
                "sub": "艺人",
                "image": _music_image(it, st.emby_public),
            })
        return rows


async def music_album(album_id: str, user_id: str = "") -> dict[str, Any] | None:
    """一张专辑的曲目表（按碟号+轨号排序）。"""
    st = _settings()
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return None
    headers = {"X-Emby-Token": st.emby_key}
    async with make_client(st) as client:
        meta_r = await get_retry(
            client,
            f"{st.emby_url}/Items",
            headers=headers,
            params={
                "Ids": str(album_id),
                "Fields": "ProductionYear,AlbumArtist,AlbumArtists,ImageTags",
            },
        )
        if meta_r.status_code != 200:
            return None
        items = (meta_r.json() or {}).get("Items") or []
        if not items:
            return None
        album = _album_row(items[0], st.emby_public)

        r = await get_retry(
            client,
            f"{st.emby_url}/Items",
            headers=headers,
            params={
                "UserId": uid,
                "ParentId": str(album_id),
                "Recursive": "true",
                "IncludeItemTypes": "Audio",
                "SortBy": "ParentIndexNumber,IndexNumber,SortName",
                "Fields": "RunTimeTicks,Artists,IndexNumber,ParentIndexNumber,ImageTags",
            },
        )
        if r.status_code != 200:
            return None
        tracks = []
        for it in (r.json() or {}).get("Items") or []:
            artists = it.get("Artists") or []
            dur = (it.get("RunTimeTicks") or 0) / TICKS
            tracks.append({
                "ref": str(it.get("Id") or ""),
                "title": str(it.get("Name") or "未命名"),
                "artist": str(artists[0]) if artists else album["sub"],
                "dur": round(dur, 1) if dur else None,
                "no": it.get("IndexNumber"),
                "disc": it.get("ParentIndexNumber"),
                "image": _music_image(it, st.emby_public, 120),
            })
        album["tracks"] = tracks
        album["count"] = len(tracks)
        return album


async def music_artist_albums(artist_id: str, limit: int = 120, user_id: str = "") -> list[dict[str, Any]]:
    """某个艺人的专辑（按发行年倒序不好用，这里按专辑名）。"""
    st = _settings()
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return []
    headers = {"X-Emby-Token": st.emby_key}
    async with make_client(st) as client:
        r = await get_retry(
            client,
            f"{st.emby_url}/Items",
            headers=headers,
            params={
                "UserId": uid,
                "Recursive": "true",
                "IncludeItemTypes": "MusicAlbum",
                "AlbumArtistIds": str(artist_id),
                "SortBy": "ProductionYear,SortName",
                "SortOrder": "Descending",
                "Limit": max(1, min(limit, 300)),
                "Fields": "ProductionYear,AlbumArtist,AlbumArtists,ChildCount,ImageTags",
            },
        )
        if r.status_code != 200:
            return []
        return [_album_row(it, st.emby_public) for it in (r.json() or {}).get("Items") or []]


# ── 歌单文件 → Emby 条目（decisions/0073）──────────────────────────
#
# 歌单是磁盘上的 .m3u8，里面是相对路径；播放要的是 Emby 条目 id。
# 这里建一份「路径 → 条目」的索引并缓存（默认 15 分钟）：Emby 的 Path 与
# deck 容器的挂载点前缀不同，所以匹配用「末两段（专辑/文件名）」兜底。

_PATH_INDEX: dict[str, Any] = {"at": 0.0, "full": {}, "tail": {}, "name": {}}


def _np(p: Any) -> str:
    return str(p or "").replace("\\", "/").casefold()


async def music_path_index(ttl: int = 900) -> dict[str, Any]:
    import time as _time

    now = _time.time()
    if _PATH_INDEX["at"] and now - _PATH_INDEX["at"] < ttl:
        return _PATH_INDEX
    st = _settings()
    if not (st.emby_url and st.emby_key and st.emby_user):
        return _PATH_INDEX
    headers = {"X-Emby-Token": st.emby_key}
    full: dict[str, Any] = {}
    tail: dict[str, Any] = {}
    name: dict[str, Any] = {}
    async with make_client(st) as client:
        start = 0
        while True:
            r = await get_retry(
                client,
                f"{st.emby_url}/Items",
                headers=headers,
                params={
                    "UserId": st.emby_user,
                    "Recursive": "true",
                    "IncludeItemTypes": "Audio",
                    "StartIndex": start,
                    "Limit": 2000,
                    "Fields": "Path,RunTimeTicks,Artists,Album,ImageTags",
                },
            )
            if r.status_code != 200:
                break
            rows = (r.json() or {}).get("Items") or []
            if not rows:
                break
            for it in rows:
                artists = it.get("Artists") or []
                dur = (it.get("RunTimeTicks") or 0) / TICKS
                row = {
                    "ref": str(it.get("Id") or ""),
                    "title": str(it.get("Name") or "未命名"),
                    "sub": " · ".join(
                        x for x in [it.get("Album") or "", artists[0] if artists else ""] if x
                    ),
                    "dur": round(dur, 1) if dur else None,
                    "image": _music_image(it, st.emby_public, 120),
                }
                p = _np(it.get("Path"))
                if not p or not row["ref"]:
                    continue
                full.setdefault(p, row)
                parts = p.split("/")
                if len(parts) >= 2:
                    tail.setdefault("/".join(parts[-2:]), row)
                name.setdefault(parts[-1], row)
            start += len(rows)
            if len(rows) < 2000:
                break
    _PATH_INDEX.update({"at": now, "full": full, "tail": tail, "name": name})
    return _PATH_INDEX


async def music_resolve_files(paths: list[str]) -> list[dict[str, Any]]:
    """把歌单里的文件路径换算成可播条目；对不上的直接跳过（不猜）。"""
    idx = await music_path_index()
    out: list[dict[str, Any]] = []
    for raw in paths:
        p = _np(raw)
        row = idx["full"].get(p)
        if row is None:
            parts = p.split("/")
            if len(parts) >= 2:
                row = idx["tail"].get("/".join(parts[-2:]))
        if row is None:
            row = idx["name"].get(p.split("/")[-1])
        if row is not None:
            out.append(dict(row))
    return out


async def music_user(user_id: str = "") -> dict[str, Any] | None:
    """取某个 Emby 账号的公开信息（名字/头像），给音乐页显示「现在是谁的库」。"""
    st = _settings()
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return None
    headers = {"X-Emby-Token": st.emby_key}
    async with make_client(st) as client:
        r = await get_retry(client, f"{st.emby_url}/Users/{uid}", headers=headers)
        if r.status_code != 200:
            return None
        it = r.json() or {}
        tag = (it.get("ImageTags") or {}).get("Primary")
        image = f"{st.emby_public}/Users/{uid}/Images/Primary?maxHeight=120"
        if tag:
            image += f"&tag={tag}"
        return {"id": str(it.get("Id") or uid), "name": str(it.get("Name") or ""), "image": image}


async def music_recent(user_id: str = "", limit: int = 50) -> list[dict[str, Any]]:
    """这个人最近在 Emby 里听过的歌（跨设备，来自 Emby 的 UserData）。

    与 deck 本地 `plays.log`（0043）不是一回事：本地账只记「这个浏览器放过什么」，
    这里记的是「这个 Emby 账号在手机/电视/网页上听过什么」。
    """
    st = _settings()
    uid = user_id or st.emby_user
    if not (st.emby_url and st.emby_key and uid):
        return []
    headers = {"X-Emby-Token": st.emby_key}
    async with make_client(st) as client:
        r = await get_retry(
            client,
            f"{st.emby_url}/Items",
            headers=headers,
            params={
                "UserId": uid,
                "Recursive": "true",
                "IncludeItemTypes": "Audio",
                "Filters": "IsPlayed",
                "SortBy": "DatePlayed",
                "SortOrder": "Descending",
                "Limit": max(1, min(limit, 200)),
                "Fields": "RunTimeTicks,Artists,Album,ImageTags",
            },
        )
        if r.status_code != 200:
            return []
        out = []
        for it in (r.json() or {}).get("Items") or []:
            artists = it.get("Artists") or []
            dur = (it.get("RunTimeTicks") or 0) / TICKS
            out.append({
                "ref": str(it.get("Id") or ""),
                "title": str(it.get("Name") or "未命名"),
                "sub": " · ".join(x for x in [it.get("Album") or "", artists[0] if artists else ""] if x),
                "dur": round(dur, 1) if dur else None,
                "image": _music_image(it, st.emby_public, 120),
            })
        return out
