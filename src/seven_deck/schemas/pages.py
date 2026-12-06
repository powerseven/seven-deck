"""发布页与发布令牌契约（decisions/0048/0049/0087）。"""

from __future__ import annotations

from pydantic import Field

from .common import RequestModel, ResponseModel


class PagePublish(RequestModel):
    title: str = ""
    slug: str = ""
    html: str = ""
    public: bool = False


class PublishTokenCreate(RequestModel):
    label: str = ""


class PageItemModel(ResponseModel):
    slug: str = ""
    title: str = ""
    public: bool = False
    created: float = 0.0
    bytes: int = 0
    updated: float = 0.0


class TrashedPageModel(ResponseModel):
    trashed: str = ""
    title: str = ""


class PageListResponse(ResponseModel):
    ok: bool = True
    count: int = 0
    pages: list[PageItemModel] = Field(default_factory=list)
    items: list[TrashedPageModel] = Field(default_factory=list)


class PublishResponse(ResponseModel):
    ok: bool = True
    slug: str = ""
    title: str = ""
    public: bool = False
    bytes: int = 0
    replaced: bool = False
    url: str = ""
    abs_url: str = ""
    hint: str = ""
    error: str = ""


class PublishTokenModel(ResponseModel):
    id: str = ""
    label: str = ""
    created: float = 0.0
    last_used: float = 0.0


class PublishTokenListResponse(ResponseModel):
    ok: bool = True
    count: int = 0
    tokens: list[PublishTokenModel] = Field(default_factory=list)


class PublishTokenCreateResponse(ResponseModel):
    ok: bool = True
    id: str = ""
    label: str = ""
    token: str = ""
    hint: str = ""


class PublishTokenRevokeResponse(ResponseModel):
    ok: bool = True
    error: str = ""


class PageDeleteResponse(ResponseModel):
    ok: bool = True
    slug: str = ""
    trashed: str = ""


class PageRestoreResponse(ResponseModel):
    ok: bool = True
    slug: str = ""
    restored: str = ""
