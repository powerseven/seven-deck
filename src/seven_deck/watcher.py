"""主动巡检与页面通知（decisions/0026）。

三条检查，全部只读：

1. **服务在线状态翻转**：挂了说一声、恢复了也说一声（探测复用 `probe_health`）。
2. **下载盘将满**：低于阈值发一条，回到阈值以上再发一条「回来了」。
3. **新种子下完**：按 hash 对比上一轮，只报新完成的。

事件落在 `.data/notifications.json`（最新在前、留最近 200 条），
巡检状态落在 `.data/watch_state.json`。同一事件 6 小时内不重复——
重启容器、探测抖动都不会刷屏。

一个检查炸了只跳过这一条，不影响另外两条，更不影响页面（硬规则 3）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime
from typing import Any

from .adapters.qbittorrent import QBittorrentAdapter
from .audit import data_dir
from .config import Settings, settings
from .registry import health_targets, load_services

log = logging.getLogger("seven_deck.watcher")

GB = 1024**3
#: 同一 key 的事件冷却时间：6 小时
COOLDOWN = 6 * 3600
#: 事件留多少条
MAX_EVENTS = 200
#: 单条正文字数上限（有些种子名很长）
MAX_BODY = 160


def _events_path():
    return data_dir() / "notifications.json"


def _state_path():
    return data_dir() / "watch_state.json"


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 文件坏了就当没有，巡检不能因此停摆
        return default

def _write_json(path, data) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def events() -> list[dict[str, Any]]:
    """最新在前。只读文件，页面轮询也走这里。"""
    raw = _read_json(_events_path(), {"events": []})
    out = raw.get("events") if isinstance(raw, dict) else None
    return out if isinstance(out, list) else []


async def _probe_targets(st: Settings, targets: dict[str, str]) -> dict[str, bool]:
    """巡检专用探测：别用页面那套（4s 超时 + 16 个并发）。

    实测：一轮里偶尔有 2 个服务超时，下一轮换成另外两个——是并发 + 公网
    回环造成的抖动，不是真挂。所以这里限并发、给 8 秒、失败再试一次；
    401/403 仍然算在线（活着只是要身份）。两轮防抖在外面。
    """
    from .adapters.base import make_client

    sem = asyncio.Semaphore(6)

    async def one(url: str) -> bool:
        async with sem:
            for attempt in (1, 2):
                try:
                    resp = await client.get(url, timeout=8.0)
                    return resp.status_code < 500
                except Exception:  # noqa: BLE001
                    if attempt == 1:
                        await asyncio.sleep(1.0)
            return False

    async with make_client(st) as client:
        ids = list(targets)
        results = await asyncio.gather(*(one(targets[i]) for i in ids))
    return dict(zip(ids, results))


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def push(
    state: dict[str, Any],
    evs: list[dict[str, Any]],
    *,
    kind: str,
    severity: str,
    title: str,
    body: str,
    key: str,
    cooldown: int = COOLDOWN,
) -> dict[str, Any] | None:
    """往事件表里加一条。冷却窗口内同一个 key 只留第一条。"""
    now = time.time()
    fired = state.setdefault("last_fired", {})
    if now - float(fired.get(key) or 0) < cooldown:
        return None
    event = {
        "id": uuid.uuid4().hex[:12],
        "ts": _now_iso(),
        "kind": kind,
        "severity": severity,
        "title": title,
        "body": body[:MAX_BODY],
    }
    evs.insert(0, event)
    del evs[MAX_EVENTS:]
    fired[key] = now
    return event


def service_events(
    state: dict[str, Any], evs: list[dict[str, Any]], up: dict[str, bool], names: dict[str, str]
) -> None:
    """把本轮探测和上轮对比，**连续两轮失败**才报，恢复立刻报。

    为什么要两轮：容器刚启动那几十秒 CPU 打满，4 秒探测超时会造成假报
    （实测 Lucky/Plex 在启动后立刻被误报一次）。通知宁可晚 5 分钟，
    也不要开局就撒两条假警报。纯状态机，便于单测。
    """
    prev = state.get("services") or {}
    now_state: dict[str, dict[str, Any]] = {}
    for sid, alive in up.items():
        name = names.get(sid) or sid
        raw = prev.get(sid)
        if isinstance(raw, dict):
            fails = int(raw.get("fails") or 0)
            alerted = bool(raw.get("alerted"))
        elif isinstance(raw, bool):
            # 旧版状态（裸 bool）迁移：当作已稳定，不补报
            fails = 0
            alerted = False
        else:
            fails, alerted = 0, False

        if alive:
            if alerted:
                push(
                    state,
                    evs,
                    kind="service_up",
                    severity="ok",
                    title=f"{name} 恢复了",
                    body="连续两轮探测，这一轮通了。",
                    key=f"svc:{sid}:up",
                )
            fails, alerted = 0, False
        else:
            fails += 1
            if fails >= 2 and not alerted:
                push(
                    state,
                    evs,
                    kind="service_down",
                    severity="warn",
                    title=f"{name} 连不上了",
                    body=f"连续 {fails} 轮探测都没通。",
                    key=f"svc:{sid}:down",
                )
                alerted = True
        now_state[sid] = {"up": alive, "fails": fails, "alerted": alerted}
    state["services"] = now_state


def disk_torrent_events(
    state: dict[str, Any], evs: list[dict[str, Any]], facts: dict[str, Any], free_gb: int
) -> None:
    """磁盘阈值 + 新下完的种子。纯函数，便于单测。"""
    free = facts.get("free_space")
    if isinstance(free, (int, float)):
        low = free < free_gb * GB
        if low and not state.get("disk_low"):
            push(
                state,
                evs,
                kind="disk_low",
                severity="warn",
                title=f"下载盘只剩 {free / GB:.0f} GB",
                body=f"低于 {free_gb} GB 的提醒线，腾一点空间。",
                key="disk:low",
            )
        elif not low and state.get("disk_low"):
            push(
                state,
                evs,
                kind="disk_ok",
                severity="ok",
                title=f"下载盘空间回来了（{free / GB:.0f} GB）",
                body="已经高于提醒线。",
                key="disk:ok",
            )
        state["disk_low"] = low

    completed = facts.get("completed")
    if isinstance(completed, dict):
        prev = state.get("torrents")
        if prev is None:
            # 第一轮只建基线：库里 300 多个做种的种子不该一次性刷 300 条
            state["torrents"] = dict(completed)
        else:
            for th, name in completed.items():
                if th in prev:
                    continue
                push(
                    state,
                    evs,
                    kind="torrent_done",
                    severity="info",
                    title=f"《{(name or '未命名')[:40]}》下完了",
                    body="已经完成，可以看了。",
                    key=f"torrent:{th}",
                    cooldown=30 * 24 * 3600,  # 同一个种子一辈子只说一次
                )
            state["torrents"] = dict(completed)


async def run_checks(st: Settings) -> list[dict[str, Any]]:
    """跑一轮巡检，返回这一轮新产生的事件。"""
    state = _read_json(_state_path(), {})
    evs = events()
    before_ids = {str(e.get("id")) for e in evs}

    try:
        up = await _probe_targets(st, health_targets())
        names = {c.id: c.name for c in load_services()}
        service_events(state, evs, up, names)
    except Exception:  # noqa: BLE001 - 探测炸了只少一条检查
        log.exception("巡检：服务状态检查失败")

    try:
        from . import reminders as rem

        overdue = rem.due()
        for r in overdue:
            push(
                state,
                evs,
                kind="reminder",
                severity="info",
                title=f"提醒：{r['text']}",
                body=f"定在 {rem.fmt_due(str(r.get('due') or ''))}",
                key=f"reminder:{r.get('id')}",
                cooldown=0,
            )
        rem.mark_fired([str(r.get("id")) for r in overdue])
    except Exception:  # noqa: BLE001 - 提醒坏了不影响别的检查
        log.exception("巡检：提醒检查失败")

    try:
        facts = await QBittorrentAdapter(st).facts()
        if facts:
            disk_torrent_events(state, evs, facts, st.watch_free_gb)
    except Exception:  # noqa: BLE001 - qB 不通不影响服务状态那条
        log.warning("巡检：qBittorrent 事实拉取失败（这一轮跳过磁盘/种子）")

    _write_json(_state_path(), state)
    if len(evs) != len(before_ids):
        _write_json(_events_path(), {"events": evs})
    return [e for e in evs if str(e.get("id")) not in before_ids]


def enabled() -> bool:
    return not settings.watch_off


async def loop(st: Settings | None = None) -> None:
    """后台循环：启动后稍等一会儿（别和首屏抢资源），之后按间隔跑。"""
    st = st or settings
    interval = max(60, int(st.watch_interval))
    # 启动后多等一会儿：uv sync、导入、首屏探测都在头几十秒，别在这里抢 CPU
    # 造成假报警（实测启动 20 秒时 Lucky/Plex 被误判离线）
    await asyncio.sleep(min(45, interval))
    while True:
        try:
            fresh = await run_checks(st)
            if fresh:
                log.info("巡检产出 %d 条通知", len(fresh))
        except Exception:  # noqa: BLE001 - 循环本身不能死
            log.exception("巡检循环异常（下轮继续）")
        await asyncio.sleep(interval)


# ── 已读标记（按人）────────────────────────────────────────────────

def _read_path():
    return data_dir() / "notify_read.json"


def read_marker(who: str) -> str:
    raw = _read_json(_read_path(), {})
    return str(raw.get(who) or "") if isinstance(raw, dict) else ""


def mark_read(who: str) -> None:
    raw = _read_json(_read_path(), {})
    if not isinstance(raw, dict):
        raw = {}
    raw[who] = _now_iso()
    _write_json(_read_path(), raw)


def unread(who: str) -> int:
    marker = read_marker(who)
    if not marker:
        return len(events())
    return sum(1 for e in events() if str(e.get("ts") or "") > marker)
