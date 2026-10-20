from __future__ import annotations

from ..models import AdapterResult, Signal
from .base import Adapter, get_retry, make_client

GB = 1024**3


def summarize(torrents: list[dict], transfer: dict, free_space: int | None) -> list[Signal]:
    """把种子列表压成几句人话。纯函数，便于单测。"""
    total = len(torrents)
    downloading = [t for t in torrents if (t.get("progress") or 0) < 1]
    dlspeed = sum(t.get("dlspeed") or 0 for t in torrents)
    stalled = [t for t in downloading if (t.get("dlspeed") or 0) == 0]

    signals: list[Signal] = []

    if downloading:
        if stalled:
            worst = max(stalled, key=lambda t: (t.get("progress") or 0))
            pct = round((worst.get("progress") or 0) * 100, 1)
            signals.append(
                Signal(
                    svc="qBittorrent",
                    severity="warn",
                    text=(
                        f"{len(stalled)} 个任务无速度，最靠前的《{worst.get('name', '')[:28]}》"
                        f"停在 {pct}%"
                    ),
                    evidence="torrents/info: progress<1 且 dlspeed==0",
                )
            )
        else:
            signals.append(
                Signal(
                    svc="qBittorrent",
                    severity="info",
                    text=f"{len(downloading)} 个任务下载中，合计 {dlspeed / 1024 / 1024:.1f} MB/s",
                    evidence="torrents/info dlspeed 求和",
                )
            )
    else:
        signals.append(
            Signal(
                svc="qBittorrent",
                severity="ok",
                text=f"{total} 个种子全部完成，当前没有下载任务",
                evidence="torrents/info progress 全为 1",
            )
        )

    if free_space is not None:
        gb = free_space / GB
        signals.append(
            Signal(
                svc="qBittorrent",
                severity="warn" if gb < 50 else "ok",
                text=f"下载盘剩余 {gb:.0f} GB",
                evidence="sync/maindata server_state.free_space_on_disk",
            )
        )

    return signals


class QBittorrentAdapter(Adapter):
    name = "qbittorrent"

    async def run(self) -> AdapterResult:
        st = self.st
        if not (st.qb_url and st.qb_user and st.qb_pass):
            return self.down("未配置 QB_URL / QB_USERNAME / QB_PASSWORD")

        try:
            async with make_client(st) as client:
                login = await client.post(
                    f"{st.qb_url}/api/v2/auth/login",
                    data={"username": st.qb_user, "password": st.qb_pass},
                    headers={"Referer": st.qb_url},
                )
                if login.text.strip() != "Ok.":
                    return self.down(f"登录失败：{login.text.strip()[:40] or login.status_code}")

                torrents = (await get_retry(client, f"{st.qb_url}/api/v2/torrents/info")).json()
                transfer = (await get_retry(client, f"{st.qb_url}/api/v2/transfer/info")).json()

                free_space = None
                try:
                    main = (await client.get(f"{st.qb_url}/api/v2/sync/maindata")).json()
                    free_space = (main.get("server_state") or {}).get("free_space_on_disk")
                except Exception:
                    pass
        except Exception as exc:  # noqa: BLE001
            return self.down(f"{type(exc).__name__}: {exc}")

        return AdapterResult(
            name=self.name,
            ok=True,
            signals=summarize(torrents if isinstance(torrents, list) else [], transfer or {}, free_space),
        )
