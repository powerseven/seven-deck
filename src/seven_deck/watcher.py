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
import shutil
import time
import uuid
from datetime import datetime
from typing import Any

from . import health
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
    state: dict[str, Any],
    evs: list[dict[str, Any]],
    facts: dict[str, Any],
    free_gb: int,
    *,
    usage: Any = None,
    free_percent: float | None = None,
) -> None:
    """磁盘阈值 + 新下完的种子。纯函数，便于单测。

    不传 `usage`/`free_percent` 时完全走旧行为（GB 绝对阈值），既有断言不变。
    `usage` 是 `shutil.disk_usage()` 的结果；`free_percent` 是剩余空间百分比阈值。
    两者任一成立只发一条 `disk_low`，都恢复才发 `disk_ok`。
    """
    percent = None
    if usage is not None:
        try:
            total = float(getattr(usage, "total", 0) or 0)
            free_bytes = float(getattr(usage, "free", 0) or 0)
            if total > 0:
                percent = free_bytes / total * 100.0
        except (TypeError, ValueError):
            percent = None
    threshold = 10.0 if free_percent is None else float(free_percent)
    percent_low = percent is not None and percent < threshold

    free = facts.get("free_space")
    gb_low = isinstance(free, (int, float)) and free < free_gb * GB
    low = bool(percent_low or gb_low)
    has_signal = isinstance(free, (int, float)) or percent is not None

    if has_signal and low and not state.get("disk_low"):
        reasons: list[str] = []
        if percent_low and percent is not None:
            reasons.append(f"剩余 {percent:.1f}%，低于 {threshold:g}% 的提醒线")
        if gb_low:
            reasons.append(f"只剩 {free / GB:.0f} GB，低于 {free_gb} GB 的提醒线")
        body = "；".join(reasons) + "。腾一点空间。"
        if percent_low and percent is not None:
            title = f"下载盘剩余空间不足（{percent:.1f}%）"
        else:
            title = f"下载盘只剩 {free / GB:.0f} GB"
        push(
            state,
            evs,
            kind="disk_low",
            severity="warn",
            title=title,
            body=body,
            key="disk:low",
        )
        state["disk_low"] = True
    elif has_signal and not low and state.get("disk_low"):
        detail = f"{free / GB:.0f} GB" if isinstance(free, (int, float)) else (
            f"剩余 {percent:.1f}%" if percent is not None else "空间"
        )
        push(
            state,
            evs,
            kind="disk_ok",
            severity="ok",
            title=f"下载盘空间回来了（{detail}）",
            body="已经高于提醒线。",
            key="disk:ok",
        )
        state["disk_low"] = False
    elif has_signal:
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


def backup_events(
    state: dict[str, Any],
    evs: list[dict[str, Any]],
    status: dict[str, Any],
    *,
    max_age_hours: int = 36,
) -> None:
    """把外部备份状态文件翻成页面铃铛事件。文件缺失 = 不发事件。"""
    kind_status = str(status.get("status") or "unknown")
    if kind_status == "unknown":
        return

    if kind_status == "degraded":
        detail = str(status.get("detail") or "")
        if detail == "backup_stale":
            age = status.get("age_hours")
            body = (
                f"备份已 {float(age):.0f} 小时没有成功记录。"
                if isinstance(age, (int, float))
                else f"备份已超过 {max_age_hours} 小时没有成功记录。"
            )
            push(
                state,
                evs,
                kind="backup_failed",
                severity="warn",
                title="备份超时未成功",
                body=body,
                key="backup:stale",
            )
        elif detail == "invalid_status_file":
            push(
                state,
                evs,
                kind="backup_failed",
                severity="warn",
                title="备份状态文件损坏",
                body="backup_status.json 存在但内容不合法，请检查备份任务。",
                key="backup:failed",
            )
        else:
            error = status.get("error")
            body = str(error)[:160] if error else "备份任务报告失败。"
            push(
                state,
                evs,
                kind="backup_failed",
                severity="warn",
                title="备份失败",
                body=body,
                key="backup:failed",
            )
        state["backup_failed"] = True
        return

    if state.get("backup_failed"):
        push(
            state,
            evs,
            kind="backup_ok",
            severity="ok",
            title="备份恢复了",
            body="最近一次备份成功。",
            key="backup:ok",
        )
    state["backup_failed"] = False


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

    # 磁盘百分比检查独立于 qB：qB 挂了也能看本地文件系统余量。
    usage = None
    try:
        usage = shutil.disk_usage(st.watch_disk_path or data_dir())
    except Exception:  # noqa: BLE001 - 路径不可读只少一条检查
        log.warning("巡检：磁盘用量读取失败（这一轮跳过百分比检查）")

    facts: dict[str, Any] | None = None
    try:
        facts = await QBittorrentAdapter(st).facts()
    except Exception:  # noqa: BLE001 - qB 不通不影响服务状态那条
        log.warning("巡检：qBittorrent 事实拉取失败（这一轮跳过种子检查）")

    try:
        disk_torrent_events(
            state,
            evs,
            facts or {},
            st.watch_free_gb,
            usage=usage,
            free_percent=st.watch_free_percent,
        )
    except Exception:  # noqa: BLE001 - 磁盘检查坏了不影响其他巡检
        log.exception("巡检：磁盘/种子检查失败")

    try:
        status = health.read_backup_status(st)
        backup_events(state, evs, status, max_age_hours=st.backup_max_age_hours)
    except Exception:  # noqa: BLE001 - 备份状态坏了不影响其他巡检
        log.warning("巡检：备份状态检查失败（这一轮跳过）")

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
