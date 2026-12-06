"""SSO 绑定/handoff 契约（decisions/0087）。"""

from __future__ import annotations

from pydantic import Field

from .common import RequestModel, ResponseModel, VaultStatusModel


class BindingCreate(RequestModel):
    username: str = ""
    password: str = ""


class BindingCheck(RequestModel):
    svc: str = ""


class HandoffRequest(RequestModel):
    then: str = ""


class BindCredentialModel(ResponseModel):
    key: str = ""
    label: str = ""
    bound: bool = False
    username: str = ""
    internal_url: str = ""


class BindStatusResponse(ResponseModel):
    ok: bool = True
    bind: dict[str, VaultStatusModel | None] = Field(default_factory=dict)


class BindResponse(ResponseModel):
    ok: bool = True
    bind: dict[str, VaultStatusModel | None] = Field(default_factory=dict)
    removed: bool = False


class HandoffResponse(ResponseModel):
    ok: bool = True
    url: str = ""
