"""NBA 今日赛程（读 nba-live 服务的 m3u，decisions/0028）。

只回答一个问题：**今天有没有球看**。数据源是家里已经在跑的那个服务
（`nba-live`，8800 端口），不直接打上游站点——那边要签名、要 Referer 规则，
这套活它已经干好了。

m3u 的频道名形如：

- `NBA 雄鹿 vs 公牛 [04:00 开赛]` —— 未开赛
- `NBA 凯尔特人 vs 尼克斯 [直播中]` —— 正在播

没有比赛的日子文件里只有表头，这时**什么都不说**（简报不硬凑条目）。
"""

from __future__ import annotations

import re
from typing import Any

from ..models import AdapterResult, Signal
from ..registry import service_url
from .base import Adapter, get_retry, make_client

#: 一行频道：tvg-name 里既有对阵也有状态标签
_EXTINF = re.compile(r'^#EXTINF:-1.*?tvg-name="([^"]*)"', re.M)
_TAG = re.compile(r"\[([^\]]+)\]")


def parse_channels(text: str) -> list[dict[str, Any]]:
    """把 m3u 压成 [{name, tag, live}]。纯函数，便于单测。"""
    out: list[dict[str, Any]] = []
    for raw in _EXTINF.findall(text):
        tag = _TAG.search(raw)
        tag_text = tag.group(1).strip() if tag else ""
        name = _TAG.sub("", raw).strip()
        name = re.sub(r"^NBA\s*", "", name).strip()
        if not name:
            continue
        out.append({"name": name, "tag": tag_text, "live": "直播" in tag_text})
    return out


def summarize(channels: list[dict[str, Any]]) -> list[Signal]:
    """规则层：正在直播优先；否则报今天还剩几场、最早几点。没有就闭嘴。"""
    live = [c for c in channels if c.get("live")]
    upcoming = sorted(
        (c for c in channels if "开赛" in str(c.get("tag") or "")),
        key=lambda c: str(c.get("tag") or ""),
    )

    if live:
        rest = f"，另有 {len(upcoming)} 场待开赛" if upcoming else ""
        return [
            Signal(
                svc="NBA",
                severity="info",
                text=f"{len(live)} 场 NBA 正在直播：{live[0]['name']}{rest}",
                evidence="nba.m3u tvg-name 含「直播」",
            )
        ]
    if upcoming:
        first = upcoming[0]
        when = str(first["tag"]).replace("开赛", "").strip()
        more = f"（共 {len(upcoming)} 场）" if len(upcoming) > 1 else ""
        return [
            Signal(
                svc="NBA",
                severity="info",
                text=f"今天 NBA：{first['name']} {when}开赛{more}",
                evidence="nba.m3u tvg-name 含「开赛」",
            )
        ]
    return []


class NbaAdapter(Adapter):
    name = "nba"

    async def run(self) -> AdapterResult:
        st = self.st
        url = getattr(st, "nba_url", "") or service_url("nba")
        if not url:
            return self.down("未配置 NBA_URL，服务清单里也没有 nba")
        try:
            async with make_client(st) as client:
                text = (await get_retry(client, url)).text
        except Exception as exc:  # noqa: BLE001 - 一个服务挂了不能拖垮整页
            return self.down(f"{type(exc).__name__}: {exc}")

        channels = parse_channels(text)
        return AdapterResult(name=self.name, ok=True, signals=summarize(channels))
