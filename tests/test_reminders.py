"""提醒（decisions/0029）：时间解析、存储、到点进铃铛、规则层说法。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta

import pytest

from seven_deck import config, reminders, watcher
from seven_deck.models import AdapterResult


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    monkeypatch.setenv("DECK_DATA_DIR", str(tmp_path))
    yield


# ── 时间解析 ─────────────────────────────────────────────────────

def test_parse_relative_minutes():
    now = datetime(2026, 10, 24, 12, 0, tzinfo=datetime.now().astimezone().tzinfo)
    rest, due = reminders.parse_when("10 分钟后 关火", now=now)
    assert rest == "关火"
    # 不写死 +08:00：跑测试的机器不一定是东八区（0083）。
    # 要守的是「时区跟着 now 走」，不是某个固定偏移。
    when = reminders._parse_iso(due)
    assert when == now + timedelta(minutes=10)
    # 时区必须跟着 now 走（不写死 +08:00，跑测试的机器不一定是东八区）
    assert when.utcoffset() == now.utcoffset()


def test_parse_relative_hours_and_days():
    now = datetime(2026, 10, 24, 12, 0, tzinfo=datetime.now().astimezone().tzinfo)
    _, due = reminders.parse_when("2 小时后 收衣服", now=now)
    assert reminders._parse_iso(due) == now + timedelta(hours=2)
    _, due = reminders.parse_when("3 天后 交房租", now=now)
    assert reminders._parse_iso(due) == now + timedelta(days=3)


def test_parse_clock_tomorrow():
    now = datetime(2026, 10, 24, 12, 0, tzinfo=datetime.now().astimezone().tzinfo)
    rest, due = reminders.parse_when("明天 8:30 提醒我 交房租", now=now)
    when = reminders._parse_iso(due)
    assert when is not None and when.day == 25 and when.hour == 8 and when.minute == 30
    assert "交房租" in rest


def test_parse_evening_period():
    now = datetime(2026, 10, 24, 12, 0, tzinfo=datetime.now().astimezone().tzinfo)
    _, due = reminders.parse_when("晚上 8 点 提醒我 倒垃圾", now=now)
    when = reminders._parse_iso(due)
    assert when is not None and when.hour == 20


def test_parse_past_clock_rolls_to_tomorrow():
    now = datetime(2026, 10, 24, 12, 0, tzinfo=datetime.now().astimezone().tzinfo)
    _, due = reminders.parse_when("7:00 提醒我 起床", now=now)
    when = reminders._parse_iso(due)
    assert when is not None and when.day == 25


def test_parse_unknown_returns_none():
    assert reminders.parse_when("提醒我 记得吃饭") is None


# ── 存储与到期 ───────────────────────────────────────────────────

def test_add_and_validate():
    due = (datetime.now().astimezone() + timedelta(minutes=5)).isoformat(timespec="seconds")
    row = reminders.add("关火", due, user="七七")
    assert row["fired"] is False
    assert reminders.pending("七七")[0]["text"] == "关火"
    assert reminders.pending("别人") == []

    with pytest.raises(ValueError):
        reminders.add("", due)
    with pytest.raises(ValueError):
        reminders.add("过去的事", (datetime.now().astimezone() - timedelta(minutes=1)).isoformat())
    with pytest.raises(ValueError):
        reminders.add("乱写时间", "明天早上")


def _make_due(row_id: str) -> None:
    """把一个提醒改成「已经到点」——add() 只收未来时间，测试里直接改存储。"""
    rows = reminders._load()
    for r in rows:
        if r["id"] == row_id:
            r["due"] = (datetime.now().astimezone() - timedelta(seconds=1)).isoformat(timespec="seconds")
    reminders._save(rows)


def test_due_and_mark_fired():
    future = (datetime.now().astimezone() + timedelta(minutes=5)).isoformat(timespec="seconds")
    row = reminders.add("吃药", future)
    _make_due(row["id"])
    rows = reminders.due()
    assert [r["id"] for r in rows] == [row["id"]]

    reminders.mark_fired([row["id"]])
    assert reminders.due() == []
    assert reminders.pending() == []


# ── 到点进铃铛 ───────────────────────────────────────────────────

def test_watcher_emits_reminder_once(monkeypatch):
    future = (datetime.now().astimezone() + timedelta(minutes=5)).isoformat(timespec="seconds")
    row = reminders.add("关火", future, user="七七")
    _make_due(row["id"])

    async def no_probe(st, targets):
        return {}

    class NoQB:
        def __init__(self, st):
            pass

        async def facts(self):
            return {}

    monkeypatch.setattr(watcher, "_probe_targets", no_probe)
    monkeypatch.setattr(watcher, "QBittorrentAdapter", NoQB)
    monkeypatch.setattr(watcher, "health_targets", lambda: {})

    fresh = asyncio.run(watcher.run_checks(config.settings))
    kinds = [e["kind"] for e in fresh]
    assert "reminder" in kinds
    assert any("关火" in e["title"] for e in fresh if e["kind"] == "reminder")

    # 触发过就不再重复
    assert asyncio.run(watcher.run_checks(config.settings)) == []


# ── 规则层说法 ───────────────────────────────────────────────────

def test_ask_rules_adds_reminder():
    from seven_deck import ask as ask_mod

    out = asyncio.run(ask_mod.ask_rules("10 分钟后提醒我 关火"))
    assert out["ok"] is True
    assert "提醒你" in out["reply"]
    assert out["pending"] is None
    rows = reminders.pending()
    assert len(rows) == 1 and rows[0]["text"] == "关火"


def test_ask_rules_asks_back_without_time():
    from seven_deck import ask as ask_mod

    out = asyncio.run(ask_mod.ask_rules("提醒我 记得吃饭"))
    assert "什么时候提醒" in out["reply"]
    assert reminders.pending() == []


def test_ask_rules_lists_reminders():
    from seven_deck import ask as ask_mod

    due = (datetime.now().astimezone() + timedelta(hours=1)).isoformat(timespec="seconds")
    reminders.add("交房租", due, user="")
    out = asyncio.run(ask_mod.ask_rules("我的提醒"))
    assert "交房租" in out["reply"]
