from __future__ import annotations

import asyncio

import httpx

from ..config import Settings
from ..models import AdapterResult


def make_client(st: Settings, **kwargs) -> httpx.AsyncClient:
    opts = {
        "verify": st.verify_tls,
        "timeout": httpx.Timeout(8.0, connect=4.0),
        "follow_redirects": True,
    }
    opts.update(kwargs)
    return httpx.AsyncClient(**opts)


async def get_retry(client: httpx.AsyncClient, url: str, **kwargs) -> httpx.Response:
    """GET 一次失败再试一次。

    NAS 出口偶有瞬时抖动（实测 ABS 一次 ConnectTimeout、下一次 220ms 成功），
    首页不能因为一次抖动就少掉一整类内容。只对连接类错误重试，业务错误照常上抛。
    """
    try:
        return await client.get(url, **kwargs)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout):
        await asyncio.sleep(0.4)
        return await client.get(url, **kwargs)


class Adapter:
    """所有适配器的基类。子类只做「拉取 + 归一化」，异常自己吞掉（见 AGENTS.md 不变量 3）。"""

    name: str = "base"

    def __init__(self, st: Settings) -> None:
        self.st = st

    async def run(self) -> AdapterResult:  # pragma: no cover - 由子类实现
        raise NotImplementedError

    def down(self, reason: str) -> AdapterResult:
        return AdapterResult(name=self.name, ok=False, error=reason)
