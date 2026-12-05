"""写工具的编排层（decisions/0008）。

三条规矩，缺一不可：

1. **先预览再执行**：所有写工具默认只回报「会变成什么样」，真的写要加 `apply=true`。
2. **写绝对值**：进度设成第几秒、已看设成 true/false、暂停设成 true/false——
   重复执行结果一样，不会像「往后加 10 分钟」那样越跑越歪。
3. **写完留痕**：每次真的写入都记一行到 SQLite `audit` 表（原 `.data/writes.log`）。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

from .adapters.base import WriteError
from .adapters.emby import EmbyAdapter
from .adapters.qbittorrent import QBittorrentAdapter
from .audit import record
from .config import settings

PREVIEW_NOTE = "这次只是预览，什么都没改。确认后加 apply=true 再调一次。"


async def _poll(fetch: Callable[[], Any], want: Callable[[Any], bool], timeout: float = 6.0) -> Any:
    """写完等一下再看。

    服务端的写入不是立刻可见的：qBittorrent 停种子是异步的，
    刚 POST 完立刻查还是老状态。所以这里轮询到「达到预期」或超时。
    """
    deadline = time.time() + timeout
    state = await fetch()
    while not want(state) and time.time() < deadline:
        await asyncio.sleep(0.4)
        state = await fetch()
    return state


def _preview(tool: str, before: dict[str, Any], after: dict[str, Any], item: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {
        "ok": True,
        "applied": False,
        "tool": tool,
        "before": before,
        "after": after,
        "note": PREVIEW_NOTE,
    }
    if item:
        out["item"] = item
    return out


async def set_emby_progress(
    item_id: str,
    position_sec: float,
    apply: bool = False,
    emby_user: str | None = None,
    actor: str = "",
    chain: str = "",
    step: int = 0,
) -> dict[str, Any]:
    """把播放位置设成第几秒。`emby_user` 传某个人的绑定账号，写的就是那个人的进度。"""
    adapter = EmbyAdapter(settings, {"emby": emby_user} if emby_user else None)
    current = await adapter.get_user_data(item_id)

    if position_sec < 0:
        raise WriteError("位置不能是负数")
    runtime = float(current.get("runtime_sec") or 0)
    if runtime and position_sec > runtime:
        raise WriteError(f"位置 {position_sec:.0f}s 超过这条的时长 {runtime:.0f}s")

    before = {"position_sec": current["position_sec"], "played": current["played"]}
    after = {"position_sec": float(position_sec), "played": current["played"]}
    if not apply:
        return _preview("set_emby_progress", before, after, current)

    await adapter.set_progress(item_id, position_sec)
    state = await _poll(
        lambda: adapter.get_user_data(item_id),
        lambda s: abs(float(s["position_sec"]) - float(position_sec)) <= 1.0,
    )
    if abs(float(state["position_sec"]) - float(position_sec)) > 1.0:
        raise WriteError(
            f"写完复查不对：期望 {position_sec:.1f}s，实际 {state['position_sec']:.1f}s"
        )
    record(
        "set_emby_progress",
        {"item_id": item_id, "position_sec": position_sec},
        {"position_sec": state["position_sec"], "played": state["played"]},
        user=actor,
        chain=chain,
        step=step,
    )
    return {
        "ok": True,
        "applied": True,
        "tool": "set_emby_progress",
        "before": before,
        "after": {"position_sec": state["position_sec"], "played": state["played"]},
        "item": state,
    }


async def mark_emby_watched(
    item_id: str,
    watched: bool,
    apply: bool = False,
    emby_user: str | None = None,
    actor: str = "",
    chain: str = "",
    step: int = 0,
) -> dict[str, Any]:
    """标记已看 / 未看。`emby_user` 传某个人的绑定账号，写的就是那个人的进度。"""
    adapter = EmbyAdapter(settings, {"emby": emby_user} if emby_user else None)
    current = await adapter.get_user_data(item_id)

    before = {"played": current["played"]}
    after = {"played": bool(watched)}
    if not apply:
        return _preview("mark_emby_watched", before, after, current)

    await adapter.set_watched(item_id, watched)
    state = await _poll(
        lambda: adapter.get_user_data(item_id),
        lambda s: bool(s["played"]) == bool(watched),
    )
    if bool(state["played"]) != bool(watched):
        raise WriteError(f"写完复查不对：期望已看={watched}，实际已看={state['played']}")
    record(
        "mark_emby_watched",
        {"item_id": item_id, "watched": watched},
        {"played": state["played"]},
        user=actor,
        chain=chain,
        step=step,
    )
    return {
        "ok": True,
        "applied": True,
        "tool": "mark_emby_watched",
        "before": before,
        "after": {"played": state["played"]},
        "item": state,
    }


async def mark_emby_favorite(
    item_id: str,
    favorite: bool,
    apply: bool = False,
    emby_user: str | None = None,
    actor: str = "",
    chain: str = "",
    step: int = 0,
) -> dict[str, Any]:
    """收藏 / 取消收藏。`emby_user` 传某个人的绑定账号，写的就是那个人的进度。"""
    adapter = EmbyAdapter(settings, {"emby": emby_user} if emby_user else None)
    current = await adapter.get_user_data(item_id)

    before = {"favorite": current["favorite"]}
    after = {"favorite": bool(favorite)}
    if not apply:
        return _preview("mark_emby_favorite", before, after, current)

    await adapter.set_favorite(item_id, favorite)
    state = await _poll(
        lambda: adapter.get_user_data(item_id),
        lambda s: bool(s["favorite"]) == bool(favorite),
    )
    if bool(state["favorite"]) != bool(favorite):
        raise WriteError(f"写完复查不对：期望收藏={favorite}，实际收藏={state['favorite']}")
    record(
        "mark_emby_favorite",
        {"item_id": item_id, "favorite": favorite},
        {"favorite": state["favorite"]},
        user=actor,
        chain=chain,
        step=step,
    )
    return {
        "ok": True,
        "applied": True,
        "tool": "mark_emby_favorite",
        "before": before,
        "after": {"favorite": state["favorite"]},
        "item": state,
    }


async def set_torrent_paused(
    torrent_hash: str,
    paused: bool,
    apply: bool = False,
    actor: str = "",
    chain: str = "",
    step: int = 0,
) -> dict[str, Any]:
    """暂停 / 恢复做种。"""
    adapter = QBittorrentAdapter(settings)
    current = await adapter.get_torrent(torrent_hash)

    before = {"state": current.get("state")}
    after = {"state": "stopped（暂停中，具体状态码看 qBittorrent 版本）"}
    if not apply:
        return _preview("set_torrent_paused", before, after)

    action = await adapter.set_paused(torrent_hash, paused)
    state = await _poll(
        lambda: adapter.get_torrent(torrent_hash),
        lambda s: str(s.get("state") or "").startswith(("stopped", "paused")) == paused,
    )
    stopped = str(state.get("state") or "").startswith(("stopped", "paused"))
    if paused and not stopped:
        raise WriteError(f"暂停没有生效，当前状态是 {state.get('state')}")
    if not paused and stopped:
        raise WriteError(f"恢复没有生效，当前状态是 {state.get('state')}")
    record(
        "set_torrent_paused",
        {"hash": torrent_hash, "paused": paused},
        {"action": action, "state": state.get("state")},
        user=actor,
        chain=chain,
        step=step,
    )
    return {
        "ok": True,
        "applied": True,
        "tool": "set_torrent_paused",
        "before": before,
        "after": {"state": state.get("state")},
        "torrent": state,
    }
