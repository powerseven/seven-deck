"""首页「正在进行的」（decisions/0045）——AI 驾驶舱里唯一保留的静区。

用户此刻挂起的事（挂起 > 刚动过 > 常用），来源三份真账：

1. `resume.json`（0044 快照）：页内播过、还没听完的条目——页内可 ▶；
2. 服务的继续正账（snapshot.resume）：Emby 影视/ABS 有声书上次停的位置
   ——页外直达（deep_link）；
3. qBittorrent：在下的任务（挂在队列里等的那些）。

两份账里同一条目只留一行，互相补字段（快照有封面/直达，快账有进度）。
任何一份挂了/空了都不影响另外两份——隔块空着，页面不能倒（硬规则 3）。
"""

from __future__ import annotations

import logging
from typing import Any

from .adapters import qbittorrent
from .snapshot import get_snapshot
from . import resumes

log = logging.getLogger(__name__)

_KIND_TAG = {"video": "影视", "audio": "有声书", "book": "电子书"}


def _key(src: str, ref: str, ep: str) -> tuple[str, str, str]:
    return (str(src), str(ref), str(ep))


async def now_items(binding: dict[str, str] | None = None, limit: int = 6) -> list[dict[str, Any]]:
    """把三份账合成一行卡。字段：kind/src/ref/ep/title/sub/pos/dur/deep_link/image_url/progress/dl/tag。"""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    # 1) 页内播放快照：pos>0 才是有挂起的位置；按最近动过的排
    for row in resumes._rows():
        try:
            if float(row.get("pos") or 0) <= 0:
                continue
        except (TypeError, ValueError):
            continue
        k = _key(row.get("src", ""), row.get("ref", ""), row.get("ep", ""))
        if k in seen:
            continue
        seen.add(k)
        out.append({
            "kind": "audio", "src": k[0], "ref": k[1], "ep": k[2],
            "title": str(row.get("title") or ""), "sub": str(row.get("sub") or ""),
            "pos": float(row.get("pos") or 0), "dur": float(row.get("dur") or 0),
            "tag": "页内",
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
            hit = next((c for c in out if _key(c["src"], c["ref"], c["ep"]) == k), None)
            if hit:  # 同一条：快照的封面/直达/更靠后的进度补进来
                hit["image_url"] = r.get("image_url") or ""
                hit["deep_link"] = r.get("deep_link") or ""
                if pos > (hit.get("pos") or 0):
                    hit["pos"] = pos
                hit["dur"] = float(r.get("duration_sec") or hit.get("dur") or 0)
                continue
            if len(out) >= limit:
                continue
            seen.add(k)
            out.append({
                "kind": r.get("kind") or "video", "src": r.get("source") or "", "ref": ref, "ep": ep,
                "title": r.get("title") or "", "sub": r.get("subtitle") or "",
                "pos": pos, "dur": float(r.get("duration_sec") or 0),
                "deep_link": r.get("deep_link") or "", "image_url": r.get("image_url") or "",
                "tag": _KIND_TAG.get(r.get("kind") or "", "内容"),
            })
    except Exception as exc:  # noqa: BLE001 - 快照挂了还有页内那条
        log.warning("正在进行的：续播快账读不出来（这一块空着）：%s", exc)

    # 2.5) 页内能播的排前面有底气：拆走，user 看「正在进行的」第一位应该是「接着听」
    page = [c for c in out if c.get("deep_link") is None and c.get("kind") == "audio"]
    rest = [c for c in out if c not in page]
    out = page + rest

    # 3) 在下的任务：只取活的、按速度排防只撤多个
    try:
        for t in await qbittorrent.downloading(limit=3):
            if len(out) >= limit * 2:
                break
            out.append({
                "kind": "download", "title": t["name"], "sub": "下载中",
                "pos": float(t["progress"]), "progress": t["progress"],
                "tag": "下载",
            })
    except Exception as exc:  # noqa: BLE001
        log.warning("正在进行的：qBittorrent 在下的任务拿不到（这一块空着）：%s", exc)

    return out[:max(1, limit)]
