from __future__ import annotations

from pathlib import Path

import yaml

from .config import ROOT, settings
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


#: 健康探测的 Settings 字段。必需服务只认这里；YAML 只给非必需服务兜底。
_SETTINGS_TARGETS: dict[str, str] = {
    "emby": "emby_url",
    "abs": "abs_url",
    "reader": "reader_url",
    "qbittorrent": "qb_url",
    "moviepilot": "mp_url",
    "tingshu": "ting_url",
    "podcast": "pod_url",
}

#: 账号中心首屏的必需服务：没配置就不能拿 services.yaml 的历史地址去探。
_REQUIRED_TARGETS = frozenset({"emby", "abs", "reader", "qbittorrent", "moviepilot"})


def _yaml_target(row: dict) -> str:
    return str(row.get("internal") or row.get("health") or row.get("url") or "")


def health_targets(path: Path | None = None) -> dict[str, str]:
    """健康探测目标：必需服务从 `Settings` 解析，YAML 只做非必需兜底。

    旧实现无条件读 `services.yaml` 的 `internal`。结果改 `EMBY_URL` 后门户
    仍探旧内网地址，`/api/health/services` 的 `unconfigured` 也永远走不到
    （评审 P1-1）。现在：

    - 必需服务的地址只来自 `Settings`；为空就**不产生目标**，接口据此返回
      `unconfigured`，绝不拿 YAML 的历史内网地址顶替；
    - `TING_URL` / `POD_URL` 实际参与探测（对应 YAML 的 tingshu/podcast）；
    - 其他应用仍允许 YAML 兜底，保持既有巡检覆盖。
    """
    p = path or REGISTRY_PATH
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    out: dict[str, str] = {}
    seen: set[str] = set()
    for r in raw:
        if r.get("group") == "外网":
            continue
        rid = str(r.get("id") or "")
        if not rid:
            continue
        seen.add(rid)
        if rid == "calibre":
            target = settings.effective_calibre_url or _yaml_target(r)
        elif rid in _REQUIRED_TARGETS:
            # 必需服务：只认 Settings。空 = 未配置，不落 YAML 地址。
            target = str(getattr(settings, _SETTINGS_TARGETS.get(rid, ""), "") or "")
        else:
            target = (
                str(getattr(settings, _SETTINGS_TARGETS.get(rid, ""), "") or "")
                or _yaml_target(r)
            )
        if target:
            out[rid] = target.rstrip("/")

    # Settings 里有、但 YAML 没有条目的必需服务/听课入口也要探测。
    for rid, field in _SETTINGS_TARGETS.items():
        if rid in seen:
            continue
        target = str(getattr(settings, field, "") or "")
        if target:
            out[rid] = target.rstrip("/")
    if "calibre" not in out and settings.effective_calibre_url:
        out["calibre"] = settings.effective_calibre_url
    return out
