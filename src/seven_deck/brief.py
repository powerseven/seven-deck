from __future__ import annotations

from datetime import datetime
from typing import Any

from .models import AdapterResult, ResumeItem, Signal

SEVERITY_ORDER = {"warn": 0, "info": 1, "ok": 2}
MAX_ITEMS = 5

DISPLAY_NAME = {
    "emby": "Emby",
    "abs": "Audiobookshelf",
    "calibre": "Calibre-Web",
    "qbittorrent": "qBittorrent",
    "nba": "NBA",
}


def display(name: str) -> str:
    return DISPLAY_NAME.get(name, name)


def build_brief(
    results: list[AdapterResult], resumes: list[ResumeItem], in_progress: int = 0
) -> dict[str, Any]:
    """规则生成，见 decisions/0002。每个数字都必须来自某条 Signal 的 evidence。"""
    signals: list[Signal] = [s for r in results for s in r.signals]
    signals.sort(key=lambda s: SEVERITY_ORDER.get(s.severity, 3))

    down = [r for r in results if not r.ok]
    up = [r for r in results if r.ok]
    warns = [s for s in signals if s.severity == "warn"]

    if down:
        names = "、".join(display(r.name) for r in down)
        lead = f"{names} 连不上，其余数据照常显示。"
    elif warns:
        lead = f"{len(warns)} 处需要看一眼，其余正常。"
    else:
        lead = "所有服务正常，没有需要处理的事。"

    if in_progress:
        lead = f"{in_progress} 个内容停在半途。" + lead

    picked = signals[:MAX_ITEMS]
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "headline": f"{len(up)} / {len(results)} 个数据源在线",
        "lead": lead,
        "items": [
            {
                "svc": s.svc,
                "severity": s.severity,
                "text": s.text,
                "evidence": s.evidence,
            }
            for s in picked
        ],
        "degraded": [{"svc": display(r.name), "error": r.error} for r in down],
    }
