"""家庭 MCP 令牌（decisions/0098）。

与管理员 `MCP_TOKEN` / 个人 `deck_` 令牌完全分开：

- 前缀 `fmcp_`，只存 sha256，明文只在签发时输出一次；
- 只认 `Authorization: Bearer fmcp_...`，不接受 query string；
- 撤销立即生效（每个 HTTP 请求都查一次）；
- 删除 deck 用户时由外键级联删除。
"""

from __future__ import annotations

import hashlib
import secrets
import sqlite3
import time
from typing import Any

from .. import db

TOKEN_PREFIX = "fmcp_"
_LAST_USED_WRITE_INTERVAL = 60.0


class FamilyTokenError(ValueError):
    """签发/撤销参数错误；CLI 转成非 0，MCP 转成 unauthorized。"""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue(user: str, label: str = "") -> dict[str, Any]:
    """给 deck 用户签发一枚家庭令牌。明文只出现在返回值里。"""
    name = str(user or "").strip()
    if not name:
        raise FamilyTokenError("必须指定 deck 用户名")
    with db.write_tx() as con:
        row = con.execute("SELECT id FROM users WHERE name=?", (name,)).fetchone()
        if row is None:
            raise FamilyTokenError(f"没有这个 deck 用户：{name}")
        uid = str(row["id"])
        token = TOKEN_PREFIX + secrets.token_urlsafe(32)
        token_id = "ft_" + secrets.token_hex(6)
        now = time.time()
        con.execute(
            "INSERT INTO family_mcp_tokens(token_id, token_hash, user_id, label, created) "
            "VALUES(?,?,?,?,?)",
            (token_id, _hash(token), uid, str(label or "")[:120], now),
        )
    return {
        "ok": True,
        "token_id": token_id,
        "token": token,
        "user_id": uid,
        "label": str(label or ""),
        "note": "明文只显示这一次；仓库/日志/模板里只放占位符。",
    }


def listing(user: str) -> list[dict[str, Any]]:
    with db.read_conn() as con:
        row = con.execute("SELECT id FROM users WHERE name=?", (str(user or "").strip(),)).fetchone()
        if row is None:
            raise FamilyTokenError(f"没有这个 deck 用户：{user}")
        rows = con.execute(
            "SELECT token_id, label, created, last_used, revoked_at, revoked_reason "
            "FROM family_mcp_tokens WHERE user_id=? ORDER BY created DESC",
            (str(row["id"]),),
        ).fetchall()
    return [
        {
            "token_id": str(r["token_id"])[:12],
            "label": str(r["label"]),
            "created": float(r["created"]),
            "last_used": float(r["last_used"]),
            "revoked": r["revoked_at"] is not None,
            "revoked_reason": str(r["revoked_reason"]),
        }
        for r in rows
    ]


def revoke(user: str, token_id_prefix: str, reason: str = "manual") -> dict[str, Any]:
    prefix = str(token_id_prefix or "").strip()
    if len(prefix) < 4:
        raise FamilyTokenError("token id 前缀至少 4 个字符")
    with db.write_tx() as con:
        row = con.execute("SELECT id FROM users WHERE name=?", (str(user or "").strip(),)).fetchone()
        if row is None:
            raise FamilyTokenError(f"没有这个 deck 用户：{user}")
        uid = str(row["id"])
        # 精确前缀比较，不用 LIKE：用户给的 `_`/`%` 不能被当成通配符。
        rows = con.execute(
            "SELECT token_id FROM family_mcp_tokens WHERE user_id=? "
            "AND substr(token_id, 1, ?)=? AND revoked_at IS NULL",
            (uid, len(prefix), prefix),
        ).fetchall()
        if not rows:
            raise FamilyTokenError("当前用户名下没有匹配的未撤销令牌")
        if len(rows) > 1:
            raise FamilyTokenError("前缀匹配到多枚令牌，请给更长的 token id 前缀")
        token_id = str(rows[0]["token_id"])
        con.execute(
            "UPDATE family_mcp_tokens SET revoked_at=?, revoked_reason=? WHERE token_id=?",
            (time.time(), str(reason or "manual")[:120], token_id),
        )
    return {"ok": True, "token_id": token_id[:12], "revoked": True}


def resolve(token: str) -> dict[str, Any] | None:
    """明文令牌 → {token_id, user_id, user_name}；无效/撤销/用户不存在返回 None。"""
    raw = str(token or "").strip()
    if not raw.startswith(TOKEN_PREFIX) or len(raw) <= len(TOKEN_PREFIX):
        return None
    digest = _hash(raw)
    with db.read_conn() as con:
        row = con.execute(
            "SELECT t.token_id, t.user_id, t.last_used, u.name "
            "FROM family_mcp_tokens t JOIN users u ON u.id=t.user_id "
            "WHERE t.token_hash=? AND t.revoked_at IS NULL",
            (digest,),
        ).fetchone()
        if row is None:
            return None
        now = time.time()
        last_used = float(row["last_used"] or 0)
        if now - last_used >= _LAST_USED_WRITE_INTERVAL:
            try:
                with db.write_tx() as wcon:
                    wcon.execute(
                        "UPDATE family_mcp_tokens SET last_used=? WHERE token_id=?",
                        (now, str(row["token_id"])),
                    )
            except (db.DatabaseError, sqlite3.Error):
                # 时间戳写失败不能把一次合法调用变成 503
                pass
    return {
        "token_id": str(row["token_id"]),
        "user_id": str(row["user_id"]),
        "user_name": str(row["name"]),
    }


def user_id_of(name: str) -> str | None:
    with db.read_conn() as con:
        row = con.execute("SELECT id FROM users WHERE name=?", (str(name or "").strip(),)).fetchone()
        return str(row["id"]) if row else None
