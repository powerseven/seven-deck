"""公共契约：请求/响应基类、错误信封与用户/可见性模型（decisions/0087）。"""

from __future__ import annotations


from pydantic import BaseModel, ConfigDict, Field


class RequestModel(BaseModel):
    """写接口的请求基类：旧客户端多传字段忽略，数字按旧代码习惯转字符串。"""

    model_config = ConfigDict(extra="ignore", coerce_numbers_to_str=True)


class ResponseModel(BaseModel):
    """读接口响应基类：只用于 OpenAPI/契约，运行时 handler 仍返回 JSONResponse。

    `extra="ignore"` 让 schema 不再退化成 `additionalProperties: true`；运行时
    字段必须显式建模，测试会用真实响应做递归 key 子集校验。
    """

    model_config = ConfigDict(extra="ignore")


class JsonObject(BaseModel):
    """仅保留给动态 MCP/文档场景；业务 200 不得使用。"""

    model_config = ConfigDict(extra="ignore")


class ErrorBody(BaseModel):
    code: str
    message: str


class ErrorEnvelope(BaseModel):
    ok: bool = False
    error: ErrorBody
    request_id: str


class OkResponse(ResponseModel):
    ok: bool = True


class LegacyError(BaseModel):
    error: str
    hint: str = ""


class ValidationIssueModel(BaseModel):
    loc: list[str | int] = Field(default_factory=list)
    msg: str = ""
    type: str = ""


class LegacyValidationError(BaseModel):
    detail: list[ValidationIssueModel] = Field(default_factory=list)


class MyLinkModel(ResponseModel):
    id: str = ""
    name: str = ""
    url: str = ""


class VisibilityModel(ResponseModel):
    modules: list[str] = Field(default_factory=list)
    services: list[str] | None = None
    ext: list[str] | None = None
    #: 可见性结构版本；用于历史用户补默认模块时保持幂等（评审 P1-1）。
    modules_rev: int = 0


class VaultStatusModel(ResponseModel):
    """本人某个应用的绑定状态：只回账号名，绝不回密码/token。"""

    username: str = ""


class UserModel(ResponseModel):
    id: str = ""
    name: str = ""
    role: str = "member"
    bindings: dict[str, str] = Field(default_factory=dict)
    vault: dict[str, bool] = Field(default_factory=dict)
    created: str = ""
    visibility: VisibilityModel | None = None
    my_links: list[MyLinkModel] = Field(default_factory=list)
    last_login: str = ""
    enabled: bool = True


class MeUserModel(UserModel):
    """`/api/me` 的本人视图：vault 展开成账号名，而不是其它接口的布尔摘要。"""

    vault: dict[str, VaultStatusModel | None] = Field(default_factory=dict)
