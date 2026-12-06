"""跨应用 handoff 票据服务（decisions/0017/0085/0087）。"""

from __future__ import annotations

from .. import handoff as _impl

__all__ = ["issue", "consume"]


def issue(*args, **kwargs):
    return _impl.issue(*args, **kwargs)


def consume(*args, **kwargs):
    return _impl.consume(*args, **kwargs)
