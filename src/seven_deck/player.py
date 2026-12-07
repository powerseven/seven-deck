"""页面内播放器（decisions/0039）。

分层很清楚：

- 「这个条目能怎么播」由适配器给（`adapters/abs.py` / `adapters/emby.py`
  的 `audio_item`，服务端协议字段不出适配器）；
- 这里只做胶水：登录门、把 `/api/player/...` 的请求转发成上游字节流
  （Range 原样搬）、把页面上报的进度交给适配器的 `save_progress`。

音频元素带 deck 会话 cookie 来取 `/api/player/...`，上游令牌永远不出
后端——这是「取数地址和输出地址分开」在播放上的样子。这句承诺由
`_public_item` 兜着：适配器返回的形状是给后端取流用的，出门前削一刀
（decisions/0050）。

不做过的东西也写在头上：不做删除、不做转码（上游给什么转什么）、
音乐进度不写回（Emby 本来就不给音乐记进度）。
"""

from __future__ import annotations

import re
from typing import Any

from starlette.background import BackgroundTask
from starlette.responses import Response, StreamingResponse

from .adapters import abs as abs_audio
from .adapters import emby as emby_audio
from .adapters.base import make_client
from .config import settings

_ONLY_ID = re.compile(r"^[A-Za-z0-9_-]{4,64}$")
_LRC_LINE = re.compile(r"^((?:\[\d+:\d+(?:\.\d+)?\])+)(.*)$")

# 从上游响应搬给浏览器的头；其余（server、date…）不搬
_COPY = {"content-type", "content-length", "content-range", "accept-ranges", "etag"}


def _clean(source: str, ref: str, episode_id: str = "") -> bool:
    """条目 id 只允许字母数字和横线——喂上上游前把关。"""
    return (
        source in ("abs", "emby")
        and bool(_ONLY_ID.match(ref or ""))
        and (not episode_id or bool(_ONLY_ID.match(episode_id)))
    )


#: 能交给浏览器的字段（decisions/0050）。**白名单，不是黑名单**：
#: 适配器以后多返回一个带密钥的字段，也不会跟着漏出去。
_TRACK_PUBLIC = ("index", "dur", "arr")
_ITEM_PUBLIC = ("total", "current_sec", "can_sync")


def _public_item(item: dict[str, Any]) -> dict[str, Any]:
    """把适配器给的可播信息削成「能出门」的形状。

    削掉的两样都是后端自己取流要用的，页面用不到：

    - `auth`：ABS 的管理员 Bearer 令牌（`ABS_API_KEY`）；
    - `tracks[].url`：上游**内网**地址，Emby 那条还把 `EMBY_API_KEY` 拼在 query 里。

    页面一律按 `/api/player/<src>/<ref>/<index>` 取流（deck 的 cookie 就是门），
    `stream()` 自己再问一次适配器，所以这里削字段不影响播放。
    """
    out: dict[str, Any] = {k: item[k] for k in _ITEM_PUBLIC if k in item}
    out["tracks"] = [
        {k: t[k] for k in _TRACK_PUBLIC if k in t}
        for t in (item.get("tracks") or [])
        if isinstance(t, dict)
    ]
    return out


def _emby_uid(user: dict[str, Any] | None) -> str:
    """播放身份与音乐列表同源：成员映射 → 家庭默认库（评审 P2-2）。"""
    from .services.music import music_effective_uid

    return music_effective_uid(user or {})


async def resolve(
    source: str, ref: str, episode_id: str = "", user: dict[str, Any] | None = None
) -> dict[str, Any]:
    """给前端-playlist：轨道表、起点、能不能记进度。

    出门前过一道 `_public_item`——适配器给的形状是**后端自己取流用的**，
    里面有上游地址和管理员令牌，不能原样交给浏览器（decisions/0050）。
    """
    if not _clean(source, ref, episode_id):
        return {"ok": False, "error": "来源或条目不对"}
    if source == "abs":
        item = await abs_audio.audio_item(ref, episode_id)
    else:
        item = await emby_audio.audio_item(ref, _emby_uid(user))
    if not item:
        return {"ok": False, "error": "这个条目没找到，或服务没配好"}
    out = _public_item(item)
    out["ok"] = True
    return out


async def stream(
    source: str, ref: str, index: int, range_header: str,
    user: dict[str, Any] | None = None,
) -> Response:
    """把上游音频字节流原样交给浏览器（Range 照搬，转码与否听上游的）。"""
    if not _clean(source, ref):
        return Response("来源或条目不对", status_code=400)
    if source == "abs":
        item = await abs_audio.audio_item(ref)
    else:
        item = await emby_audio.audio_item(ref, _emby_uid(user))
    track = next((t for t in (item or {}).get("tracks") or [] if t.get("index") == index), None)
    if not track or not track.get("url"):
        return Response("没有这一轨", status_code=404)

    up_headers = dict((item or {}).get("auth") or {})
    if range_header:
        up_headers["Range"] = range_header

    client = make_client(settings)
    try:
        req = client.build_request("GET", track["url"], headers=up_headers)
        up = await client.send(req, stream=True)
    except Exception:  # noqa: BLE001 - 上游抖动就这一首不可用，不拖垮页面
        await client.aclose()
        return Response("上游取流失败", status_code=502)

    out = {k: v for k, v in up.headers.items() if k.lower() in _COPY}
    if "content-type" not in out:
        out["content-type"] = "application/octet-stream"

    async def _teardown() -> None:
        await up.aclose()
        await client.aclose()

    return StreamingResponse(
        up.aiter_raw(),
        status_code=up.status_code,
        headers=out,
        background=BackgroundTask(_teardown),
    )


async def save(
    source: str, ref: str, position: float, duration: float, episode_id: str = ""
) -> dict[str, Any]:
    """页面上报进度；只信自己人（登录门在路由上）。"""
    if not _clean(source, ref, episode_id):
        return {"ok": False, "error": "来源或条目不对"}
    try:
        position = float(position)
        duration = float(duration or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "进度参数不对"}
    if position < 0 or duration < 0 or position > duration + 5.0:
        return {"ok": False, "error": "进度参数不对"}
    if source != "abs":
        return {"ok": True, "saved": False}  # Emby 音乐：Dispositions 本来就不记
    done = await abs_audio.save_progress(ref, position, duration, episode_id)
    if done:
        return {"ok": True, "saved": True}
    return {
        "ok": True,
        "saved": False,
        "note": "进度没写回：还差「继续卡用户」自己的播放密钥（ABS_ROOT_API_KEY）",
    }


def parse_lrc(raw: str) -> list[tuple[float, str]]:
    """把 LRC 文本拆成（秒, 一句）的列表，时间轴之外的标签行丢掉。

    多时间戳一行（`[00:01.0][00:30.5]同一句`）按多个起点展开。
    """
    lines: list[tuple[float, str]] = []
    for raw_line in (raw or "").splitlines():
        m = _LRC_LINE.match(raw_line.strip())
        if not m:
            continue
        tags, text = m.group(1), m.group(2).strip()
        for t in re.findall(r"\[(\d+):(\d+(?:\.\d+)?)\]", tags):
            lines.append((int(t[0]) * 60 + float(t[1]), text))
    lines.sort(key=lambda x: x[0])
    return lines


async def lyrics(
    source: str, ref: str, user: dict[str, Any] | None = None
) -> dict[str, Any]:
    """给前端歌词（decisions/0042）：以来自解析器拆好的（秒，一句）行。

    只有 Emby 歌有（FLAC 内嵌 LRC 轨）；ABS 是说话的，没有这东西。
    拿不到也如实说（没有/解析失败 → lines 空），页面就不显示歌词区。
    """
    if not _clean(source, ref):
        return {"ok": False, "error": "来源或条目不对", "lines": []}
    if source != "emby":
        return {"ok": True, "lines": []}
    g = await emby_audio.music_lyrics(ref, _emby_uid(user))
    if not g:
        return {"ok": True, "lines": []}
    return {"ok": True, "lines": parse_lrc(g.get("lrc") or "")}


async def spot_save(body: dict[str, Any]) -> dict[str, Any]:
    """把播放位置写进 deck 自己的续播快照（decisions/0044）。

    这里只记账，不碰外部（ABS 的写回走 save()，Emby 不写）。参数
    不对也会说话，别让页面白猜。
    """
    from . import resumes

    src = str(body.get("src") or "")
    ref = str(body.get("ref") or "")
    if not _clean(src, ref, str(body.get("ep") or "")):
        return {"ok": False, "error": "来源或条目不对"}
    try:
        pos = float(body.get("position") or 0)
        dur = float(body.get("duration") or 0)
    except (TypeError, ValueError):
        return {"ok": False, "error": "位置参数不对"}
    if pos < 0 or dur < 0 or pos > dur + 5.0:
        return {"ok": False, "error": "位置参数不对"}
    entry = resumes.upsert(
        src, ref, str(body.get("ep") or ""), pos, dur,
        title=str(body.get("title") or ""), sub=str(body.get("sub") or ""),
        done=bool(body.get("done")),
    )
    return {"ok": True, "saved": True, "pos": entry.get("pos")}


async def resume_top() -> dict[str, Any]:
    """页面进来时问一次：上一场播到哪了，能不能接。"""
    from . import resumes

    row = resumes.top()
    if not row:
        return {"ok": True, "item": None}
    return {"ok": True, "item": row}
