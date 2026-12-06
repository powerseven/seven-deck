"""应用凭据服务（decisions/0085/0087）：API 只经过这里访问 vault。"""

from __future__ import annotations

from .. import vault as _impl

VaultError = _impl.VaultError
SERVICES = _impl.SERVICES


def __getattr__(name: str):
    return getattr(_impl, name)
