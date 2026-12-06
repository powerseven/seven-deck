"""发布令牌服务（decisions/0049/0087）。"""

from __future__ import annotations

from .. import publish_tokens as _impl


def __getattr__(name: str):
    return getattr(_impl, name)
