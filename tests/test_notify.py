"""通知中心（decisions/0026）：巡检状态机、事件仓、接口与页面契约。

巡检的边界很清楚：只读、只落盘、单条检查失败不连坐。
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from seven_deck import config, watcher
from seven_deck.main import create_app
from seven_deck.models import ServiceCard

GB = 1024**3


@pytest.fixture(autouse=True)
def tmp_data(tmp_path, monkeypatch):
    """事件与巡检状态都写临时目录，别碰真实 .data。"""
    monkeypatch.setenv("DECK_DATA_DIR", str(tmp_path))
    yield


def _card(sid: str, name: str) -> ServiceCard:
    return ServiceCard(
        id=sid, name=name, desc="", url="http://x", group="媒体", mono="x", color="#000"
    )


# ── 状态机（纯函数）───────────────────────────────────────────────

def test_service_needs_two_consecutive_failures():
    names = {"emby": "Emby"}
    state: dict = {}
    evs: list = []

    watcher.service_events(state, evs, {"emby": True}, names)
    assert evs == []  # 基线：全在线不喊

    watcher.service_events(state, evs, {"emby": False}, names)
    assert evs == []  # 第一轮失败只记账（防启动抖动误报）

    watcher.service_events(state, evs, {"emby": False}, names)
    assert [e["kind"] for e in evs] == ["service_down"]

    watcher.service_events(state, evs, {"emby": False}, names)
    assert len(evs) == 1  # 一直挂着不重复

    watcher.service_events(state, evs, {"emby": True}, names)
    assert [e["kind"] for e in evs] == ["service_up", "service_down"]


def test_single_blip_is_silent():
    names = {"emby": "Emby"}
    state: dict = {}
    evs: list = []
    watcher.service_events(state, evs, {"emby": True}, names)
    watcher.service_events(state, evs, {"emby": False}, names)  # 抖一下
    watcher.service_events(state, evs, {"emby": True}, names)   # 立刻回来
    assert evs == []


def test_disk_threshold_edge_triggered():
    state: dict = {}
    evs: list = []
    watcher.disk_torrent_events(state, evs, {"free_space": 10 * GB}, 50)
    assert [e["kind"] for e in evs] == ["disk_low"]

    watcher.disk_torrent_events(state, evs, {"free_space": 5 * GB}, 50)
    assert len(evs) == 1  # 仍然低，不重复

    watcher.disk_torrent_events(state, evs, {"free_space": 80 * GB}, 50)
    assert [e["kind"] for e in evs] == ["disk_ok", "disk_low"]


def test_new_torrent_baseline_is_silent():
    state: dict = {}
    evs: list = []
    watcher.disk_torrent_events(state, evs, {"completed": {"a": "A", "b": "B"}}, 50)
    assert evs == []  # 300 个老种子不该刷屏

    watcher.disk_torrent_events(state, evs, {"completed": {"a": "A", "b": "B", "c": "C"}}, 50)
    assert len(evs) == 1
    assert "C" in evs[0]["title"]


def test_event_cap_and_cooldown():
    state: dict = {}
    evs: list = []
    for i in range(watcher.MAX_EVENTS + 20):
        watcher.push(
            state, evs,
            kind="x", severity="info", title=f"t{i}", body="", key=f"k{i}", cooldown=0,
        )
    assert len(evs) == watcher.MAX_EVENTS
    assert evs[0]["title"] == f"t{watcher.MAX_EVENTS + 19}"  # 最新在前

    state2: dict = {}
    evs2: list = []
    assert watcher.push(state2, evs2, kind="x", severity="info", title="a", body="", key="same") is not None
    assert watcher.push(state2, evs2, kind="x", severity="info", title="b", body="", key="same") is None


# ── 一轮完整巡检（不走网络）───────────────────────────────────────

def test_run_checks_persists_and_dedupes(monkeypatch):
    up = {"emby": True}

    async def fake_probe(st, targets):
        return up

    class FakeQB:
        def __init__(self, st):
            pass

        async def facts(self):
            return {"completed": {"h1": "剧集一"}, "free_space": 999 * GB}

    monkeypatch.setattr(watcher, "_probe_targets", fake_probe)
    monkeypatch.setattr(watcher, "health_targets", lambda: {"emby": "http://x"})
    monkeypatch.setattr(watcher, "load_services", lambda: [_card("emby", "Emby")])
    monkeypatch.setattr(watcher, "QBittorrentAdapter", FakeQB)
    monkeypatch.setattr(config.settings, "watch_free_gb", 50)

    assert asyncio.run(watcher.run_checks(config.settings)) == []  # 全是基线

    up = {"emby": False}
    assert asyncio.run(watcher.run_checks(config.settings)) == []  # 第一轮失败只记账
    fresh = asyncio.run(watcher.run_checks(config.settings))
    assert [e["kind"] for e in fresh] == ["service_down"]
    assert watcher.events()[0]["title"].startswith("Emby")

    # 第三轮同样状态：不重复
    assert asyncio.run(watcher.run_checks(config.settings)) == []

    assert watcher.unread("u1") == 1


def test_run_checks_survives_broken_source(monkeypatch):
    async def boom(st, targets):
        raise RuntimeError("probe died")

    class BrokenQB:
        def __init__(self, st):
            pass

        async def facts(self):
            raise RuntimeError("qb died")

    monkeypatch.setattr(watcher, "_probe_targets", boom)
    monkeypatch.setattr(watcher, "QBittorrentAdapter", BrokenQB)
    assert asyncio.run(watcher.run_checks(config.settings)) == []  # 不抛、不写脏事件


def test_probe_retries_once(monkeypatch):
    """单次超时重试一次；401/403 算在线；都失败才算离线。"""
    import types

    import seven_deck.adapters.base as base

    calls: dict[str, int] = {}

    class Flaky:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url, timeout=None):
            calls[url] = calls.get(url, 0) + 1
            if url.endswith("/auth") and calls[url] == 1:
                raise RuntimeError("blip")
            if url.endswith("/forbidden"):
                return types.SimpleNamespace(status_code=403)
            if url.endswith("/dead"):
                raise RuntimeError("dead")
            return types.SimpleNamespace(status_code=200)

    async def noop(_):
        return None

    monkeypatch.setattr(base, "make_client", lambda st, **kw: Flaky())
    monkeypatch.setattr(watcher.asyncio, "sleep", noop)

    out = asyncio.run(
        watcher._probe_targets(
            config.settings,
            {"ok": "http://x/ok", "auth": "http://x/auth", "forbidden": "http://x/forbidden", "dead": "http://x/dead"},
        )
    )
    assert out == {"ok": True, "auth": True, "forbidden": True, "dead": False}


# ── 接口 ─────────────────────────────────────────────────────────

def test_notifications_require_login():
    client = TestClient(create_app(mcp_token="t0k"))
    assert client.get("/api/notifications").status_code == 401
    assert client.post("/api/notifications/read").status_code == 401


def test_notifications_token_path_and_read(tmp_path):
    state: dict = {}
    evs: list = []
    watcher.push(state, evs, kind="service_down", severity="warn", title="Emby 连不上了", body="", key="k")
    watcher._write_json(watcher._events_path(), {"events": evs})

    client = TestClient(create_app(mcp_token="t0k"))
    r = client.get("/api/notifications", headers={"Authorization": "Bearer t0k"})
    assert r.status_code == 200
    data = r.json()
    assert data["unread"] == 1
    assert data["events"][0]["title"] == "Emby 连不上了"

    assert client.post(
        "/api/notifications/read", headers={"Authorization": "Bearer t0k"}
    ).status_code == 200
    assert client.get(
        "/api/notifications", headers={"Authorization": "Bearer t0k"}
    ).json()["unread"] == 0


# ── 页面契约 ─────────────────────────────────────────────────────

def test_page_has_notification_ui():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    html = (root / "web" / "index.html").read_text(encoding="utf-8")
    admin = (root / "web" / "js" / "admin.js").read_text(encoding="utf-8")
    assert 'data-action="admin:notifications"' in html
    assert 'id="notifPanel"' in html
    assert 'api("/api/notifications"' in admin
    assert "/api/notifications/read" in admin
    # 页面开着才轮询，别在后台每分钟打一遍
    assert "document.hidden" in admin
