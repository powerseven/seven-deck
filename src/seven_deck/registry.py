from __future__ import annotations

from pathlib import Path

import yaml

from .config import ROOT
from .models import ServiceCard

REGISTRY_PATH = ROOT / "services.yaml"


def load_services(path: Path | None = None) -> list[ServiceCard]:
    """services.yaml 是唯一数据源，同时驱动卡片与健康探测（见 decisions/0001）。"""
    p = path or REGISTRY_PATH
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    cards: list[ServiceCard] = []
    for row in raw:
        cards.append(
            ServiceCard(
                id=str(row["id"]),
                name=row["name"],
                desc=row.get("desc", ""),
                url=row["url"],
                group=row.get("group", "其他"),
                mono=row.get("mono") or row["name"][:2],
                color=row.get("color") or "#6b7cff",
                # `external: true` = 这条在 Lucky 上对外放开（decisions/0071）
                external=bool(row.get("external") or False),
            )
        )
    return cards


def service_url(service_id: str, path: Path | None = None) -> str:
    """按 id 取服务的对外地址（services.yaml 的 `url` 列）。

    直达链接必须用公网地址；这份清单是唯一出处，避免每个适配器各写一份域名。
    """
    for card in load_services(path):
        if card.id == service_id:
            return card.url.rstrip("/")
    return ""


def health_targets(path: Path | None = None) -> dict[str, str]:
    """探测一律优先用内网地址（`internal`），其次显式 `health`，最后退回 `url`。

    容器就运行在 NAS 上，探测公网域名等于让流量出网再绕回来，
    既慢又会因为 hairpin NAT 偶发失败（实测公网 220ms / 内网 7ms）。
    """
    p = path or REGISTRY_PATH
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    out: dict[str, str] = {}
    for r in raw:
        if r.get("group") == "外网":
            continue
        target = r.get("internal") or r.get("health") or r.get("url")
        if target:
            out[str(r["id"])] = str(target)
    return out
