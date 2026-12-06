"""登录、账号、可见性与绑定请求模型（decisions/0087）。"""

from __future__ import annotations

from pydantic import Field

from .common import RequestModel


class LoginRequest(RequestModel):
    # 缺失/空值交给 handler 返回原来的 401；只有类型不兼容才 422。
    name: str = ""
    password: str = ""


class PasswordChangeRequest(RequestModel):
    old: str = ""
    new: str = ""


class SwitchRequest(RequestModel):
    id: str = ""


class TokenCreate(RequestModel):
    label: str = ""


class ModuleUpdate(RequestModel):
    modules: list[str] | None = None


class ExtUpdate(RequestModel):
    ext: list[str] | None = None


class LinkCreate(RequestModel):
    name: str = ""
    url: str = ""


class LinkUpdate(RequestModel):
    name: str | None = None
    url: str | None = None


class AdminPasswordReset(RequestModel):
    password: str = ""


class RoleUpdate(RequestModel):
    role: str = ""


class UserCreate(RequestModel):
    name: str = ""
    password: str = ""
    role: str = "member"


class UserPatch(RequestModel):
    password: str | None = None
    bindings: dict[str, str] | None = None


class VisibilityUpdate(RequestModel):
    visibility: dict | None = None


class FamilyProvisionRequest(RequestModel):
    name: str = ""
    role: str = "member"


class BindingCreate(RequestModel):
    username: str = ""
    password: str = ""


class HandoffRequest(RequestModel):
    then: str = ""


class BindingCheck(RequestModel):
    svc: str = ""


class LoginResponse(RequestModel):
    ok: bool = True
    user: dict = Field(default_factory=dict)
