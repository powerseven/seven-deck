# -*- coding: utf-8 -*-
"""「正在进行」12 秒 stale-while-revalidate（decisions/0084）。"""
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
