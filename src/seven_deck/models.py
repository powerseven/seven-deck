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
    # ABS 的条目类型：book / podcast（decisions/0088）。语义检索拿不到时为空，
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
