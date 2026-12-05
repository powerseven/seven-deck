from __future__ import annotations

import asyncio

import httpx

from ..config import Settings
from ..models import AdapterResult, SearchHit
from ..observability import REQUEST_ID_HEADER, current_request_id


def make_client(st: Settings, **kwargs) -> httpx.AsyncClient:
    opts = {
        "verify": st.verify_tls,
        "timeout": httpx.Timeout(8.0, connect=4.0),
        "follow_redirects": True,
    }
    # 只透传关联 ID；绝不把 deck 的 cookie / Authorization 带给上游。
    headers = httpx.Headers(kwargs.pop("headers", None) or {})
    request_id = current_request_id.get()
    if request_id and REQUEST_ID_HEADER not in headers:
        headers[REQUEST_ID_HEADER] = request_id
    if headers:
        opts["headers"] = headers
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


class SearchError(RuntimeError):
    """搜索失败。

    `run()` 把异常吞成 `AdapterResult(ok=False)`；搜索反过来——异常要往上抛，
    让汇总层知道「这个库挂了」，否则「库里没有」和「库连不上」会长得一模一样。
    整次调用不会因此失败，汇总层按来源分别降级。
    """


class AuthError(RuntimeError):
    """代登录失败：账号密码不对、账号被停用等。

    与 WriteError 分开：绑定界面要针对这类错误提示「改密码」，
    而不是「服务挂了」。网络/服务故障仍抛 WriteError。
    """


class WriteError(RuntimeError):
    """写操作失败。

    写操作和搜索一样，失败要明确说出来：写一半失败却报成功，比报错更糟。
    """


class Adapter:
    """所有适配器的基类。子类只做「拉取 + 统一格式」，异常自己吞掉（见 AGENTS.md 硬规则 3）。

    `overrides` 可以传某个人的应用用户 id（如 `{"emby": "<id>"}`），
    让这次拉取对准这个人的账号；不传就是 `.env` 里配置的缺省账号（decisions/0011）。
    """

    name: str = "base"

    def __init__(self, st: Settings, overrides: dict[str, str] | None = None) -> None:
        self.st = st
        self.overrides = overrides or {}

    def user_id(self, service: str, fallback: str) -> str:
        """这类内容该对准谁：绑定了谁就用谁，否则用配置里的缺省账号。"""
        return self.overrides.get(service) or fallback

    async def run(self) -> AdapterResult:  # pragma: no cover - 由子类实现
        raise NotImplementedError

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """按关键词搜索本库。没有搜索能力的适配器返回空列表。"""
        return []

    def down(self, reason: str) -> AdapterResult:
        return AdapterResult(name=self.name, ok=False, error=reason)
