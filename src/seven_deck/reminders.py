"""提醒（decisions/0029）：说一句「X 分钟后/明天 8 点 提醒我…」，到点进铃铛。

和 0026 的通知共用一条出口：提醒到期时由巡检产出一条普通事件，
页面上的铃铛红点就是它。不引队列、不引调度库，存储就是一个 JSON。

时间只认几种说法（规则层），其余交给 LLM 把话翻译成 ISO 时间再调工具；
两种入口写的是同一份存储。
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from .audit import data_dir

#: 未触发提醒的上限，防止无界增长
MAX_PENDING = 100

_REL = re.compile(r"(?P<n>\d+)\s*(?P<unit>分钟|分|小时|钟头|天)\s*后")
_CLOCK = re.compile(
    r"(?P<day>今天|明天|后天)?\s*(?P<period>早上|上午|中午|下午|晚上)?\s*"
    r"(?P<h>\d{1,2})\s*[:：点]\s*(?P<m>\d{1,2})?\s*分?"
)


def _path():
    return data_dir() / "reminders.json"


def _load() -> list[dict[str, Any]]:
    import json

    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 文件坏了当没有，不能拖垮页面
        return []
    rows = raw.get("reminders") if isinstance(raw, dict) else raw
    return rows if isinstance(rows, list) else []


def _save(rows: list[dict[str, Any]]) -> None:
    import json

    tmp = _path().with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"reminders": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_path())


def _iso(dt: datetime) -> str:
    return dt.astimezone().isoformat(timespec="seconds")


def _parse_iso(value: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.astimezone()


def parse_when(text: str, now: datetime | None = None) -> tuple[str, str] | None:
    """从一句话里抠出「什么时候」和剩下的话。

    认出返回 ``(剩余文本, ISO 时间)``，认不出返回 None。
    只处理常见说法——复杂表达交给 LLM 转 ISO 时间调工具。
    """
    now = now or datetime.now().astimezone()
    raw = text.strip()

    rel = _REL.search(raw)
    if rel:
        n = int(rel.group("n"))
        unit = rel.group("unit")
        delta = (
            timedelta(minutes=n) if unit in ("分钟", "分")
            else timedelta(hours=n) if unit in ("小时", "钟头")
            else timedelta(days=n)
        )
        rest = (raw[: rel.start()] + raw[rel.end():]).strip(" ，,。")
        return rest, _iso(now + delta)

    clock = _CLOCK.search(raw)
    if clock:
        day = clock.group("day") or ""
        period = clock.group("period") or ""
        h = int(clock.group("h"))
        m = int(clock.group("m") or 0)
        if not (0 <= h <= 23 and 0 <= m <= 59):
            return None
        if period in ("下午", "晚上") and h < 12:
            h += 12
        if period == "中午" and h < 11:
            h += 12
        if period == "早上" and h == 12:
            h = 0
        due = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if day == "明天":
            due += timedelta(days=1)
        elif day == "后天":
            due += timedelta(days=2)
        elif not day and due <= now:
            # 没说哪天、时间已经过了 → 当作明天
            due += timedelta(days=1)
        rest = (raw[: clock.start()] + raw[clock.end():]).strip(" ，,。")
        return rest, _iso(due)

    return None


def add(text: str, due: str, user: str = "") -> dict[str, Any]:
    """存一条提醒。`due` 必须是带时区的 ISO 时间且在未来。"""
    body = (text or "").strip()
    if not body:
        raise ValueError("提醒什么？说一句要提醒的事")
    when = _parse_iso(due)
    if when is None:
        raise ValueError("时间看不懂，用 ISO 时间（如 2026-10-24T08:30:00+08:00）")
    if when <= datetime.now().astimezone():
        raise ValueError("时间已经过去了")

    rows = _load()
    pending = [r for r in rows if not r.get("fired")]
    if len(pending) >= MAX_PENDING:
        raise ValueError(f"待触发的提醒太多了（{MAX_PENDING} 条），先清一清")

    row = {
        "id": uuid.uuid4().hex[:10],
        "text": body,
        "due": _iso(when),
        "created": _iso(datetime.now().astimezone()),
        "fired": False,
        "user": user,
    }
    rows.append(row)
    _save(rows)
    return row


def pending(user: str = "") -> list[dict[str, Any]]:
    rows = [r for r in _load() if not r.get("fired")]
    if user:
        rows = [r for r in rows if (r.get("user") or "") == user]
    return sorted(rows, key=lambda r: str(r.get("due") or ""))


def due(now: datetime | None = None, user: str = "") -> list[dict[str, Any]]:
    now = now or datetime.now().astimezone()
    out = []
    for r in pending(user):
        when = _parse_iso(str(r.get("due") or ""))
        if when is not None and when <= now:
            out.append(r)
    return out


def mark_fired(ids: list[str]) -> None:
    if not ids:
        return
    want = set(ids)
    rows = _load()
    for r in rows:
        if r.get("id") in want:
            r["fired"] = True
            r["fired_at"] = _iso(datetime.now().astimezone())
    _save(rows)


def fmt_due(value: str) -> str:
    """给人看的时间：今天/明天 + HH:MM。"""
    when = _parse_iso(value)
    if when is None:
        return value
    now = datetime.now().astimezone()
    hm = when.strftime("%H:%M")
    if when.date() == now.date():
        return f"今天 {hm}"
    if when.date() == (now + timedelta(days=1)).date():
        return f"明天 {hm}"
    return when.strftime("%m-%d %H:%M")
