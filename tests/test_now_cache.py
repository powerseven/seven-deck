# -*- coding: utf-8 -*-
"""「正在进行」12 秒 stale-while-revalidate（decisions/0086）。"""
from __future__ import annotations

import asyncio
import logging

import pytest

from seven_deck import inprogress


@pytest.fixture(autouse=True)
def clean_cache():
    inprogress.reset_now_cache()
    yield
    inprogress.reset_now_cache()


def _setup(monkeypatch, calls: list, result=None, fail_after=None):
    clock = [0.0]
    monkeypatch.setattr(inprogress, "_now_clock", lambda: clock[0])

    async def fake(**kwargs):
        calls.append(kwargs)
        if fail_after is not None and len(calls) > fail_after:
            raise RuntimeError("upstream down")
        return (result if result is not None else [{"title": "x", "pos": 1.0}]).copy()

    monkeypatch.setattr(inprogress, "now_items", fake)
    return clock


def test_fresh_hits_do_not_touch_upstream(monkeypatch):
    calls: list = []
    clock = _setup(monkeypatch, calls)

    async def run():
        a = await inprogress.now_items_cached(uid="u1")
        clock[0] = 5.0
        b = await inprogress.now_items_cached(uid="u1")
        clock[0] = 9.9
        c = await inprogress.now_items_cached(uid="u1")
        return a, b, c

    a, b, c = asyncio.run(run())
    assert len(calls) == 1
    assert a == b == c


def test_stale_returns_old_then_refreshes_once(monkeypatch):
    calls: list = []
    clock = _setup(monkeypatch, calls, result=[{"title": "old"}])

    async def run():
        first = await inprogress.now_items_cached(uid="u1")
        clock[0] = 13.0
        stale = await inprogress.now_items_cached(uid="u1")
        again = await inprogress.now_items_cached(uid="u1")
        await asyncio.sleep(0.02)
        return first, stale, again

    first, stale, again = asyncio.run(run())
    assert first == stale == again == [{"title": "old"}]
    # 第一次 miss + 一次后台刷新；两次 stale 请求没有各刷一次
    assert len(calls) == 2


def test_refresh_failure_keeps_old_value_and_warns(monkeypatch, caplog):
    calls: list = []
    clock = _setup(monkeypatch, calls, result=[{"title": "old"}], fail_after=1)
    caplog.set_level(logging.WARNING, logger="seven_deck.inprogress")

    async def run():
        await inprogress.now_items_cached(uid="u1")
        clock[0] = 20.0
        out = await inprogress.now_items_cached(uid="u1")
        await asyncio.sleep(0.02)
        return out

    assert asyncio.run(run()) == [{"title": "old"}]
    assert any("后台刷新失败" in r.message for r in caplog.records)


def test_force_bypasses_cache(monkeypatch):
    calls: list = []
    _setup(monkeypatch, calls)

    async def run():
        await inprogress.now_items_cached(uid="u1")
        await inprogress.now_items_cached(uid="u1", force=True)

    asyncio.run(run())
    assert len(calls) == 2


def test_cache_key_isolates_users_bindings_and_cookie_hash(monkeypatch):
    calls: list = []
    _setup(monkeypatch, calls)

    async def run():
        await inprogress.now_items_cached(uid="u1")
        await inprogress.now_items_cached(uid="u2")
        await inprogress.now_items_cached(uid="u1", binding={"emby": "a"})
        await inprogress.now_items_cached(uid="u1", cookie="session=a")
        await inprogress.now_items_cached(uid="u1", is_admin=False)

    asyncio.run(run())
    assert len(calls) == 5
    keys = list(inprogress._now_cache)
    assert not any("session=a" in k for k in keys), "cookie 原值不许进缓存 key"


def test_returned_copy_cannot_poison_cache(monkeypatch):
    calls: list = []
    _setup(monkeypatch, calls, result=[{"title": "old"}])

    async def run():
        a = await inprogress.now_items_cached(uid="u1")
        a[0]["title"] = "hacked"
        b = await inprogress.now_items_cached(uid="u1")
        return b

    assert asyncio.run(run()) == [{"title": "old"}]


def test_concurrent_miss_coalesces_and_does_not_return_empty(monkeypatch):
    """P1：两个并发 miss 只能打一次上游，后到的请求不能拿到空列表。"""
    calls: list = []
    gate = asyncio.Event()

    async def fake(**kwargs):
        calls.append(kwargs)
        await gate.wait()
        return [{"title": "x"}]

    monkeypatch.setattr(inprogress, "now_items", fake)

    async def run():
        first = asyncio.create_task(inprogress.now_items_cached(uid="u1"))
        await asyncio.sleep(0.01)
        second = asyncio.create_task(inprogress.now_items_cached(uid="u1"))
        await asyncio.sleep(0.01)
        early = second.done()
        gate.set()
        return await asyncio.gather(first, second), early

    (a, b), early = asyncio.run(run())
    assert not early, "第二个并发 miss 在上游采集完成前就返回了"
    assert len(calls) == 1
    assert a == b == [{"title": "x"}]


def test_force_waits_for_inflight_stale_refresh_and_wins(monkeypatch):
    """P1：force 与 stale 后台刷新不能互相覆盖，最终缓存是 force 的结果。"""
    clock = [0.0]
    monkeypatch.setattr(inprogress, "_now_clock", lambda: clock[0])
    calls: list = []
    gate = asyncio.Event()

    async def fake(**kwargs):
        calls.append(kwargs)
        n = len(calls)
        if n == 1:
            return [{"title": "front"}]
        if n == 2:
            await gate.wait()
            return [{"title": "background"}]
        return [{"title": "force"}]

    monkeypatch.setattr(inprogress, "now_items", fake)

    async def run():
        first = await inprogress.now_items_cached(uid="u1")
        clock[0] = 13.0
        stale = await inprogress.now_items_cached(uid="u1")
        forced = asyncio.create_task(inprogress.now_items_cached(uid="u1", force=True))
        await asyncio.sleep(0.01)
        early = forced.done()
        gate.set()
        out = await forced
        clock[0] = 14.0
        fresh = await inprogress.now_items_cached(uid="u1")
        return first, stale, early, out, fresh

    first, stale, early, out, fresh = asyncio.run(run())
    assert first == stale == [{"title": "front"}]
    assert not early, "force 没有等待正在进行的 stale 刷新"
    assert out == fresh == [{"title": "force"}]
    assert len(calls) == 3
