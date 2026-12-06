"""批注服务（decisions/0070/0087）。"""

from __future__ import annotations

from .. import annotations as _impl

AnnotationError = _impl.AnnotationError


def __getattr__(name: str):
    return getattr(_impl, name)
