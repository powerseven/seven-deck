"""发布专用令牌（decisions/0049）：给外部 AI 的一把「只能传页面」的钥匙。

全局 `MCP_TOKEN` 能读简报、能建栈、能点歌——把它交给外面一个只会发 HTML 的
agent 太重。这里另开一种窄权限令牌：

- 页面里生成，可多枚、带备注；**只在生成时显示一次**，库里只存 SHA-256；
- 只能用于 `POST /api/publish`（发布/覆盖页面），别的接口一律不认；
- 可单枚吊销；吊销后立即失效；
- 每次使用更新 `last_used`，页面上能看出「这枚还在用 / 一直没用过」。

存盘：SQLite `tokens(kind='publish')` 表（decisions/0084），只存 SHA-256；
旧 `.data/publish_tokens.json` 由迁移器一次性导入。
"""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any

from . import db
from .repository import users as user_repo

_FILE = "publish_tokens.json"


def _load() -> dict[str, Any]:
    """兼容旧调用：publish 令牌按旧形状返回。"""
    items = {
        str(row["token_id"]): {
            "label": str(row["label"] or ""),
            "hash": str(row["token_hash"] or ""),
            "created": float(row["created"] or 0),
            "last_used": float(row["last_used"] or 0),
        }
        for row in user_repo.publish_tokens()
    }
    return {"version": 1, "items": items}


def _save(data: dict[str, Any]) -> None:
    """兼容旧调用：整表同步 publish 令牌。"""
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, dict):
        return
    with db.write_tx() as con:
        con.execute("DELETE FROM tokens WHERE kind='publish'")
        for tid, row in items.items():
            if not isinstance(row, dict):
                continue
            con.execute(
                "INSERT INTO tokens(token_id, token_hash, kind, user_id, label, created, last_used) "
                "VALUES(?,?,'publish',NULL,?,?,?)",
                (
                    str(tid),
                    str(row.get("hash") or ""),
                    str(row.get("label") or ""),
                    float(row.get("created") or 0),
                    float(row.get("last_used") or 0),
                ),
            )


def _hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def create(label: str = "") -> dict[str, Any]:
    """生成一枚。返回明文 token（只此一次）+ 元数据。"""
    raw = "pub_" + secrets.token_hex(20)
    tid = secrets.token_hex(6)
    item = {
        "label": str(label or "").strip()[:40] or "发布令牌",
        "hash": _hash(raw),
        "created": time.time(),
        "last_used": 0,
    }
    user_repo.insert_token(
        token_id=tid,
        token_hash=item["hash"],
        kind="publish",
        user_id=None,
        label=item["label"],
        created=item["created"],
    )
    return {
        "ok": True,
        "id": tid,
        "label": item["label"],
        "token": raw,
        "hint": "这串只显示这一次，复制走；库里只存哈希，丢了就重新生成。",
    }


def list_tokens() -> list[dict[str, Any]]:
    return [
        {
            "id": str(row["token_id"]),
            "label": str(row["label"] or "发布令牌"),
            "created": float(row["created"] or 0),
            "last_used": float(row["last_used"] or 0),
        }
        for row in user_repo.publish_tokens()
    ]


def revoke(tid: str) -> bool:
    return user_repo.delete_token(str(tid), "publish")


def verify(token: str) -> bool:
    """这串是不是一枚有效的发布令牌；是就记一次使用时间。"""
    token = str(token or "").strip()
    if not token.startswith("pub_"):
        return False
    return user_repo.verify_publish_token(_hash(token), now=time.time())
