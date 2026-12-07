"""个人书架与阅读记录契约（decisions/0097）。"""

from __future__ import annotations

from pydantic import Field, StrictInt, StrictStr

from .common import RequestModel, ResponseModel


class BookshelfAdd(RequestModel):
    book_id: str = ""


class ReadingRecordUpsert(RequestModel):
    """类型错误稳定变 422；值域（0–100 / ≤2000）由服务层返回 400。

    `progress` 必填：PUT 是整体覆盖语义。若给默认值，空 body / 只带 note 的
    请求会静默把已有进度清成 0（评审 P2-3）。
    """

    progress: StrictInt
    note: StrictStr = ""


class RecordStateModel(ResponseModel):
    progress: int = 0
    note: str = ""
    created_at: float = 0
    updated_at: float = 0


class BookshelfItemModel(ResponseModel):
    book_id: str = ""
    title: str = ""
    author: str = ""
    cover_url: str = ""
    read_then: str = ""
    read_url: str = ""
    available: bool | None = None
    added_at: float = 0
    record: RecordStateModel | None = None


class BookshelfListResponse(ResponseModel):
    ok: bool = True
    items: list[BookshelfItemModel] = Field(default_factory=list)
    total: int = 0
    offset: int = 0
    limit: int = 50
    has_more: bool = False
    degraded: bool = False


class BookshelfItemResponse(ResponseModel):
    ok: bool = True
    item: BookshelfItemModel = Field(default_factory=BookshelfItemModel)


class CandidateModel(ResponseModel):
    book_id: str = ""
    title: str = ""
    author: str = ""
    cover_url: str = ""
    on_shelf: bool = False


class CandidateListResponse(ResponseModel):
    ok: bool = True
    items: list[CandidateModel] = Field(default_factory=list)
    total: int = 0
    offset: int = 0
    limit: int = 20
    has_more: bool = False


class ReadingRecordItemModel(ResponseModel):
    book_id: str = ""
    title: str = ""
    author: str = ""
    cover_url: str = ""
    progress: int = 0
    note: str = ""
    created_at: float = 0
    updated_at: float = 0


class ReadingRecordListResponse(ResponseModel):
    ok: bool = True
    items: list[ReadingRecordItemModel] = Field(default_factory=list)
    total: int = 0
    offset: int = 0
    limit: int = 50
    has_more: bool = False


class ReadingRecordResponse(ResponseModel):
    ok: bool = True
    record: ReadingRecordItemModel = Field(default_factory=ReadingRecordItemModel)
