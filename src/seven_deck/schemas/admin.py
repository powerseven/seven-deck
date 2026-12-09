"""管理员页面与账号契约（decisions/0087）。"""

from __future__ import annotations

from pydantic import Field

from .common import MyLinkModel, ResponseModel, UserModel
from .deck import ServiceCardModel


class AdminUserModel(UserModel):
    pass


class UserListResponse(ResponseModel):
    ok: bool = True
    users: list[AdminUserModel] = Field(default_factory=list)
    catalog: list[ServiceCardModel] = Field(default_factory=list)
    modules: list[str] = Field(default_factory=list)
    self_only: bool = False


class AdminUserListResponse(UserListResponse):
    pass


class UserResponse(ResponseModel):
    ok: bool = True
    user: UserModel = Field(default_factory=UserModel)


class AccountModel(ResponseModel):
    id: str = ""
    name: str = ""
    role: str = "member"
    last_login: str = ""
    enabled: bool = True


class AccountResponse(ResponseModel):
    ok: bool = True
    account: AccountModel = Field(default_factory=AccountModel)


class BindingModel(ResponseModel):
    """账号中心的一行映射（decisions/0091）。

    `internal_url` 已移除：旧实现把内网地址下发到浏览器（安全修复）。
    需要跳转时页面用 `public_url` + `default_then`，没有公网地址就禁用。
    """

    key: str = ""
    label: str = ""
    binding_key: str = ""
    bound: bool = False
    username: str = ""
    remote_user_id: str = ""
    capability: str = "full"
    required: bool = True
    configured: bool = True
    missing_config: list[str] = Field(default_factory=list)
    status: str = ""
    status_label: str = ""
    last_verified_at: str = ""
    last_used_at: str = ""
    shared: bool = False
    source: str = ""
    needs_repair: bool = False
    default_then: str = ""
    public_url: str = ""
    related: list[dict[str, str]] = Field(default_factory=list)
    valid: bool | None = None


class BindingListResponse(ResponseModel):
    ok: bool = True
    bindings: list[BindingModel] = Field(default_factory=list)
    user: dict | None = None


class AdminLinkListResponse(ResponseModel):
    ok: bool = True
    user: dict = Field(default_factory=dict)
    my_links: list[MyLinkModel] = Field(default_factory=list)


class ServiceUserModel(ResponseModel):
    id: str = ""
    name: str = ""


class ServiceUsersResponse(ResponseModel):
    ok: bool = True
    emby: list[ServiceUserModel] = Field(default_factory=list)
    abs: list[ServiceUserModel] = Field(default_factory=list)


class SSOAppModel(ResponseModel):
    key: str = ""
    label: str = ""
    host: str = ""
    kind: str = ""
    prefix: str = ""
    default_then: str = ""
    capability: str = "full"
    configured: bool = True


class SSOAppsResponse(ResponseModel):
    ok: bool = True
    apps: list[SSOAppModel] = Field(default_factory=list)


class FamilyStepModel(ResponseModel):
    svc: str = ""
    ok: bool = False
    username: str = ""
    remote_uid: str = ""
    reason: str = ""
    token: str = ""
    server_id: str = ""


class FamilyTodoModel(ResponseModel):
    svc: str = ""
    label: str = ""
    why: str = ""
    url: str = ""
    username: str = ""
    password: str = ""


class FamilyProvisionResponse(ResponseModel):
    ok: bool = False
    username: str = ""
    user_id: str = ""
    role: str = ""
    error: str = ""
    hint: str = ""
    steps: list[FamilyStepModel] = Field(default_factory=list)
    rolled_back: list[FamilyStepModel] = Field(default_factory=list)
    secrets_once: dict[str, str] = Field(default_factory=dict)
    todo: list[FamilyTodoModel] = Field(default_factory=list)
    howto: str = ""


class FamilyRemoteModel(ResponseModel):
    svc: str = ""
    remote_uid: str = ""
    ok: bool = False
    reason: str = ""


class FamilyManualModel(ResponseModel):
    svc: str = ""
    why: str = ""


class FamilyDeleteResponse(ResponseModel):
    ok: bool = True
    removed_deck: bool = False
    remote: list[FamilyRemoteModel] = Field(default_factory=list)
    manual: list[FamilyManualModel] = Field(default_factory=list)
