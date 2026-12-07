"""健康检查与版本契约（decisions/0087）。"""

from __future__ import annotations

from pydantic import Field

from .common import ResponseModel


class HealthDBModel(ResponseModel):
    ok: bool = True
    version: int | None = None
    journal_mode: str | None = None
    integrity: str | None = None
    error: str | None = None


class HealthResponse(ResponseModel):
    ok: bool = True
    version: str = ""
    mcp: bool = False
    db: HealthDBModel = Field(default_factory=HealthDBModel)


class VersionResponse(ResponseModel):
    hash: str = ""
    built: str = ""
    size: int = 0
    uptime: str = ""


class ServiceStatusModel(ResponseModel):
    id: str = ""
    name: str = ""
    status: str = ""
    checked_at: str = ""
    required: bool = False


class ServiceHealthResponse(ResponseModel):
    ok: bool = True
    up: dict[str, bool] = Field(default_factory=dict)
    services: list[ServiceStatusModel] = Field(default_factory=list)
    checked_at: str = ""
    error: str = ""


class SSOHealthStep(ResponseModel):
    step: str = ""
    ok: bool = False
    detail: str = ""
    hint: str = ""


class SSOHealthResponse(ResponseModel):
    ok: bool = False
    steps: list[SSOHealthStep] = Field(default_factory=list)


class BootstrapStatusResponse(ResponseModel):
    has_users: bool = False


class HealthServicesResponse(ServiceHealthResponse):
    """R4.3 具名模型：/api/health/services 的服务健康表。"""
