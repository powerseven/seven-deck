"""个人书架 / 阅读记录契约（decisions/0099）。

请求里的 `progress_percent` 故意声明成 `Any`：`"abc"`、`1.5`、`true` 必须由
service 判成 400（字段错误），而不是在 `read_model()` 阶段变成 422。响应模型
仍是严格的 `int | None`，OpenAPI 的请求类型偏宽是已知取舍。
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from .common import RequestModel, ResponseModel


class BookShelfItemModel(ResponseModel):
    catalog_id: str = ""
    title: str = ""
    author: str = ""
    cover_url: str = ""
    year: int | None = None
    status: str = ""
    progress_percent: int | None = None
    progress_text: str = ""
    note: str = ""
    added_at: str = ""
    updated_at: str = ""
    last_read_at: str | None = None
    availability: str = "active"
    reader_then: str = ""
    reader_deep_link: bool = False
    reader_ready: bool = False
    reader_hint: str = ""


class BookShelfCandidateModel(ResponseModel):
    catalog_id: str = ""
    title: str = ""
    author: str = ""
    cover_url: str = ""
    year: int | None = None
    in_shelf: bool = False


class BookShelfListResponse(ResponseModel):
    ok: bool = True
    count: int = 0
    items: list[BookShelfItemModel] = Field(default_factory=list)


class BookShelfItemResponse(ResponseModel):
    ok: bool = True
    item: BookShelfItemModel = Field(default_factory=BookShelfItemModel)


class BookShelfCandidatesResponse(ResponseModel):
    ok: bool = True
    items: list[BookShelfCandidateModel] = Field(default_factory=list)
    count: int = 0
    total: int = 0
    offset: int = 0
    limit: int = 12
    has_more: bool = False
    freshness: str = ""
    hint: str = ""


class BookShelfAddRequest(RequestModel):
    catalog_id: str = ""
    status: str | None = None
    progress_percent: Any = None
    progress_text: str | None = None
    note: str | None = None


class BookShelfPatchRequest(RequestModel):
    status: str | None = None
    progress_percent: Any = None
    progress_text: str | None = None
    note: str | None = None


class BookShelfRemoveResponse(ResponseModel):
    ok: bool = True
    removed: bool = False
