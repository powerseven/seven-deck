"""首页、简报、在途、问答、通知与令牌契约（decisions/0087）。"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from .common import (
    MeUserModel,
    MyLinkModel,
    RequestModel,
    ResponseModel,
    UserModel,
    VisibilityModel,
)


class AskRequest(RequestModel):
    text: str = ""
    engine: str = "auto"


class AskConfirmRequest(RequestModel):
    token: str = ""


class AgentChatRequest(RequestModel):
    text: str = ""
    agent: str = ""


class SummaryRequest(RequestModel):
    url: str = ""
    name: str = ""
    force: bool = False


class NotificationRead(RequestModel):
    pass


class ServiceCardModel(ResponseModel):
    id: str = ""
    name: str = ""
    desc: str = ""
    url: str = ""
    group: str = ""
    mono: str = ""
    color: str = ""
    up: bool | None = None
    external: bool = False


class ResumeCardModel(ResponseModel):
    source: str = ""
    kind: str = ""
    title: str = ""
    subtitle: str = ""
    image_url: str | None = None
    progress: float | None = None
    position_sec: float | None = None
    duration_sec: float | None = None
    deep_link: str = ""
    is_finished: bool = False
    raw_extra: dict[str, Any] = Field(default_factory=dict)


class NowItemModel(ResponseModel):
    kind: str = ""
    src: str = ""
    ref: str = ""
    ep: str = ""
    title: str = ""
    sub: str = ""
    pos: float = 0.0
    dur: float = 0.0
    deep_link: str = ""
    image_url: str = ""
    progress: float = 0.0
    dl: dict[str, Any] | None = None
    tag: str = ""
    lens: str = ""
    unit: str = ""
    ep_total: int = 0
    last: float = 0.0
    source: str = ""
    position_sec: float = 0.0


class AgentModel(ResponseModel):
    key: str = ""
    label: str = ""


class BriefItemModel(ResponseModel):
    svc: str = ""
    severity: str = ""
    text: str = ""
    evidence: str = ""


class BriefDegradedModel(ResponseModel):
    svc: str = ""
    error: str = ""


class BriefModel(ResponseModel):
    generated_at: str = ""
    headline: str = ""
    lead: str = ""
    items: list[BriefItemModel] = Field(default_factory=list)
    degraded: list[BriefDegradedModel] = Field(default_factory=list)
    in_progress: int = 0


class SourceStatusModel(ResponseModel):
    name: str = ""
    ok: bool = False
    items: int = 0
    error: str | None = None


class MetaModel(ResponseModel):
    sources: list[SourceStatusModel] = Field(default_factory=list)
    cached: bool = False


class DeckResponse(ResponseModel):
    ok: bool = True
    user: UserModel = Field(default_factory=UserModel)
    services: list[ServiceCardModel] = Field(default_factory=list)
    resume: list[ResumeCardModel] = Field(default_factory=list)
    now: list[NowItemModel] = Field(default_factory=list)
    agents: list[AgentModel] = Field(default_factory=list)
    brief: BriefModel | None = None
    meta: MetaModel | None = None
    visibility: VisibilityModel = Field(default_factory=VisibilityModel)
    my_links: list[MyLinkModel] = Field(default_factory=list)


class ServicesResponse(ResponseModel):
    ok: bool = True
    services: list[ServiceCardModel] = Field(default_factory=list)


class MeResponse(ResponseModel):
    ok: bool = True
    user: MeUserModel = Field(default_factory=MeUserModel)
    visibility: VisibilityModel | None = None
    my_links: list[MyLinkModel] = Field(default_factory=list)
    modules: list[str] = Field(default_factory=list)


class NotificationEventModel(ResponseModel):
    id: str = ""
    ts: str = ""
    kind: str = ""
    severity: str = "info"
    title: str = ""
    body: str = ""


class NotificationsResponse(ResponseModel):
    events: list[NotificationEventModel] = Field(default_factory=list)
    unread: int = 0
    watching: bool = False


class ReadingItemModel(ResponseModel):
    source: str = ""
    kind: str = ""
    title: str = ""
    subtitle: str = ""
    image_url: str | None = None
    progress: float | None = None
    deep_link: str = ""


class ReadingResponse(ResponseModel):
    ok: bool = False
    reason: str = ""
    authenticated: bool = False
    user: dict[str, Any] | None = None
    recent: list[ReadingItemModel] = Field(default_factory=list)


class TeamDecisionModel(ResponseModel):
    date: str = ""
    title: str = ""
    who: str = ""


class TeamCurrentModel(ResponseModel):
    doing: str = ""
    todo: list[str] = Field(default_factory=list)
    blocked: str = ""


class TeamFeedResponse(ResponseModel):
    ok: bool = True
    decisions: list[TeamDecisionModel] = Field(default_factory=list)
    current: TeamCurrentModel = Field(default_factory=TeamCurrentModel)
    updated_at: str = ""


class SummaryModel(ResponseModel):
    summary: str = ""
    title: str = ""
    description: str = ""
    source: str = ""
    error: str = ""
    fetched_at: float = 0.0
    cached: bool = False


class SummaryResponse(ResponseModel):
    ok: bool = True
    summary: SummaryModel = Field(default_factory=SummaryModel)


class LibraryItemModel(ResponseModel):
    kind: str = ""
    src: str = ""
    ref: str = ""
    ep: str = ""
    title: str = ""
    sub: str = ""
    ep_total: int = 0
    pos: float = 0.0
    dur: float = 0.0
    image_url: str = ""
    deep_link: str = ""
    tag: str = ""
    lens: str = ""
    last: float = 0.0


class LibraryResponse(ResponseModel):
    ok: bool = True
    items: list[LibraryItemModel] = Field(default_factory=list)
    total: int = 0
    ep_total: int = 0
    offset: int = 0
    limit: int = 0
    has_more: bool = False


class NowResponse(ResponseModel):
    ok: bool = True
    items: list[NowItemModel] = Field(default_factory=list)


class SearchHitModel(ResponseModel):
    source: str = ""
    kind: str = ""
    title: str = ""
    subtitle: str = ""
    deep_link: str = ""
    year: int | None = None
    id: str = ""
    image_url: str = ""
    media_type: str = ""


class AskCardModel(ResponseModel):
    """AI 资源卡：只带展示字段，不含上游 token/内网地址（decisions/0088）。"""

    title: str = ""
    subtitle: str = ""
    deep_link: str = ""
    image_url: str = ""
    kind: str = ""
    source: str = ""
    source_label: str = ""


class AskResponse(ResponseModel):
    ok: bool = False
    reply: str = ""
    pending: dict[str, Any] | None = None
    kind: str = ""
    text: str = ""
    target: str = ""
    query: str = ""
    index: int = 0
    soft: bool = False
    preview: dict[str, Any] | None = None
    summary: str = ""
    hits: list[SearchHitModel] = Field(default_factory=list)
    cards: list[AskCardModel] = Field(default_factory=list)
    player: dict[str, Any] | None = None


class AskConfirmResponse(ResponseModel):
    ok: bool = False
    reply: str = ""
    error: dict[str, Any] | None = None


class TokenItemModel(ResponseModel):
    id: str = ""
    label: str = ""
    created: float = 0.0
    last_used: float = 0.0


class TokenListResponse(ResponseModel):
    tokens: list[TokenItemModel] = Field(default_factory=list)


class TokenCreateResponse(ResponseModel):
    ok: bool = True
    token: str = ""
    id: str = ""
    label: str = ""


class SessionItemModel(ResponseModel):
    id: str = ""
    name: str = ""
    role: str = "member"
    bindings: dict[str, str] = Field(default_factory=dict)
    vault: dict[str, bool] = Field(default_factory=dict)
    created: str = ""
    visibility: VisibilityModel | None = None
    my_links: list[MyLinkModel] = Field(default_factory=list)
    active: bool = False


class SessionsResponse(ResponseModel):
    sessions: list[SessionItemModel] = Field(default_factory=list)


class WhoamiResponse(ResponseModel):
    ok: bool = True
    user: str = ""


class AgentStreamEvent(ResponseModel):
    """SSE 帧的形状说明（实际以 text/event-stream 输出）。"""

    t: str = ""
    done: bool = False
    error: str = ""
    start: bool = False


class AgentChatResponse(ResponseModel):
    """R4.3 具名模型：SSE 帧（实际 content-type = text/event-stream）。"""

    start: bool = False
    t: str = ""
    done: bool = False
    error: str = ""
