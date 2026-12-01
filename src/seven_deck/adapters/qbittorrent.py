from __future__ import annotations

from typing import Any

from ..models import AdapterResult, SearchHit, Signal
from .base import Adapter, AuthError, WriteError, get_retry, make_client

GB = 1024**3

#: WebUI 登录端点与会话 cookie（recon：前端 scripts/login.js 就是这么登的）
LOGIN_PATH = "/api/v2/auth/login"
SESSION_COOKIE = "SID"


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

    # ── 写操作（decisions/0008）────────────────────────────────────────
    # qBittorrent 的写接口要带登录后的 SID cookie，所以每次写都重新登录一次。

    # ── 巡检事实（decisions/0026）────────────────────────────────────
    # 通知要的是原始事实（谁下完了、盘还剩多少），不是给人看的信号文本。
    # 字段名在这层翻译成内部格式，外面只认 completed / free_space。

    async def facts(self) -> dict[str, Any]:
        """给巡检用：{completed: {hash: 名字}, free_space: int|None}。

        拿不到就抛异常，由调用方决定这一轮跳过（不能因为 qB 挂了整页报警）。
        """
        st = self.st
        if not (st.qb_url and st.qb_user and st.qb_pass):
            return {}
        async with make_client(st) as client:
            await self._login(client)
            torrents = (await get_retry(client, f"{st.qb_url}/api/v2/torrents/info")).json()
            main = (await client.get(f"{st.qb_url}/api/v2/sync/maindata")).json()
        completed = {
            str(t.get("hash", "")): str(t.get("name") or "")
            for t in (torrents if isinstance(torrents, list) else [])
            if (t.get("progress") or 0) >= 1 and t.get("hash")
        }
        free = (main.get("server_state") or {}).get("free_space_on_disk")
        return {"completed": completed, "free_space": free}

    async def _login(self, client) -> None:
        st = self.st
        login = await client.post(
            f"{st.qb_url}/api/v2/auth/login",
            data={"username": st.qb_user, "password": st.qb_pass},
            headers={"Referer": st.qb_url},
        )
        if login.text.strip() != "Ok.":
            raise WriteError(f"qBittorrent 登录失败：{login.text.strip()[:40] or login.status_code}")

    async def get_torrent(self, torrent_hash: str) -> dict:
        """读一个种子的当前状态（预览与写后核对用）。找不到就报错。"""
        st = self.st
        if not (st.qb_url and st.qb_user and st.qb_pass):
            raise WriteError("未配置 QB_URL / QB_USERNAME / QB_PASSWORD")
        try:
            async with make_client(st) as client:
                await self._login(client)
                resp = await get_retry(
                    client, f"{st.qb_url}/api/v2/torrents/info", params={"hashes": torrent_hash}
                )
                resp.raise_for_status()
                rows = resp.json()
        except WriteError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise WriteError(f"读种子失败：{type(exc).__name__}: {exc}") from exc
        if not rows:
            raise WriteError(f"找不到这个种子：{torrent_hash}")
        row = rows[0]
        return {
            "hash": row.get("hash"),
            "name": row.get("name"),
            "state": row.get("state"),
            "progress": row.get("progress"),
            "size": row.get("size"),
        }

    def _pause_names(self, version: str, paused: bool) -> list[str]:
        """qBittorrent 5.x 把 `pause` / `resume` 改名成 `stop` / `start`（实测 v5.1.4）。

        返回候选动作名，按可能性排序。
        **两个候选的语义必须一致**——不能把 `resume` 混进「暂停」的候选里，
        否则第一个 404 之后会「暂停」失败反而把种子恢复了。
        另外**不要用空 hash 去探路由**：`hashes` 为空会被当成「全部种子」，等于一键暂停。
        """
        primary = "stop" if paused else "start"
        legacy = "pause" if paused else "resume"
        digits = version.lstrip("v").split(".")[0]
        if digits.isdigit() and int(digits) >= 5:
            return [primary, legacy]
        if digits.isdigit():
            return [legacy, primary]
        return [primary, legacy]

    async def set_paused(self, torrent_hash: str, paused: bool) -> str:
        """暂停 / 恢复做种。写的是绝对状态，重复执行结果一样。

        注意两点：
        1. qBittorrent 对**不存在的 hash** 也返回 200（静默忽略），
           所以写完必须再读一次状态核对，不能只看 HTTP 码。
        2. 路由名按版本选；404 说明这个版本的接口不叫这个名字，换另一个再试。
        """
        st = self.st
        action = "?"
        try:
            async with make_client(st) as client:
                await self._login(client)
                try:
                    version = (await client.get(f"{st.qb_url}/api/v2/app/version")).text.strip()
                except Exception:  # noqa: BLE001 - 读不到版本就按老接口试
                    version = ""
                for name in self._pause_names(version, paused):
                    resp = await client.post(
                        f"{st.qb_url}/api/v2/torrents/{name}", data={"hashes": torrent_hash}
                    )
                    if resp.status_code != 404:
                        resp.raise_for_status()
                        action = name
                        break
                else:
                    raise WriteError(
                        "qBittorrent 返回 404：暂停/恢复接口不存在，或这个 hash 找不到"
                    )
        except WriteError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise WriteError(f"{action} 失败：{type(exc).__name__}: {exc}") from exc
        return action


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 qBittorrent，返回它的 SID 会话值。"""
    url = getattr(st, "qb_url", "")
    if not url:
        raise WriteError("未配置 QB_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(
                f"{url}{LOGIN_PATH}",
                data={"username": username, "password": password},
                headers={"Referer": f"{url}/"},
            )
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 qBittorrent：{type(exc).__name__}: {exc}") from exc
    if resp.status_code == 403:
        raise AuthError("qBittorrent 拒绝了这次登录（可能同 IP 登录次数过多）")
    if resp.status_code != 200:
        raise WriteError(f"qBittorrent 登录返回 HTTP {resp.status_code}")
    sid = ""
    for raw in resp.headers.get_list("set-cookie"):
        if raw.startswith(SESSION_COOKIE + "="):
            sid = raw.split(";", 1)[0].split("=", 1)[1]
    if not sid:
        # 老版本把 sid 放在响应头 X-SID
        sid = resp.headers.get("X-SID", "")
    if not sid:
        raise WriteError("qBittorrent 登录后没拿到 SID 会话")
    return {"token": sid, "user_id": username, "server_id": ""}


async def check_session(st: object, token: str, user_id: str = "") -> bool:
    """这份 SID 还认不认：带它读一次版本信息，200 即有效。"""
    url = getattr(st, "qb_url", "")
    if not (url and token):
        return False
    async with make_client(st) as client:
        resp = await client.get(
            f"{url}/api/v2/app/version",
            headers={"Cookie": f"{SESSION_COOKIE}={token}"},
        )
    return resp.status_code == 200


async def downloading(limit: int = 3) -> list[dict[str, Any]]:
    """正在下（progress<1）的种子，给「正在进行的」（decisions/0045）。

    独立小函数而不是复用 run()/facts()：那里为巡检服务（做整包状态），
    这里只要几行清单。服务没配/挂了就空列表——少了这样的卡，页面不能倒。
    """
    from ..config import settings as _cfg

    st = _cfg
    if not (st.qb_url and st.qb_user and st.qb_pass):
        return []
    try:
        adapter = QBittorrentAdapter(st)
        async with make_client(st) as client:
            await adapter._login(client)
            torrents = (await get_retry(client, f"{st.qb_url}/api/v2/torrents/info")).json()
        rows = [
            t for t in (torrents if isinstance(torrents, list) else [])
            if (t.get("progress") or 0) < 1 and not (t.get("state") or "").startswith("paused")
        ]
        rows.sort(key=lambda t: -(t.get("dlspeed") or 0))
        return [
            {
                "name": str(t.get("name") or "")[:120],
                "progress": round(float(t.get("progress") or 0), 3),
                "dlspeed": int(t.get("dlspeed") or 0),
                "eta": int(t.get("eta") or 0),
            }
            for t in rows[: max(1, limit)]
        ]
    except Exception:  # noqa: BLE001 - 下载没戏就这一块空着
        return []
