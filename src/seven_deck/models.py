from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ResumeItem:
    """唯一允许从适配器里传出去的数据格式，见 decisions/0003。"""

    source: str
    kind: str  # video | audio
    title: str
    subtitle: str = ""
    image_url: str | None = None
    progress: float | None = None  # 0..1；None = 该服务不提供，绝不填 0
    position_sec: float | None = None
    duration_sec: float | None = None
    deep_link: str = ""
    is_finished: bool = False
    raw_extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class SearchHit:
    """跨库搜索的统一结果形状（decisions/0007）。

    与 `ResumeItem` 分开：搜索结果没有进度、没有续播语义，
    只有「是什么、在哪、点进去是哪一条」。
    """

    source: str  # emby | abs | calibre
    kind: str  # video | audio | book
    title: str
    subtitle: str = ""
    deep_link: str = ""
    year: int | None = None
    # 该条目在源服务里的 id。写工具要用它，所以搜索结果必须带（decisions/0008）。
    id: str = ""
    # 封面直链（decisions/0021)。emby/abs 免鉴权可行（recon），calibre 要
    # 会话，前端 onerror 降级占位块。
    image_url: str = ""
    # ABS 的条目类型：book / podcast（decisions/0091）。语义检索拿不到时为空，
    # 深链默认按 ting 处理。
    media_type: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Signal:
    svc: str
    severity: str  # warn | info | ok
    text: str
    evidence: str = ""


@dataclass
class AdapterResult:
    name: str
    ok: bool
    items: list[ResumeItem] = field(default_factory=list)
    signals: list[Signal] = field(default_factory=list)
    error: str | None = None
    # 该服务里「停在半途」的条目真实总数。不能从 items 推断——
    # items 只装卡片需要的少数几条，而这个数用于简报里的事实陈述。
    in_progress: int = 0


@dataclass
class CatalogRecord:
    """家庭媒体目录的统一记录（decisions/0098）。

    只允许放各源归一化后的业务字段；上游字段名（Overview/People/media.metadata）
    只能出现在 `adapters/` 里（AGENTS.md 硬规则 2）。
    """

    source: str
    source_item_id: str
    kind: str
    title: str
    original_title: str = ""
    sort_title: str = ""
    subtitle: str = ""
    year: int | None = None
    release_date: str = ""
    overview: str = ""
    series_name: str = ""
    series_sequence: str = ""
    contributors: tuple[dict[str, str], ...] = ()
    genres: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    rating: dict[str, Any] = field(default_factory=dict)
    runtime_sec: int | None = None
    language: str = ""
    region: str = ""
    publisher: str = ""
    identifiers: dict[str, Any] = field(default_factory=dict)
    cover_url: str = ""
    deep_link: str = ""
    deep_link_level: str = "item"
    deep_link_note: str = ""
    parent_source_item_id: str = ""
    library_ids: tuple[str, ...] = ()
    source_rev: str = ""

    @property
    def catalog_id(self) -> str:
        return f"{self.source}:{self.kind}:{self.source_item_id}"


@dataclass
class CatalogFetch:
    """一个源的一次采集结果。

    `complete=False` 表示这次采集有错误；`full_snapshot=False` 表示返回的是
    增量/局部清单（例如 Calibre 按游标只取最近变更），即使采集成功也不能据此
    把未出现的旧条目标 missing。二者都为真时才允许做全量对账。

    `groups` 是**组级/库级**完整性：键是稳定的 scope（Emby `video`/
    `music_album`/`music_track`，ABS `library:<id>`，Calibre `book`），
    值是该组这次是否完整返回。单个媒体组返回 200 空、另一组有数据时，源级
    `complete` 可能仍为真；media_sync 必须按组判断，绝不能把空组的历史条目
    误标 missing / 删 WeKnora 文档（评审 P1-1）。空字典表示适配器没有提供
    组级信息，退回源级语义（旧测试/自定义 fetcher）。

    `invalid_keys` 是适配器已经看到 id、但字段不合法（最常见是标题为空）而
    无法产出的键。它们必须传给 media_sync 的 protected_keys：旧条目保持
    active、WeKnora 文档不删，也不能因为“没出现在 items 里”被标 missing
    （评审 P1-1）。`warnings` 是不致命、但需要在报告里让运维看到的降级
    （例如 Emby 详情补全达到上限），不影响组/源完整性。
    """

    source: str
    items: list[CatalogRecord]
    complete: bool
    next_cursor: str = ""
    errors: list[dict[str, str]] = field(default_factory=list)
    full_snapshot: bool = True
    groups: dict[str, bool] = field(default_factory=dict)
    invalid_keys: set[tuple[str, str]] = field(default_factory=set)
    warnings: list[dict[str, str]] = field(default_factory=list)


@dataclass
class ServiceCard:
    id: str
    name: str
    desc: str
    url: str
    group: str
    mono: str
    color: str
    up: bool | None = None  # None = 未探测
    # 该服务是否在 Lucky 上对外开放（decisions/0071）。公网入口进来的请求
    # 只下发这些卡片；内网直连仍是全量——省得在外面点一张卡片掉进 404。
    external: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
