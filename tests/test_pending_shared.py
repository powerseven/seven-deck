"""跨进程状态落库：确认令牌、jti、探测缓存（decisions/0084）。"""

from __future__ import annotations

import asyncio
import time

from seven_deck import ask, db, handoff, probe
from seven_deck.repository import state as state_repo


def test_pending_is_visible_across_connections_and_one_shot():
    token = ask._store_pending(
        [{"tool": "mark_emby_watched", "args": {"item_id": "e1"}, "summary": "标记"}],
        "标记已看",
        user="七七",
    )
    # 另一个连接（模拟另一个进程）能看见
    assert state_repo.pending_peek(token)["user"] == "七七"
    taken = state_repo.pending_take(token)
    assert taken is not None
    assert state_repo.pending_take(token) is None


def test_pending_wrong_user_does_not_consume():
    token = ask._store_pending(
        [{"tool": "mark_emby_watched", "args": {"item_id": "e1"}, "summary": "标记"}],
        "标记已看",
        user="七七",
    )
    out = asyncio.run(ask.confirm(token, user_name="别人"))
    assert out["ok"] is False
    assert out.get("error") == "forbidden"
    assert state_repo.pending_peek(token) is not None


def test_pending_ttl_expires():
    # 直接写入一条已过期的令牌（ts 早于 TTL）
    state_repo.pending_store(
        {
            "steps": [{"tool": "x", "args": {}, "summary": "x"}],
            "summary": "x",
            "ts": time.time() - ask.PENDING_TTL - 5,
            "user": "七七",
            "binding": {},
            "ttl": ask.PENDING_TTL,
        },
        "expired-token",
    )
    assert state_repo.pending_peek("expired-token") is None
    assert state_repo.pending_take("expired-token") is None


def test_jti_is_shared_between_connections():
    state_repo.jti_seen("jti-1", now=100.0, window=60.0)
    # 换一个连接读（同一 DB 路径）仍是「见过」
    assert state_repo.jti_seen("jti-1", now=120.0, window=60.0) is True
    assert state_repo.jti_seen("jti-2", now=120.0, window=60.0) is False


def test_probe_cache_reused_and_expired(monkeypatch):
    state_repo.probe_put_many({"emby": True}, checked_at=time.time())
    calls: list[str] = []

    async def fake_probe(_client, url):
        calls.append(url)
        return False

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(probe, "_probe", fake_probe)
    monkeypatch.setattr(probe, "make_client", lambda st: _Client())

    out = asyncio.run(probe.probe_health(None, {"emby": "http://x"}))
    assert out == {"emby": True}
    assert calls == []

    state_repo.probe_put_many({"emby": True}, checked_at=time.time() - probe.PROBE_TTL - 1)
    out = asyncio.run(probe.probe_health(None, {"emby": "http://x"}))
    assert out == {"emby": False}
    assert calls == ["http://x"]


def test_persist_watch_is_atomic_and_dedupes_event_key():
    """评审 P1-3：状态与新事件同事务落库，并按 event_key 去重。"""
    first = {
        "id": "ev1", "ts": "2026-01-01T00:00:00+08:00", "kind": "service_down",
        "severity": "warn", "title": "Emby 挂了", "body": "", "key": "svc:emby:down",
        "_cooldown": 3600,
    }
    state = {"last_fired": {"svc:emby:down": 100.0}}
    inserted = state_repo.persist_watch(state, [first], {"ev1"})
    assert [e["id"] for e in inserted] == ["ev1"]
    assert state_repo.runtime_get("main")["last_fired"]["svc:emby:down"] == 100.0

    second = dict(first, id="ev2")
    assert state_repo.persist_watch(state, [second], {"ev2"}) == []
    assert len(state_repo.notifications_all()) == 1

    # 后写者的旧状态不能把冷却时间回退。
    state2 = {"last_fired": {"svc:emby:down": 50.0}}
    state_repo.persist_watch(state2, [], set())
    assert state_repo.runtime_get("main")["last_fired"]["svc:emby:down"] == 100.0


def test_stale_probe_keys_are_pruned_on_next_write():
    """评审 P2-5：本轮目标之外的探测行不再永久留在表里。"""
    now = time.time()
    state_repo.probe_put_many({"emby": True, "gone": True}, checked_at=now)
    state_repo.probe_put_many({"emby": False}, checked_at=now + 1)
    cached = state_repo.probe_get_all()
    assert set(cached) == {"emby"}
    assert cached["emby"][0] is False


def test_expired_pending_is_pruned_when_stored():
    state_repo.pending_store(
        {
            "steps": [],
            "summary": "x",
            "ts": time.time() - 1000,
            "user": "七七",
            "binding": {},
            "ttl": 1,
        },
        "expired-prune",
    )
    with db.read_conn() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM pending_confirms WHERE token='expired-prune'"
        ).fetchone()[0] == 0
