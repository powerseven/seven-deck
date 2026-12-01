"""「正在进行的」三份账（decisions/0045）——重点是第三份：qBittorrent 在下的任务。

这一份曾经是**死的**：`adapters/qbittorrent.py` 的 `downloading()` 里写的是
`from .config import settings`，在 `adapters/` 包里解析成
`seven_deck.adapters.config`——根本没这个模块，函数每次调用都抛
`ModuleNotFoundError`。而 `inprogress.now_items()` 那边是 `except Exception: pass`，
于是这一块永远空着，页面上看不出任何异样（家里的种子全是做完在 seeding，
progress=1，本来也不会出现在这张卡上）。两个错误叠在一起，谁都不响。

所以这里的测试要钉两件事：

1. `downloading()` 真的能跑通并返回列表（用 MockTransport，不打真网）；
2. 它再坏掉时，`now_items()` 不许静默——必须留一条 warning。
   硬规则 3 要的是「一个服务挂了页面不倒」，不是「挂了没人知道」。
"""

from __future__ import annotations

import asyncio
import logging

import httpx
import pytest

from seven_deck import config, inprogress
from seven_deck.adapters import qbittorrent

# 三条：一条在下（快）、一条在下（慢）、一条已做完、一条暂停
_TORRENTS = [
    {"name": "三体 2023 2160p", "progress": 0.42, "dlspeed": 1_000_000, "eta": 600, "state": "downloading"},
    {"name": " done-seeding", "progress": 1.0, "dlspeed": 0, "eta": 0, "state": "uploading"},
    {"name": " paused-one", "progress": 0.10, "dlspeed": 5, "eta": 999, "state": "pausedDL"},
    {"name": "慢的那部", "progress": 0.9, "dlspeed": 10, "eta": 30, "state": "downloading"},
]


def _handler(request: httpx.Request) -> httpx.Response:
    """假装是 qBittorrent：登录给 Ok.，种子列表给 _TORRENTS。"""
    if request.url.path.endswith("/auth/login"):
        return httpx.Response(200, text="Ok.")
    if request.url.path.endswith("/torrents/info"):
        return httpx.Response(200, json=_TORRENTS)
    return httpx.Response(404, text="nope")


@pytest.fixture
def qb_ready(monkeypatch):
    """把 qb 配齐，并把出网换成 MockTransport（conftest 把 qb_url 钉成了死端口）。"""
    monkeypatch.setattr(config.settings, "qb_url", "http://qb.test")
    monkeypatch.setattr(config.settings, "qb_user", "admin")
    monkeypatch.setattr(config.settings, "qb_pass", "pw")
    monkeypatch.setattr(
        qbittorrent,
        "make_client",
        lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
    )


def test_downloading_returns_rows(qb_ready):
    """导入写对之后，这个函数才第一次真的跑起来。"""
    out = asyncio.run(qbittorrent.downloading(limit=3))
    assert isinstance(out, list)
    names = [r["name"] for r in out]
    assert names == ["三体 2023 2160p", "慢的那部"]   # 做完的、暂停的都不算「在下的」
    assert out[0]["progress"] == 0.42 and out[0]["dlspeed"] == 1_000_000
    assert out[0]["eta"] == 600


def test_downloading_respects_limit(qb_ready):
    out = asyncio.run(qbittorrent.downloading(limit=1))
    assert len(out) == 1 and out[0]["name"] == "三体 2023 2160p"


def test_downloading_unconfigured_is_empty(monkeypatch):
    """没配就空列表——不许抛，也不许去打网。"""
    monkeypatch.setattr(config.settings, "qb_url", "")
    assert asyncio.run(qbittorrent.downloading()) == []


def test_now_items_swallows_but_speaks(monkeypatch, caplog):
    """第三份账坏掉时：页面照常出，但日志里要留话。

    这条是上面那个 bug 的护栏。原来这里是 `except Exception: pass`，
    `downloading()` 抛什么都没人知道，卡就那么静悄悄地消失了。
    """

    async def _boom(limit=3):
        raise ModuleNotFoundError("No module named 'seven_deck.adapters.config'")

    monkeypatch.setattr(qbittorrent, "downloading", _boom)
    with caplog.at_level(logging.WARNING, logger="seven_deck.inprogress"):
        out = asyncio.run(inprogress.now_items(limit=6))
    assert isinstance(out, list)                       # 硬规则 3：页面不倒
    assert not [c for c in out if c.get("kind") == "download"]
    assert any("qBittorrent" in r.message for r in caplog.records), [
        r.message for r in caplog.records
    ]


def test_now_items_renders_download_cards(qb_ready):
    """配齐、有在下的任务时，卡真的会出现在「正在进行的」里。"""
    out = asyncio.run(inprogress.now_items(limit=6))
    dl = [c for c in out if c.get("kind") == "download"]
    assert dl and dl[0]["tag"] == "下载" and dl[0]["sub"] == "下载中"
    assert dl[0]["progress"] == 0.42
