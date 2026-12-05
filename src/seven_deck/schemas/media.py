"""收藏、批注、播放器与最近播放契约（decisions/0087）。"""

from __future__ import annotations

from pydantic import Field

from .common import RequestModel, ResponseModel


class BookmarkCreate(RequestModel):
    name: str = ""
    url: str = ""
    desc: str = ""


class BookmarkUpdate(RequestModel):
    name: str | None = None
    url: str | None = None
    desc: str | None = None


class AnnotationItem(RequestModel):
    id: str = ""
    cfi: str = ""
    text: str = ""
    note: str = ""
    type: str = "highlight"
    color: str = "#ffd84d"
    index: int = 0
    created: int = 0
    updated: int = 0


class AnnotationsReplace(RequestModel):
    items: list[AnnotationItem] = Field(default_factory=list)


class PlayerHistoryCreate(RequestModel):
    src: str = ""
    ref: str = ""
    ep: str = ""
    title: str = ""
    sub: str = ""


class PlayerPositionUpdate(RequestModel):
    src: str = ""
    ref: str = ""
    ep: str = ""
    position: float | str = 0.0
    duration: float | str = 0.0
    title: str = ""
    sub: str = ""
    done: bool | str = False


class PlayerProgressUpdate(RequestModel):
    position: float | str = 0.0
    duration: float | str = 0.0
    episode: str = ""


class BookmarkItem(ResponseModel):
    id: str = ""
    name: str = ""
    url: str = ""
    desc: str = ""
    builtin: bool = False
    created: int = 0
    updated: int = 0
    mono: str = ""
    color: str = ""
    summary: str = ""
    summary_source: str = ""


class BookmarkListResponse(ResponseModel):
    ok: bool = True
    bookmarks: list[BookmarkItem] = Field(default_factory=list)


class BookmarkResponse(ResponseModel):
    ok: bool = True
    bookmark: BookmarkItem = Field(default_factory=BookmarkItem)


class AnnotationModel(ResponseModel):
    id: str = ""
    cfi: str = ""
    text: str = ""
    note: str = ""
    type: str = "highlight"
    color: str = ""
    index: int = 0
    created: int = 0
    updated: int = 0


class AnnotationsResponse(ResponseModel):
    ok: bool = True
    items: list[AnnotationModel] = Field(default_factory=list)


class AnnotationSaveResponse(ResponseModel):
    ok: bool = True
    count: int = 0


class PlayItemModel(ResponseModel):
    ts: str = ""
    t: float = 0.0
    src: str = ""
    ref: str = ""
    ep: str = ""
    title: str = ""
    sub: str = ""


class PlayerHistoryResponse(ResponseModel):
    ok: bool = True
    items: list[PlayItemModel] = Field(default_factory=list)


class PlayerHistorySaveResponse(ResponseModel):
    ok: bool = True
    recorded: bool = False
    error: str = ""


class PlayPositionResponse(ResponseModel):
    ok: bool = True
    saved: bool = False
    pos: float = 0.0
    error: str = ""


class ResumeEntryModel(ResponseModel):
    ts: str = ""
    t: float = 0.0
    src: str = ""
    ref: str = ""
    ep: str = ""
    pos: float = 0.0
    dur: float = 0.0
    title: str = ""
    sub: str = ""


class PlayerResumeResponse(ResponseModel):
    ok: bool = True
    item: ResumeEntryModel | None = None


class PlayerTrackModel(ResponseModel):
    index: int = 0
    dur: float = 0.0
    arr: str = ""


class PlayerResolveResponse(ResponseModel):
    ok: bool = False
    error: str = ""
    total: int = 0
    current_sec: float = 0.0
    can_sync: bool = False
    tracks: list[PlayerTrackModel] = Field(default_factory=list)


class PlayerLyricsResponse(ResponseModel):
    ok: bool = False
    error: str = ""
    lines: list[tuple[float, str]] = Field(default_factory=list)


class PlayerProgressResponse(ResponseModel):
    ok: bool = True
    saved: bool = False
    note: str = ""
    error: str = ""


class MyPasswordResponse(ResponseModel):
    ok: bool = True
    svc: str = ""
    username: str = ""
    password: str = ""


class PlayerSpotSaveResponse(PlayPositionResponse):
    """R4.3 具名模型：页内续播位置保存。"""
