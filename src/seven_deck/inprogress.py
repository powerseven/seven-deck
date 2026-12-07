"""首页「正在进行的」（decisions/0045）——AI 驾驶舱里唯一保留的静区。

2026-11-03 改版：从「三个来源两张账」扩成**五条泳道**（book/course/podcast/video/music），
tab 用的就是 `lens` 字段。每条泳道独立取数、独立失败：

1. `resume.json`（0044 快照）：页内播过、还没听完的条目——页内可 ▶；
2. 服务的继续正账（snapshot.resume）：Emby 影视/ABS 有声书/播客上次停的位置
   ——页外直达（deep_link）；
3. 读者（seven-reader）的在读：把浏览器 cookie 原样转过去，reader 认 CW 会话；
4. qBittorrent：在下的任务（挂在队列里等的那些）。

同一条目只留一行，互相补字段。任何一份挂了/空了都不影响别的——隔块空着，页面不能倒（硬规则 3）。
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import logging
import time
from typing import Any

import httpx

from . import netutil, resumes
from .adapters import qbittorrent
from .adapters.base import make_client
from .config import settings
from .snapshot import binding_key, get_snapshot

log = logging.getLogger(__name__)

#: 「正在进行」的短缓存窗口（decisions/0086）。10～15 秒是用户定的区间：
#: 足够让一次刷新里的 /api/deck 与重复 reload 共用同一份上游采集，
#: 又短到播放器暂停/写回后的 12 秒内一定能看到新状态（写路径另有 invalidate）。
NOW_CACHE_TTL_SECONDS = 12.0

#: 测试注入 fake clock 用；生产就是 monotonic。不要 patch 全局 time。
_now_clock = time.monotonic

#: key = binding 指纹 + uid + is_admin + cookie 哈希 + limit。
#: cookie 只以 sha256 进 key，原值不落日志、不进错误信息。
_now_cache: dict[str, dict[str, Any]] = {}

_KIND_TAG = {"video": "影视", "audio": "有声书", "book": "电子书"}

# 五条泳道的名字（前端 tab 直接用这些值；'' = 只归「全部」，下载走这条）
LANES = ("book", "course", "podcast", "video", "music")

# 每类最多摆几条（2026-11-03 用户定的口径）：看书 2 / 听课 3 / 播客 3 / 视频 3 / 音乐 1，
# 「全部」按类拼接合计 ≤12。音乐只要最近一条——两条音乐并排没有意义，占位还压别的泳道。
LANE_CAPS = {"book": 2, "course": 3, "podcast": 3, "video": 3, "music": 1, "": 1}


def _lens_of(source: str, kind: str, media_type: str = "") -> tuple[str, str]:
    """(lens, tag)。ABS 靠 `mediaItemType` 分课与播客——两者在 ABS 里同属 book 类型，
    唯一可靠的区分就是播客集标记 `podcastEpisode`（abs.py:normalize 里同一个判据）。"""
    if source == "abs":
        if media_type == "podcastEpisode":
            return "podcast", "播客"
        return "course", "听课"
    if kind == "audio":
        return "music", "音乐"
    if kind == "video":
        return "video", "视频"
    return "", _KIND_TAG.get(kind, "内容")


def _key(src: str, ref: str, ep: str) -> tuple[str, str, str]:
    return (str(src), str(ref), str(ep))


def _portal_link(lens: str, item_id: str) -> str:
    """听课/播客深链：按 Settings 的显式公网地址拼，不写死域名（decisions/0093）。

    优先 `TING/POD_PUBLIC_URL`（或从 ABS_PUBLIC_URL 派生值）；都没配时退回
    ABS 自身的公网地址 + `/ting|/pod`（0005 的局域网回退口径），保证链接不丢。
    """
    base = (settings.pod_public if lens == "podcast" else settings.ting_public) or ""
    if not base:
        abs_base = (settings.abs_public or "").rstrip("/")
        base = (abs_base + ("/pod" if lens == "podcast" else "/ting")) if abs_base else ""
    base = base.rstrip("/")
    if not base:
        return ""
    suffix = "/#/show/" if lens == "podcast" else "/#/item/"
    return base + suffix + str(item_id)


def _reader_link(path: str, item_id: str) -> str:
    # 统一 origin 后拼固定路径：配置里误带 /reader/ 时不能产生
    # `/reader/reader/...`（decisions/0096）。
    base = settings.book_link_origin
    if not base:
        return ""
    return base + path + str(item_id)


async def _abs_now(binding: dict[str, str] | None, limit: int = 4) -> list[dict[str, Any]]:
    """ABS 的**多条**在途条目——「听课」「播客」两条泳道的主力。

    为什么绕开 snapshot.resume：那里每个来源只留 1 条（pick_latest），结果最新那条
    恰好是播客，「听课」就永远是空的（2026-11-03 用户报「听课那里没有状态」的根因）。
    这里直接读 `/api/users/{id}` 的 mediaProgress（唯一能读到真人进度的入口，与
    adapters/abs.py:run 同一个），按 mediaItemType 分成课与播客。

    book 类型的 mediaProgress 不带书名（实测 displayTitle 为空、只有 UUID），
    所以对非播客条目并发拉一次 /api/items/{id} 取标题，3s 超时、失败就退回短 id——
    宁可标题粗糙，也不能让「听课」整格空着。
    """
    from .config import settings as st

    if not (getattr(st, "abs_url", "") and getattr(st, "abs_key", "")):
        return []
    uid = (binding or {}).get("abs") or getattr(st, "abs_user", "")
    if not uid:
        return []
    api = st.abs_url.rstrip("/")
    base = (getattr(st, "abs_public", "") or api).rstrip("/")
    headers = {"Authorization": f"Bearer {st.abs_key}"}
    try:
        async with make_client(settings, timeout=httpx.Timeout(4.0, connect=1.5), follow_redirects=False) as client:
            r = await client.get(f"{api}/api/users/{uid}", headers=headers)
            if r.status_code != 200:
                return []
            raw = (r.json() or {}).get("mediaProgress") or []

            usable = [
                p for p in raw
                if not p.get("isFinished") and not p.get("hideFromContinueListening")
                and float(p.get("progress") or 0) > 0
            ]
            usable.sort(key=lambda p: p.get("lastUpdate") or 0, reverse=True)

            picked: list[dict[str, Any]] = []
            seen_item: set[str] = set()
            for p in usable:
                if len(picked) >= limit:
                    break
                iid = str(p.get("libraryItemId") or "")
                if not iid or iid in seen_item:   # 播客多集共用一本书，只留最近一集
                    continue
                seen_item.add(iid)
                picked.append(p)

            async def title_of(p: dict[str, Any]) -> str:
                if p.get("mediaItemType") == "podcastEpisode":
                    return p.get("displayTitle") or "未命名"
                try:
                    resp = await asyncio.wait_for(
                        client.get(f"{api}/api/items/{p.get('libraryItemId')}", headers=headers),
                        timeout=3.0)
                    if resp.status_code == 200:
                        return ((resp.json().get("media") or {}).get("metadata") or {}).get("title") or ""
                except Exception:  # noqa: BLE001 - 标题拿不到不算错
                    pass
                return ""

            titles = await asyncio.gather(*(title_of(p) for p in picked))

        out: list[dict[str, Any]] = []
        for p, title in zip(picked, titles):
            iid = str(p.get("libraryItemId") or "")
            mt = str(p.get("mediaItemType") or "")
            lens, tag = ("podcast", "播客") if mt == "podcastEpisode" else ("course", "听课")
            ep = str(p.get("episodeId") or "")
            out.append({
                "kind": "audio", "src": "abs", "ref": iid, "ep": ep,
                "title": title or p.get("displayTitle") or iid[:8],
                "sub": p.get("displaySubtitle") or ("播客" if lens == "podcast" else "课程"),
                "pos": float(p.get("currentTime") or 0), "dur": float(p.get("duration") or 0),
                "image_url": f"{base}/api/items/{iid}/cover?width=200",
                # 2026-11-05: 以前是 f"{base}/audiobookshelf/item/{iid}" —— base 是 ABS 的公网域名，
                # 于是「正在进行」里点听课/播客条目一律跳进 ABS 网页（用户实测报的）。
                # 两个门户都是 hash 路由（ting: #/item/<id>，pod: #/show/<id>），按 lens 分派。
                "deep_link": _portal_link(lens, iid),
                "tag": tag, "lens": lens,
                "last": p.get("lastUpdate"),
            })
        return out
    except Exception as exc:  # noqa: BLE001
        log.warning("正在进行的：ABS 多条进度读不出来（听课/播客两格空着）：%s", exc)
        return []


async def _reading_now(cookie: str, limit: int = 2) -> list[dict[str, Any]]:
    """「看书」这条泳道。reader 认 Calibre-Web 的会话 cookie，所以把浏览器的 cookie
    转过去（与 /api/reading 同一手法）。评审 H-3：deck_* 是可写凭据，转发前剥离。
    超时 1.2s，拿不到就空着。"""
    cookie = netutil.strip_deck_cookies(cookie)
    if not cookie:
        return []
    base = (settings.reader_url or "").rstrip("/")
    try:
        async with make_client(settings, timeout=httpx.Timeout(1.2, connect=0.6), follow_redirects=False) as client:
            r = await client.get(base + "/reader/api/home",
                                 headers={"cookie": cookie, "accept": "application/json"})
        if r.status_code != 200:
            return []
        data = r.json()
        if not data.get("authenticated"):
            return []
        out: list[dict[str, Any]] = []
        for b in (data.get("recent") or [])[:limit]:
            bid = b.get("id")
            if not bid:
                continue
            out.append({
                "kind": "book", "src": "reader", "ref": str(bid), "ep": "",
                "title": b.get("title") or "", "sub": b.get("author") or "电子书",
                "pos": float(b.get("percent") or 0), "dur": 100, "unit": "percent",
                "deep_link": _reader_link("/reader/read/", bid),
                "image_url": _reader_link("/reader/cover/", bid),
                "tag": "看书", "lens": "book",
            })
        return out
    except Exception as exc:  # noqa: BLE001 - 阅读器慢/挂都不能拖首页
        log.warning("正在进行的：阅读器在读拿不到（这一格空着）：%s", exc)
        return []


async def library_items(lane: str, offset: int = 0, limit: int = 24) -> dict[str, Any]:
    """「听课 / 播客」两栏列**全库**（2026-11-05 用户要求：不止在途，库里有的都要）。

    与 _abs_now 的区别：那个只在 mediaProgress 里找"听了一半的"，这个直接翻库。
    在途的置顶并带进度，其余按 updatedAt 倒序。
    """
    from .config import settings as st

    if not (getattr(st, "abs_url", "") and getattr(st, "abs_key", "")):
        return {"items": [], "total": 0}
    api = st.abs_url.rstrip("/")
    base = (getattr(st, "abs_public", "") or api).rstrip("/")
    headers = {"Authorization": f"Bearer {st.abs_key}"}
    want = "podcast" if lane == "podcast" else "book"
    try:
        async with make_client(settings, timeout=httpx.Timeout(8.0, connect=2.0), follow_redirects=False) as client:
            lr = await client.get(f"{api}/api/libraries", headers=headers)
            libs = [l for l in ((lr.json() or {}).get("libraries") or []) if l.get("mediaType") == want]
            rows: list[dict[str, Any]] = []
            for lib in libs:
                r = await client.get(
                    f"{api}/api/libraries/{lib['id']}/items?limit=500&sort=updatedAt&desc=1",
                    headers=headers)
                if r.status_code != 200:
                    continue
                for it in ((r.json() or {}).get("results") or []):
                    med = it.get("media") or {}
                    md = med.get("metadata") or {}
                    iid = str(it.get("id") or "")
                    if not iid:
                        continue
                    if lane == "podcast":
                        n_ep = int(med.get("numEpisodes") or 0)
                        rows.append({
                            "kind": "audio", "src": "abs", "ref": iid, "ep": "",
                            "title": md.get("title") or "未命名节目",
                            "sub": ("%d 集" % n_ep) if n_ep else "播客",
                            "ep_total": n_ep,
                            "pos": 0.0, "dur": 0.0,
                            "image_url": f"{base}/api/items/{iid}/cover?width=200",
                            # pod 门户是 hash 路由：#/show/<节目id> 才是节目页（2026-11-05 实测）
                            "deep_link": _portal_link("podcast", iid),
                            "tag": "播客", "lens": "podcast", "last": it.get("updatedAt"),
                        })
                    else:
                        rows.append({
                            "kind": "audio", "src": "abs", "ref": iid, "ep": "",
                            "title": md.get("title") or "未命名课程",
                            "sub": md.get("subtitle") or "课程",
                            "pos": 0.0, "dur": float(med.get("duration") or 0),
                            "image_url": f"{base}/api/items/{iid}/cover?width=200",
                            "deep_link": _portal_link("course", iid),
                            "tag": "听课", "lens": "course", "last": it.get("updatedAt"),
                        })
            # 在途的置顶 + 带进度
            if lane == "course" and rows:
                uid = getattr(st, "abs_user", "")
                if uid:
                    pr = await client.get(f"{api}/api/users/{uid}", headers=headers)
                    if pr.status_code == 200:
                        byref = {str(p.get("libraryItemId") or ""): p
                                 for p in ((pr.json() or {}).get("mediaProgress") or [])}
                        for row in rows:
                            p = byref.get(row["ref"])
                            if not p:
                                continue
                            prog = float(p.get("progress") or 0)
                            if prog > 0 and not p.get("isFinished"):
                                row["pos"] = float(p.get("currentTime") or 0)
                                row["dur"] = float(p.get("duration") or row["dur"])
                                row["last"] = p.get("lastUpdate") or row["last"]
                                row["sub"] = "上次听到 %d%%" % round(prog * 100)
            rows.sort(key=lambda x: (0 if x.get("pos") else 1, -(float(x.get("last") or 0))))
            total = len(rows)
            part = rows[offset:offset + limit]
            ep_sum = sum(int(r.get("ep_total") or 0) for r in rows) if lane == "podcast" else 0
            return {"items": part, "total": total, "ep_total": ep_sum, "offset": offset, "limit": limit,
                    "has_more": offset + len(part) < total}
    except Exception as exc:  # noqa: BLE001
        log.warning("全库列表读不出来（%s）：%s", lane, exc)
        return {"items": [], "total": 0}

async def now_items(
    binding: dict[str, str] | None = None, limit: int = 12, cookie: str = "",
    uid: str = "", is_admin: bool = True,
) -> list[dict[str, Any]]:
    """字段：kind/src/ref/ep/title/sub/pos/dur/deep_link/image_url/progress/dl/tag/lens/unit。"""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    music_taken = 0   # 音乐在**取数阶段**就只收 1 条（不只靠出口裁剪）

    # 1) 页内播放快照：pos>0 才是有挂起的位置；按最近动过的排
    # ⚠️ 这份快照（resume.json）**没有用户维度**，是 deck 全局单例：
    #    一个人播过的东西会出现在所有人的「正在进行」里。所以在没有 user 字段的
    #    记录上，只让管理员看（2026-11-03 用 family_test 实测到跨用户泄漏）。
    for row in resumes._rows():
        owner = str(row.get("user") or "")
        if owner:
            if uid and owner != uid:
                continue
        elif not is_admin:
            continue
        try:
            if float(row.get("pos") or 0) <= 0:
                continue
        except (TypeError, ValueError):
            continue
        k = _key(row.get("src", ""), row.get("ref", ""), row.get("ep", ""))
        if k in seen:
            continue
        seen.add(k)
        lens, tag = _lens_of(k[0], "audio", str(row.get("media_type") or ""))
        if lens == "music":            # 音乐只留最近一条，第二条在源头就不收
            if music_taken >= 1:
                continue
            music_taken += 1
        out.append({
            "kind": "audio", "src": k[0], "ref": k[1], "ep": k[2],
            "title": str(row.get("title") or ""), "sub": str(row.get("sub") or ""),
            "pos": float(row.get("pos") or 0), "dur": float(row.get("dur") or 0),
            "tag": tag if lens else "页内", "lens": lens,
        })

    # 2) 服务正账：Emby 影视/ABS 在停的位置；与页内条目撞 key 时补封面/直达/大进度
    try:
        payload = await get_snapshot(binding=binding)
        for r in payload.get("resume") or []:
            raw = r.get("raw_extra") or {}
            ref = ""
            ep = ""
            if r.get("source") == "abs":
                ref = str(raw.get("libraryItemId") or "")
                ep = str(raw.get("episodeId") or "")
            else:
                ref = str(raw.get("id") or r.get("item_id") or "")
            pos = float(r.get("position_sec") or 0)
            k = _key(r.get("source"), ref, ep)
            lens, tag = _lens_of(r.get("source") or "", r.get("kind") or "",
                                 str(raw.get("mediaItemType") or ""))
            hit = next((c for c in out if _key(c["src"], c["ref"], c["ep"]) == k), None)
            if hit:  # 同一条：快照的封面/直达/更靠后的进度补进来
                hit["image_url"] = r.get("image_url") or ""
                # 2026-11-05: 存档里的 deep_link 可能是旧规则产物（指向 ABS），按当前规则重算
                if (hit.get("src") or "") == "abs" and (hit.get("ref") or ""):
                    hit["deep_link"] = _portal_link(lens, hit["ref"])
                else:
                    hit["deep_link"] = r.get("deep_link") or ""
                hit["lens"] = lens or hit.get("lens") or ""
                hit["tag"] = tag
                if pos > (hit.get("pos") or 0):
                    hit["pos"] = pos
                hit["dur"] = float(r.get("duration_sec") or hit.get("dur") or 0)
                continue
            if lens == "music":        # 同上：源头限量，和 LANE_CAPS 形成双保险
                if music_taken >= 1:
                    continue
                music_taken += 1
            if len(out) >= limit:
                continue
            seen.add(k)
            out.append({
                "kind": r.get("kind") or "video", "src": r.get("source") or "", "ref": ref, "ep": ep,
                "title": r.get("title") or "", "sub": r.get("subtitle") or "",
                "pos": pos, "dur": float(r.get("duration_sec") or 0),
                "deep_link": (_portal_link(lens, ref) if (r.get("source") or "") == "abs" and ref else (r.get("deep_link") or "")),
                "image_url": r.get("image_url") or "",
                "tag": tag, "lens": lens,
            })
    except Exception as exc:  # noqa: BLE001 - 快照挂了还有页内那条
        log.warning("正在进行的：续播快账读不出来（这一块空着）：%s", exc)

    # 2.5) 页内能播的排前面有底气：拆走，user 看「正在进行的」第一位应该是「接着听」
    page = [c for c in out if c.get("deep_link") is None and c.get("kind") == "audio"]
    rest = [c for c in out if c not in page]
    out = page + rest

    # 2.6) 「听课」「播客」：ABS 的多条在途（snapshot.resume 每来源只留 1 条，撑不起两条泳道）
    for c in await _abs_now(binding, limit=6):   # 课 3 + 播客 3 才够两头都满
        k = _key(c["src"], c["ref"], c["ep"])
        if k in seen:
            # 已由 resume 带进来：只补 lens/tag，避免同一条出现两次
            for exist in out:
                if _key(exist["src"], exist["ref"], exist["ep"]) == k:
                    exist["lens"] = c["lens"]
                    exist["tag"] = c["tag"]
            continue
        seen.add(k)
        out.append(c)

    # 2.7) 「看书」车道：读者的在读（独立失败，不影响上面）
    if len(out) < limit:
        for c in await _reading_now(cookie, limit=2):
            k = _key(c["src"], c["ref"], c["ep"])
            if k in seen:
                continue
            seen.add(k)
            out.append(c)

    # 3) 在下的任务：只取活的、按速度排防只撤多个
    try:
        for t in await qbittorrent.downloading(limit=3):
            if len(out) >= limit * 2:
                break
            out.append({
                "kind": "download", "title": t["name"], "sub": "下载中",
                "pos": float(t["progress"]), "progress": t["progress"],
                "tag": "下载", "lens": "",
            })
    except Exception as exc:  # noqa: BLE001
        log.warning("正在进行的：qBittorrent 在下的任务拿不到（这一块空着）：%s", exc)

    # 按泳道配额裁剪：先保证每类不超过 LANE_CAPS，再兜一层总上限
    final: list[dict[str, Any]] = []
    taken: dict[str, int] = {}
    for x in out:
        lane = x.get("lens") or ""
        cap = LANE_CAPS.get(lane, 3)
        if taken.get(lane, 0) >= cap:
            continue
        taken[lane] = taken.get(lane, 0) + 1
        final.append(x)
    return final[:max(1, limit)]


def _now_cache_key(
    binding: dict[str, str] | None,
    uid: str,
    is_admin: bool,
    cookie: str,
    limit: int,
) -> str:
    cookie_hash = hashlib.sha256(cookie.encode("utf-8")).hexdigest() if cookie else ""
    return "|".join(
        (binding_key(binding), str(uid or ""), "1" if is_admin else "0", cookie_hash, str(int(limit)))
    )


async def _refresh_now_cache(key: str, entry: dict[str, Any], **kwargs: Any) -> None:
    """后台重算一份 stale 的缓存；失败保留旧值，只记 warning。"""
    try:
        rows = await now_items(**kwargs)
        entry["items"] = rows
    except Exception as exc:  # noqa: BLE001 - 上游失败不能把请求打 500
        log.warning("正在进行的：后台刷新失败，继续用上一次结果（%s）：%s", type(exc).__name__, exc)
    finally:
        entry["at"] = _now_clock()
        entry["refreshing"] = False
        entry["task"] = None


def _spawn_refresh(key: str, entry: dict[str, Any], **kwargs: Any) -> None:
    # pending>0 表示已经有 miss/force 的同步采集在排队或执行；此时再起后台任务
    # 会重复打上游，还可能和 force 的结果互相覆盖。
    if entry.get("refreshing") or entry.get("pending"):
        return
    entry["refreshing"] = True
    try:
        entry["task"] = asyncio.create_task(_refresh_now_cache(key, entry, **kwargs))
    except RuntimeError:  # 没有运行中的 loop（理论上不会走到）——退回同步语义
        entry["refreshing"] = False
        entry["task"] = None


async def now_items_cached(
    binding: dict[str, str] | None = None,
    limit: int = 12,
    cookie: str = "",
    uid: str = "",
    is_admin: bool = True,
    force: bool = False,
) -> list[dict[str, Any]]:
    """`now_items()` 的 12 秒 stale-while-revalidate 包装。

    - fresh：直接返回副本，不碰 ABS / 阅读器 / qBittorrent；
    - stale：立刻返回旧副本，同时 single-flight 后台刷新；
    - miss：同步采集（并发 miss 用 per-key lock 合并）；
    - force：绕过 fresh/stale，同步重算。
    """
    key = _now_cache_key(binding, uid, is_admin, cookie, limit)
    kwargs = {
        "binding": binding,
        "limit": limit,
        "cookie": cookie,
        "uid": uid,
        "is_admin": is_admin,
    }
    entry = _now_cache.get(key)
    now = _now_clock()

    # `at is None` = 从未成功采集（包括 miss 正在采集）。这种 entry 不能走
    # stale 分支，否则第二个并发请求会拿到空列表并再起一个上游采集。
    if entry is not None and not force and entry.get("at") is not None:
        age = now - entry["at"]
        if age < NOW_CACHE_TTL_SECONDS:
            return copy.deepcopy(entry["items"])
        # stale：先给用户旧值，再在后台刷新；同一 key 只跑一个刷新任务。
        _spawn_refresh(key, entry, **kwargs)
        return copy.deepcopy(entry["items"])

    if entry is None:
        entry = {
            "items": [],
            "at": None,
            "lock": asyncio.Lock(),
            "refreshing": False,
            "task": None,
            "pending": 0,
            "uid": str(uid or ""),
        }
        _now_cache[key] = entry

    # 在拿锁之前就登记 pending：这样并发 miss 会排队等同一次采集，
    # 同时把 stale 的 _spawn_refresh 挡在外面，避免 force 与后台刷新互相覆盖。
    entry["pending"] = int(entry.get("pending") or 0) + 1
    try:
        async with entry["lock"]:
            # 等后台刷新落地，避免 force 与 stale 刷新互相覆盖。
            task = entry.get("task")
            if task is not None:
                try:
                    await task
                except Exception:  # noqa: BLE001 - 后台任务自己已记日志
                    pass
            if (
                not force
                and entry.get("at") is not None
                and _now_clock() - entry["at"] < NOW_CACHE_TTL_SECONDS
            ):
                return copy.deepcopy(entry["items"])
            rows = await now_items(**kwargs)
            entry["items"] = rows
            entry["at"] = _now_clock()
            return copy.deepcopy(rows)
    finally:
        entry["pending"] = max(0, int(entry.get("pending") or 0) - 1)


def invalidate_now(uid: str | None = None) -> None:
    """写路径之后让 now 缓存立刻失效；uid=None 清全部。"""
    if uid is None:
        _now_cache.clear()
        return
    target = str(uid)
    for key in [k for k, v in _now_cache.items() if v.get("uid") == target]:
        _now_cache.pop(key, None)


def reset_now_cache() -> None:
    """测试用：清空缓存与计时器，不改变生产语义。"""
    _now_cache.clear()
