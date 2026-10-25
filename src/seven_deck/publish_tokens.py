"""发布专用令牌（decisions/0049）：给外部 AI 的一把「只能传页面」的钥匙。

全局 `MCP_TOKEN` 能读简报、能建栈、能点歌——把它交给外面一个只会发 HTML 的
agent 太重。这里另开一种窄权限令牌：

- 页面里生成，可多枚、带备注；**只在生成时显示一次**，库里只存 SHA-256；
- 只能用于 `POST /api/publish`（发布/覆盖页面），别的接口一律不认；
- 可单枚吊销；吊销后立即失效；
- 每次使用更新 `last_used`，页面上能看出「这枚还在用 / 一直没用过」。

存盘：`.data/publish_tokens.json`，结构
`{"items": {id: {label, hash, created, last_used}}, "version": 1}`。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any

from .audit import data_dir

_FILE = "publish_tokens.json"


def _path():
    return data_dir() / _FILE


def _load() -> dict[str, Any]:
    p = _path()
    if not p.exists():
        return {"version": 1, "items": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 坏文件当空库，别让整页挂
        return {"version": 1, "items": {}}
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        return {"version": 1, "items": {}}
    return data


def _save(data: dict[str, Any]) -> None:
    p = _path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def _hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def create(label: str = "") -> dict[str, Any]:
    """生成一枚。返回明文 token（只此一次）+ 元数据。"""
    raw = "pub_" + secrets.token_hex(20)
    data = _load()
    tid = secrets.token_hex(6)
    item = {
        "label": str(label or "").strip()[:40] or "发布令牌",
        "hash": _hash(raw),
        "created": time.time(),
        "last_used": 0,
    }
    data["items"][tid] = item
    _save(data)
    return {
        "ok": True,
        "id": tid,
        "label": item["label"],
        "token": raw,
        "hint": "这串只显示这一次，复制走；库里只存哈希，丢了就重新生成。",
    }


def list_tokens() -> list[dict[str, Any]]:
    items = _load().get("items") or {}
    rows = [
        {
            "id": tid,
            "label": it.get("label") or "发布令牌",
            "created": float(it.get("created") or 0),
            "last_used": float(it.get("last_used") or 0),
        }
        for tid, it in items.items()
    ]
    rows.sort(key=lambda r: r["created"], reverse=True)
    return rows


def revoke(tid: str) -> bool:
    data = _load()
    if tid not in (data.get("items") or {}):
        return False
    data["items"].pop(tid)
    _save(data)
    return True


def verify(token: str) -> bool:
    """这串是不是一枚有效的发布令牌；是就记一次使用时间。"""
    token = str(token or "").strip()
    if not token.startswith("pub_"):
        return False
    h = _hash(token)
    data = _load()
    for it in (data.get("items") or {}).values():
        if secrets.compare_digest(str(it.get("hash") or ""), h):
            it["last_used"] = time.time()
            _save(data)
            return True
    return False
