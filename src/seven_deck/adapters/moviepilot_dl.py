"""MoviePilot 找片与加下载（decisions/0038）。

只做两件事：

1. **搜资源**：`GET /api/v1/search/title?keyword=…` → 候选（体积/做种/站点/免费/链接）；
2. **加下载**：`POST /api/v1/download/add`，**默认只预览**，`apply=true` 才真的加。

凭据复用成员在 deck 里绑定的 MoviePilot 账号（`vault`，0012/0016 已经在用），
不额外存密码。候选按人缓存 10 分钟，`add_download` 用序号指回完整种子信息。
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from .. import users, vault
from ..audit import record
from ..config import settings
from .base import WriteError, make_client

SEARCH_PATH = "/api/v1/search/title"
ADD_PATH = "/api/v1/download/add"
TOKEN_PATH = "/api/v1/login/access-token"

_RESULT_TTL = 600
_token_cache: dict[str, tuple[float, str]] = {}
_results: dict[str, tuple[float, list[dict[str, Any]]]] = {}

_PIX = re.compile(r"\b(2160p|1080p|720p|480p)\b", re.I)


# ── 凭据与令牌 ─────────────────────────────────────────────────────

def _owner_uid(actor: str = "") -> str:
    """用谁的 MoviePilot 账号：先看当前成员，没有就找一个绑过 MP 的人（通常是管理员）。"""
    if actor:
        user = users.find_user(actor)
        if user and vault.has(str(user["id"]), "moviepilot"):
            return str(user["id"])
    for user in users.list_users():
        uid = str(user.get("id") or "")
        if uid and vault.has(uid, "moviepilot"):
            return uid
    raise WriteError("还没有人绑定 MoviePilot 账号：点卡片上的钥匙绑一次，我才能搜片")


async def _token(uid: str) -> str:
    now = time.time()
    hit = _token_cache.get(uid)
    if hit and hit[0] > now:
        return hit[1]
    cred = vault.get_credential(uid, "moviepilot")
    if not cred or not cred.get("password"):
        raise WriteError("MoviePilot 凭据不完整，重新绑一次")
    async with make_client(settings, timeout=15.0, follow_redirects=False) as client:
        resp = await client.post(
            f"{settings.mp_url}{TOKEN_PATH}",
            data={"username": cred["username"], "password": cred["password"]},
        )
    if resp.status_code != 200:
        raise WriteError(f"MoviePilot 登录失败（{resp.status_code}）")
    token = str(resp.json().get("access_token") or "")
    if not token:
        raise WriteError("MoviePilot 没回令牌")
    _token_cache[uid] = (now + 1800, token)
    return token


async def _request(method: str, path: str, token: str, **kwargs) -> Any:
    """单独包一层，测试可以替换（真实实现就是 httpx）。"""
    async with make_client(settings, timeout=40.0, follow_redirects=False) as client:
        resp = await client.request(
            method, f"{settings.mp_url}{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs
        )
    if resp.status_code != 200:
        raise WriteError(f"MoviePilot 返回 {resp.status_code}")
    return resp.json()


# ── 搜资源 ─────────────────────────────────────────────────────────

def _normalize(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for i, item in enumerate(items, 1):
        t = item.get("torrent_info") or {}
        title = str(t.get("title") or "")
        size = float(t.get("size") or 0)
        if not title or not size:
            continue
        pix = _PIX.search(title)
        out.append(
            {
                "index": len(out) + 1,
                "title": title,
                "size_gb": round(size / 1024**3, 1),
                "seeders": int(t.get("seeders") or 0),
                "site": str(t.get("site_name") or ""),
                "resolution": pix.group(1) if pix else "",
                "free": str(t.get("volume_factor") or "") == "free",
                "torrent": t,
            }
        )
    return out


async def search(keyword: str, actor: str = "", limit: int = 8) -> dict[str, Any]:
    uid = _owner_uid(actor)
    token = await _token(uid)
    data = await _request("GET", SEARCH_PATH, token, params={"keyword": keyword})
    rows = _normalize((data or {}).get("data") or [])[: max(1, min(limit, 20))]
    _results[uid] = (time.time(), rows)
    if not rows:
        return {"ok": True, "query": keyword, "count": 0, "candidates": [], "note": "没搜到资源"}
    return {
        "ok": True,
        "query": keyword,
        "count": len(rows),
        "candidates": [
            {k: r[k] for k in ("index", "title", "size_gb", "seeders", "site", "resolution", "free")}
            for r in rows
        ],
    }


# ── 加下载（默认预览）──────────────────────────────────────────────

def _pick(uid: str, index: int) -> dict[str, Any]:
    hit = _results.get(uid)
    if not hit or time.time() - hit[0] > _RESULT_TTL:
        raise WriteError("搜索结果过期了，重新搜一次再选")
    for row in hit[1]:
        if row["index"] == index:
            return row
    raise WriteError(f"没有第 {index} 个候选")


async def add(index: int, actor: str = "", apply: bool = False) -> dict[str, Any]:
    uid = _owner_uid(actor)
    row = _pick(uid, index)
    preview = {
        "ok": True,
        "applied": False,
        "tool": "add_download",
        "before": {"下载任务": "无"},
        "after": {
            "标题": row["title"],
            "体积": f"{row['size_gb']} GB",
            "站点": row["site"],
            "做种": row["seeders"],
        },
        "note": "这次只是预览，什么都没加。确认后加 apply=true 才会真的进下载器。",
    }
    if not apply:
        return preview

    token = await _token(uid)
    torrent = row["torrent"]
    payload = {
        "torrent_in": torrent,
        "media_source": torrent.get("media_source"),
        "media_id": torrent.get("media_id"),
        "allow_unrecognized": True,
    }
    data = await _request("POST", ADD_PATH, token, json=payload)
    if not (data or {}).get("success"):
        raise WriteError(f"MoviePilot 没接这个任务：{(data or {}).get('message')}")
    download_id = ((data.get("data") or {}).get("download_id")) or ""
    record(
        "add_download",
        {"index": index, "title": row["title"], "site": row["site"], "size_gb": row["size_gb"]},
        {"download_id": download_id},
        user=actor,
    )
    return {
        "ok": True,
        "applied": True,
        "tool": "add_download",
        "before": preview["before"],
        "after": preview["after"],
        "download_id": download_id,
        "note": "已经进 MoviePilot 的下载队列。",
    }
