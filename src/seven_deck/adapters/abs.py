from __future__ import annotations

import asyncio
import time

from ..models import AdapterResult, ResumeItem, SearchHit, Signal
from .base import Adapter, SearchError, get_retry, make_client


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
        raw_extra={"libraryItemId": item_id, "mediaItemType": progress.get("mediaItemType")},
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
    return SearchHit(
        source="abs",
        kind="audio",
        title=title,
        subtitle=subtitle,
        deep_link=f"{base}/audiobookshelf/item/{item_id}",
        year=year if isinstance(year, int) else None,
        id=str(item_id),
        image_url=f"{base}/api/items/{item_id}/cover?width=300",  # 实测免鉴权 200
    )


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
                            text="没有停在半途的有声书",
                            evidence="mediaProgress 过滤后为空",
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            return self.down(f"{type(exc).__name__}: {exc}")

        return AdapterResult(
            name=self.name, ok=True, items=items, signals=signals, in_progress=len(deduped)
        )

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
    token = data.get("token") or data.get("accessToken") or ""
    user = data.get("user") or {}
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
