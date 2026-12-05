"""出网 HTTP 客户端工厂（decisions/0087）。

main 在装配时登记真实工厂；测试可以 monkeypatch 这个模块的 `make_client`。
services 不允许 import main，因此用显式注册而不是反向 import。
"""

from __future__ import annotations

from typing import Any, Callable

from ..adapters.base import make_client as _default

_factory: Callable[..., Any] | None = None


def configure(factory: Callable[..., Any]) -> None:
    global _factory
    _factory = factory


def make_client(st, **kwargs):
    factory = _factory or _default
    return factory(st, **kwargs)
