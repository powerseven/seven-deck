"""repository 层：播放流水、续播快照、审计、对话记忆、摘要（decisions/0084）。"""

from __future__ import annotations

import json
import time
from typing import Any

from .. import db


# ── plays ───────────────────────────────────────────────────────────────

def plays_tail(limit: int = 20) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 100))
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT ts, t, src, ref, ep, title, sub FROM plays ORDER BY t DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def plays_latest() -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute(
            "SELECT ts, t, src, ref, ep, title, sub FROM plays ORDER BY t DESC, id DESC LIMIT 1"
        ).fetchone()
        return dict(row) if row else None


def plays_record(row: dict[str, Any]) -> bool:
    fields = {k: str(row.get(k, "")) for k in ("src", "ref", "ep")}
    now = float(row.get("t") or time.time())
    with db.write_tx() as con:
        last = con.execute(
            "SELECT t, src, ref, ep FROM plays ORDER BY t DESC, id DESC LIMIT 1"
        ).fetchone()
        if last is not None:
            same = all(str(last[k]) == v for k, v in fields.items())
            try:
                fresh = (now - float(last["t"])) < 60.0
            except (TypeError, ValueError):
                fresh = False
            if same and fresh:
                return False
        con.execute(
            "INSERT INTO plays(ts, t, src, ref, ep, title, sub) VALUES(?,?,?,?,?,?,?)",
            (
                str(row.get("ts") or ""),
                now,
                fields["src"],
                fields["ref"],
                fields["ep"],
                str(row.get("title") or "")[:200],
                str(row.get("sub") or "")[:200],
            ),
        )
        con.execute(
            "DELETE FROM plays WHERE id NOT IN "
            "(SELECT id FROM plays ORDER BY t DESC, id DESC LIMIT 200)"
        )
        return True


# ── snapshots ───────────────────────────────────────────────────────────

def snapshots_all() -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT src, ref, ep, pos, dur, title, sub, ts, t FROM snapshots ORDER BY t DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def snapshot_get(src: str, ref: str, ep: str) -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute(
            "SELECT src, ref, ep, pos, dur, title, sub, ts, t FROM snapshots "
            "WHERE src=? AND ref=? AND ep=?",
            (str(src), str(ref), str(ep)),
        ).fetchone()
        return dict(row) if row else None


def snapshot_upsert(entry: dict[str, Any]) -> dict[str, Any]:
    """写入一条续播快照；标题/副标题为空时在同一事务内沿用旧值（P2-3）。"""
    with db.write_tx() as con:
        old = con.execute(
            "SELECT title, sub FROM snapshots WHERE src=? AND ref=? AND ep=?",
            (
                str(entry.get("src") or ""),
                str(entry.get("ref") or ""),
                str(entry.get("ep") or ""),
            ),
        ).fetchone()
        merged = dict(entry)
        if old is not None:
            if not merged.get("title"):
                merged["title"] = str(old["title"] or "")
            if not merged.get("sub"):
                merged["sub"] = str(old["sub"] or "")
        con.execute(
            "INSERT INTO snapshots(src, ref, ep, pos, dur, title, sub, ts, t) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(src, ref, ep) DO UPDATE SET "
            "pos=excluded.pos, dur=excluded.dur, title=excluded.title, sub=excluded.sub, "
            "ts=excluded.ts, t=excluded.t",
            (
                str(merged.get("src") or ""),
                str(merged.get("ref") or ""),
                str(merged.get("ep") or ""),
                float(merged.get("pos") or 0),
                float(merged.get("dur") or 0),
                str(merged.get("title") or ""),
                str(merged.get("sub") or ""),
                str(merged.get("ts") or ""),
                float(merged.get("t") or 0),
            ),
        )
        con.execute(
            "DELETE FROM snapshots WHERE (src, ref, ep) NOT IN "
            "(SELECT src, ref, ep FROM snapshots ORDER BY t DESC LIMIT 200)"
        )
        return merged


# ── audit ───────────────────────────────────────────────────────────────

def audit_record(
    *,
    ts: str,
    tool: str,
    params: dict[str, Any],
    result: dict[str, Any],
    user: str = "",
    chain: str = "",
    step: int = 0,
) -> int:
    with db.write_tx() as con:
        cur = con.execute(
            'INSERT INTO audit(ts, tool, params_json, result_json, "user", chain, step) '
            "VALUES(?,?,?,?,?,?,?)",
            (
                ts,
                tool,
                json.dumps(params, ensure_ascii=False),
                json.dumps(result, ensure_ascii=False),
                user,
                chain,
                int(step),
            ),
        )
        return int(cur.lastrowid or 0)


def _decode_audit(row: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ts": str(row["ts"]),
        "tool": str(row["tool"]),
        "params": _json_obj(row["params_json"]),
        "result": _json_obj(row["result_json"]),
    }
    if row["user"]:
        out["user"] = str(row["user"])
    if row["chain"]:
        out["chain"] = str(row["chain"])
        out["step"] = int(row["step"] or 0)
    out["_id"] = int(row["id"])
    return out


def _json_obj(raw: Any) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def audit_tail(limit: int = 20) -> list[dict[str, Any]]:
    limit = max(1, int(limit))
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT * FROM audit ORDER BY ts DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
    out = [_decode_audit(r) for r in rows]
    out.reverse()  # 调用方按旧→新读
    for row in out:
        row.pop("_id", None)
    return out


def audit_page(limit: int = 20, before_id: int | None = None) -> list[dict[str, Any]]:
    """按 id 倒序分页；没有重复/遗漏（给 MCP recent_writes 用）。"""
    limit = max(1, min(int(limit), 100))
    with db.read_conn() as con:
        if before_id is None:
            rows = con.execute(
                "SELECT * FROM audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM audit WHERE id < ? ORDER BY id DESC LIMIT ?",
                (int(before_id), limit),
            ).fetchall()
    out = []
    for row in rows:
        item = _decode_audit(row)
        item["id"] = item.pop("_id")
        out.append(item)
    return out


# ── chat ────────────────────────────────────────────────────────────────

def chat_append(user_key: str, role: str, content: str, *, limit: int = 40) -> None:
    with db.write_tx() as con:
        row = con.execute(
            "SELECT COALESCE(MAX(seq), -1) + 1 FROM chat_messages WHERE user_key=?",
            (user_key,),
        ).fetchone()
        seq = int(row[0])
        con.execute(
            "INSERT INTO chat_messages(user_key, seq, role, content, created) VALUES(?,?,?,?,?)",
            (user_key, seq, role, content, time.time()),
        )
        con.execute(
            "DELETE FROM chat_messages WHERE user_key=? AND seq NOT IN "
            "(SELECT seq FROM chat_messages WHERE user_key=? ORDER BY seq DESC LIMIT ?)",
            (user_key, user_key, int(limit)),
        )


def chat_recent(user_key: str, turns: int = 8) -> list[dict[str, str]]:
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT role, content FROM chat_messages WHERE user_key=? "
            "ORDER BY seq DESC LIMIT ?",
            (user_key, int(turns) * 2),
        ).fetchall()
    rows = list(reversed(rows))
    return [
        {"role": str(r["role"]), "content": str(r["content"])}
        for r in rows
        if r["role"] in ("user", "assistant")
    ]


def chat_clear(user_key: str) -> bool:
    with db.write_tx() as con:
        return con.execute(
            "DELETE FROM chat_messages WHERE user_key=?", (user_key,)
        ).rowcount > 0


# ── summaries ───────────────────────────────────────────────────────────

def summary_get(key: str) -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute("SELECT * FROM summaries WHERE url_key=?", (key,)).fetchone()
        if row is None:
            return None
        return {
            "summary": str(row["summary"]),
            "title": str(row["title"]),
            "description": str(row["description"]),
            "source": str(row["source"]),
            "error": str(row["error"]),
            "fetched_at": float(row["fetched_at"] or 0),
        }


def summary_put(key: str, row: dict[str, Any]) -> None:
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO summaries(url_key, summary, title, description, source, error, fetched_at) "
            "VALUES(?,?,?,?,?,?,?) ON CONFLICT(url_key) DO UPDATE SET "
            "summary=excluded.summary, title=excluded.title, description=excluded.description, "
            "source=excluded.source, error=excluded.error, fetched_at=excluded.fetched_at",
            (
                key,
                str(row.get("summary") or ""),
                str(row.get("title") or ""),
                str(row.get("description") or ""),
                str(row.get("source") or ""),
                str(row.get("error") or ""),
                float(row.get("fetched_at") or 0),
            ),
        )
        # 只留最近 200 条；与写入同一事务，避免并发裁剪（评审 P2-3）。
        con.execute(
            "DELETE FROM summaries WHERE url_key NOT IN "
            "(SELECT url_key FROM summaries ORDER BY fetched_at DESC LIMIT 200)"
        )


def summaries_all() -> dict[str, dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute("SELECT * FROM summaries").fetchall()
    return {
        str(r["url_key"]): {
            "summary": str(r["summary"]),
            "title": str(r["title"]),
            "description": str(r["description"]),
            "source": str(r["source"]),
            "error": str(r["error"]),
            "fetched_at": float(r["fetched_at"] or 0),
        }
        for r in rows
    }


def chat_all() -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {}
    with db.read_conn() as con:
        for row in con.execute(
            "SELECT user_key, role, content FROM chat_messages ORDER BY user_key, seq"
        ):
            out.setdefault(str(row["user_key"]), []).append(
                {"role": str(row["role"]), "content": str(row["content"])}
            )
    return out


def chat_sync(data: dict[str, Any], *, limit: int = 40) -> None:
    with db.write_tx() as con:
        con.execute("DELETE FROM chat_messages")
        now = time.time()
        for key, rows in (data or {}).items():
            if not isinstance(rows, list):
                continue
            for seq, row in enumerate([r for r in rows if isinstance(r, dict)][-limit:]):
                con.execute(
                    "INSERT INTO chat_messages(user_key, seq, role, content, created) "
                    "VALUES(?,?,?,?,?)",
                    (
                        str(key),
                        seq,
                        str(row.get("role") or ""),
                        str(row.get("content") or ""),
                        now + seq / 1000.0,
                    ),
                )


def summaries_sync(data: dict[str, Any]) -> None:
    with db.write_tx() as con:
        con.execute("DELETE FROM summaries")
        for key, row in (data or {}).items():
            if not isinstance(row, dict):
                continue
            con.execute(
                "INSERT INTO summaries(url_key, summary, title, description, source, error, fetched_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (
                    str(key),
                    str(row.get("summary") or ""),
                    str(row.get("title") or ""),
                    str(row.get("description") or ""),
                    str(row.get("source") or ""),
                    str(row.get("error") or ""),
                    float(row.get("fetched_at") or 0),
                ),
            )
