"""外网收藏（decisions/0015）。

首页那块「外网收藏」原先只是 `services.yaml` 里写死的一串链接——全家共用、
不能改、也没有一句话说明「这站是干嘛的」。这一版把它做成真的收藏夹：

- **内置默认**：`services.yaml` 里 group=外网 的那些（全家都看得到，删不掉）；
- **各人的收藏**：每人自己加的，只给自己看（跟 0011 的「各看各的」一致），
  可以改、可以删。

存 `.data/bookmarks.json`，按 deck 用户 id 分组。写入是原子的，权限 0600。
"""

from __future__ import annotations

import json
import os
import secrets
import time
from typing import Any
from urllib.parse import urlparse

from .audit import data_dir
from .registry import load_services

_FILE = data_dir() / "bookmarks.json"

MAX_NAME = 40
MAX_DESC = 120
MAX_URL = 500
BUILTIN_GROUP = "外网"


class BookmarkError(ValueError):
    """收藏条目不合法（名字空、网址不是 http(s)、太长……）。"""


# ── 存盘 ────────────────────────────────────────────────────────────────

def _load() -> dict[str, dict[str, Any]]:
    if not _FILE.exists():
        return {}
    try:
        raw = json.loads(_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(data: dict[str, Any]) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_FILE)
    try:
        os.chmod(_FILE, 0o600)
    except OSError:  # noqa: BLE001 - 某些挂载点改不了就别挡道
        pass


# ── 校验 ────────────────────────────────────────────────────────────────

def check_url(url: str) -> str:
    """只收公网 http(s) 网址。抓摘要时还要再查一次 IP（summaries.py）。"""
    u = (url or "").strip()
    if not u:
        raise BookmarkError("网址不能为空")
    if len(u) > MAX_URL:
        raise BookmarkError(f"网址太长了（上限 {MAX_URL} 字符）")
    p = urlparse(u)
    if p.scheme not in ("http", "https"):
        raise BookmarkError("网址得是 http:// 或 https:// 开头")
    if not p.netloc:
        raise BookmarkError("网址不完整")
    return u


def _clean_text(value: str, limit: int, field: str) -> str:
    text = " ".join((value or "").split())
    if len(text) > limit:
        raise BookmarkError(f"{field}太长了（上限 {limit} 字）")
    return text


# ── 读 ──────────────────────────────────────────────────────────────────

def builtin() -> list[dict[str, Any]]:
    """内置默认：services.yaml 里「外网」组的那几条。"""
    out: list[dict[str, Any]] = []
    for card in load_services():
        if (card.group or "") != BUILTIN_GROUP:
            continue
        out.append(
            {
                "id": f"builtin:{card.id}",
                "name": card.name or "",
                "url": card.url or "",
                "desc": card.desc or "",
                "builtin": True,
                "mono": card.mono or "",
                "color": card.color or "",
            }
        )
    return out


def mine(uid: str) -> list[dict[str, Any]]:
    """这个人自己加的收藏。"""
    rows = (_load().get(uid) or {})
    items = list(rows.values())
    items.sort(key=lambda b: b.get("created", 0))
    return items


def list_for(uid: str) -> list[dict[str, Any]]:
    """内置 + 自建。顺序：内置在前，自建按添加时间。"""
    return builtin() + mine(uid)


def get(uid: str, bid: str) -> dict[str, Any] | None:
    return (_load().get(uid) or {}).get(bid)


# ── 写 ──────────────────────────────────────────────────────────────────

def add(uid: str, name: str, url: str, desc: str = "") -> dict[str, Any]:
    if not uid:
        raise BookmarkError("没有登录用户")
    title = _clean_text(name, MAX_NAME, "名字")
    if not title:
        raise BookmarkError("名字不能为空")
    link = check_url(url)
    note = _clean_text(desc, MAX_DESC, "备注")
    data = _load()
    rows = data.setdefault(uid, {})
    bid = "bm_" + secrets.token_hex(6)
    item = {
        "id": bid,
        "name": title,
        "url": link,
        "desc": note,
        "builtin": False,
        "created": int(time.time()),
        "updated": int(time.time()),
    }
    rows[bid] = item
    _save(data)
    return item


def update(uid: str, bid: str, name: str | None = None, url: str | None = None,
           desc: str | None = None) -> dict[str, Any]:
    data = _load()
    rows = data.get(uid) or {}
    item = rows.get(bid)
    if item is None:
        raise BookmarkError("没有这条收藏")
    if name is not None:
        title = _clean_text(name, MAX_NAME, "名字")
        if not title:
            raise BookmarkError("名字不能为空")
        item["name"] = title
    if url is not None:
        item["url"] = check_url(url)
    if desc is not None:
        item["desc"] = _clean_text(desc, MAX_DESC, "备注")
    item["updated"] = int(time.time())
    rows[bid] = item
    data[uid] = rows
    _save(data)
    return item


def delete(uid: str, bid: str) -> bool:
    """删掉自己的一条收藏。内置默认删不掉（它属于 services.yaml）。"""
    data = _load()
    rows = data.get(uid) or {}
    if bid not in rows:
        return False
    rows.pop(bid)
    data[uid] = rows
    _save(data)
    return True
