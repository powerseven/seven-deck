from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class ResumeItem:
    """唯一允许穿过适配器边界的数据形状，见 decisions/0003。"""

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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
