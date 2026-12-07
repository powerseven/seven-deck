"""repository 层：通知、已读、巡检状态、确认令牌、jti、探测缓存（decisions/0084）。"""

from __future__ import annotations

import json
import time
from typing import Any

from .. import db


# ── notifications ───────────────────────────────────────────────────────

def _decode_event(row: Any) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "ts": str(row["ts"]),
        "kind": str(row["kind"]),
        "severity": str(row["severity"]),
        "title": str(row["title"]),
        "body": str(row["body"]),
    }


def notifications_all() -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT * FROM notifications ORDER BY created DESC, rowid DESC LIMIT 200"
        ).fetchall()
    return [_decode_event(r) for r in rows]


def notifications_replace(events: list[dict[str, Any]]) -> None:
    """整轮替换事件表（巡检一轮算完再落库，避免半轮脏数据）。"""
    evs = [e for e in events if isinstance(e, dict)][:200]
    now = time.time()
    with db.write_tx() as con:
        con.execute("DELETE FROM notifications")
        for idx, event in enumerate(evs):
            con.execute(
                "INSERT OR REPLACE INTO notifications"
                "(id, ts, kind, severity, title, body, event_key, created) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    str(event.get("id") or f"evt-{idx}"),
                    str(event.get("ts") or ""),
                    str(event.get("kind") or ""),
                    str(event.get("severity") or "info"),
                    str(event.get("title") or ""),
                    str(event.get("body") or ""),
                    str(event.get("key") or ""),
                    now - idx / 1000.0,
                ),
            )


def notification_read_marker(user_key: str) -> str:
    with db.read_conn() as con:
        row = con.execute(
            "SELECT last_read_ts FROM notification_reads WHERE user_key=?",
            (user_key,),
        ).fetchone()
        return str(row["last_read_ts"]) if row else ""


def notification_mark_read(user_key: str, ts: str) -> None:
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO notification_reads(user_key, last_read_ts, updated) VALUES(?,?,?) "
            "ON CONFLICT(user_key) DO UPDATE SET last_read_ts=excluded.last_read_ts, "
            "updated=excluded.updated",
            (user_key, ts, time.time()),
        )


# ── runtime_state ───────────────────────────────────────────────────────

def runtime_get(key: str) -> dict[str, Any]:
    with db.read_conn() as con:
        row = con.execute(
            "SELECT value_json FROM runtime_state WHERE key=?", (key,)
        ).fetchone()
        if row is None:
            return {}
        try:
            value = json.loads(row["value_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            return {}
        return value if isinstance(value, dict) else {}


def runtime_set(key: str, value: dict[str, Any]) -> None:
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO runtime_state(key, value_json, updated) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, "
            "updated=excluded.updated",
            (key, json.dumps(value, ensure_ascii=False), time.time()),
        )


def persist_watch(
    state: dict[str, Any],
    events: list[dict[str, Any]],
    new_ids: set[str],
    *,
    cooldown_default: float = 6 * 3600,
) -> list[dict[str, Any]]:
    """巡检一轮落库：状态 + 新事件同一事务，且不整表 DELETE。

    - 事务内重读 `runtime_state.last_fired`，对本轮新事件再做一次冷却校验；
    - `event_key` 已存在则跳过（另一个 worker 已写过同一事件）；
    - 只 INSERT 新事件，最后按 created/rowid 裁到 200 条；不会覆盖别人刚写的事件；
    - 合并双方 `last_fired` 取较新值，避免后写者把先写者的冷却时间回退。
    """
    now = time.time()
    inserted: list[dict[str, Any]] = []
    with db.write_tx() as con:
        row = con.execute(
            "SELECT value_json FROM runtime_state WHERE key='main'"
        ).fetchone()
        try:
            current = json.loads(row["value_json"] or "{}") if row is not None else {}
        except (json.JSONDecodeError, TypeError):
            current = {}
        if not isinstance(current, dict):
            current = {}
        current_fired = current.get("last_fired")
        if not isinstance(current_fired, dict):
            current_fired = {}

        merged = dict(state.get("last_fired") or {})
        for key, ts in current_fired.items():
            if float(ts or 0) > float(merged.get(key) or 0):
                merged[key] = float(ts or 0)
        state["last_fired"] = merged

        for event in events:
            if str(event.get("id") or "") not in new_ids:
                continue
            key = str(event.get("key") or "")
            cooldown = float(event.get("_cooldown", cooldown_default) or 0)
            if key:
                last = float(current_fired.get(key) or 0)
                if cooldown > 0 and now - last < cooldown:
                    continue
                if con.execute(
                    "SELECT 1 FROM notifications WHERE event_key=? LIMIT 1", (key,)
                ).fetchone():
                    continue
            con.execute(
                "INSERT OR REPLACE INTO notifications"
                "(id, ts, kind, severity, title, body, event_key, created) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (
                    str(event.get("id") or f"evt-{len(inserted)}"),
                    str(event.get("ts") or ""),
                    str(event.get("kind") or ""),
                    str(event.get("severity") or "info"),
                    str(event.get("title") or ""),
                    str(event.get("body") or ""),
                    key,
                    now - len(inserted) / 1000.0,
                ),
            )
            inserted.append(event)

        con.execute(
            "DELETE FROM notifications WHERE id NOT IN "
            "(SELECT id FROM notifications ORDER BY created DESC, rowid DESC LIMIT 200)"
        )
        con.execute(
            "INSERT INTO runtime_state(key, value_json, updated) VALUES('main',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, "
            "updated=excluded.updated",
            (json.dumps(state, ensure_ascii=False), now),
        )
    return inserted


# ── pending confirms ────────────────────────────────────────────────────

def pending_store(item: dict[str, Any], token: str) -> None:
    now = time.time()
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO pending_confirms"
            "(token, user_name, binding_json, steps_json, summary, created, expires_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                token,
                str(item.get("user") or ""),
                json.dumps(item.get("binding") or {}, ensure_ascii=False),
                json.dumps(item.get("steps") or [], ensure_ascii=False),
                str(item.get("summary") or ""),
                float(item.get("ts") or now),
                float(item.get("ts") or now) + float(item.get("ttl") or 600),
            ),
        )
        con.execute("DELETE FROM pending_confirms WHERE expires_at < ?", (now,))
        return


def _decode_pending(row: Any) -> dict[str, Any]:
    try:
        steps = json.loads(row["steps_json"] or "[]")
    except (json.JSONDecodeError, TypeError):
        steps = []
    try:
        binding = json.loads(row["binding_json"] or "{}")
    except (json.JSONDecodeError, TypeError):
        binding = {}
    return {
        "steps": steps if isinstance(steps, list) else [],
        "summary": str(row["summary"] or ""),
        "ts": float(row["created"] or 0),
        "user": str(row["user_name"] or ""),
        "binding": binding if isinstance(binding, dict) else {},
        "expires_at": float(row["expires_at"] or 0),
    }


def pending_peek(token: str) -> dict[str, Any] | None:
    """读但不消耗（诊断 / 错用户校验）。"""
    with db.read_conn() as con:
        row = con.execute(
            "SELECT * FROM pending_confirms WHERE token=?", (token,)
        ).fetchone()
        if row is None:
            return None
        item = _decode_pending(row)
    if item["expires_at"] < time.time():
        # 读路径顺手清掉过期行，避免长期只读时表无限增长（评审 P2-5）。
        pending_delete(token)
        return None
    return item


def pending_take(token: str) -> dict[str, Any] | None:
    """一次性取走：SELECT + DELETE 同一事务。"""
    now = time.time()
    with db.write_tx() as con:
        row = con.execute(
            "SELECT * FROM pending_confirms WHERE token=?", (token,)
        ).fetchone()
        if row is None:
            return None
        con.execute("DELETE FROM pending_confirms WHERE token=?", (token,))
        item = _decode_pending(row)
    if item["expires_at"] < now:
        return None
    return item


def pending_delete(token: str) -> None:
    with db.write_tx() as con:
        con.execute("DELETE FROM pending_confirms WHERE token=?", (token,))


def pending_merge(tokens: list[str], user: str, binding: dict[str, str] | None, ttl: float = 600) -> dict[str, Any] | None:
    """把多个令牌的步骤合成一个（同一事务里删旧插新）。"""
    now = time.time()
    steps: list[dict[str, Any]] = []
    summaries: list[str] = []
    with db.write_tx() as con:
        for token in tokens:
            row = con.execute(
                "SELECT * FROM pending_confirms WHERE token=?", (token,)
            ).fetchone()
            if row is None:
                continue
            item = _decode_pending(row)
            if item["expires_at"] < now:
                con.execute("DELETE FROM pending_confirms WHERE token=?", (token,))
                continue
            steps.extend(item["steps"])
            if item["summary"]:
                summaries.append(item["summary"])
            con.execute("DELETE FROM pending_confirms WHERE token=?", (token,))
    if not steps:
        return None
    return {"steps": steps, "summary": "；".join(summaries), "user": user, "binding": dict(binding or {}), "ts": now, "ttl": ttl}


# ── handoff jti ─────────────────────────────────────────────────────────

def jti_seen(jti: str, *, now: float | None = None, window: float = 60.0) -> bool:
    """窗口内的同一 jti 幂等放行；返回是否已经在窗口里见过。"""
    now = time.time() if now is None else now
    with db.write_tx() as con:
        con.execute("DELETE FROM handoff_jti WHERE expires_at < ?", (now,))
        row = con.execute(
            "SELECT expires_at FROM handoff_jti WHERE jti=?", (jti,)
        ).fetchone()
        if row is not None and float(row["expires_at"]) >= now:
            return True
        con.execute(
            "INSERT INTO handoff_jti(jti, seen_at, expires_at) VALUES(?,?,?) "
            "ON CONFLICT(jti) DO UPDATE SET seen_at=excluded.seen_at, "
            "expires_at=excluded.expires_at",
            (jti, now, now + window),
        )
        return False


# ── probe cache ─────────────────────────────────────────────────────────

def probe_get_all() -> dict[str, tuple[bool, float]]:
    with db.read_conn() as con:
        return {
            str(r["key"]): (bool(r["up"]), float(r["checked_at"] or 0))
            for r in con.execute("SELECT key, up, checked_at FROM probe_cache")
        }


def probe_get_status() -> dict[str, dict[str, Any]]:
    """带 up/down/timeout/unconfigured 的完整缓存（0091/0093）。"""
    with db.read_conn() as con:
        out: dict[str, dict[str, Any]] = {}
        for r in con.execute("SELECT key, up, status, checked_at FROM probe_cache"):
            up = bool(r["up"])
            status = str(r["status"] or "")
            if not status:
                # 旧缓存行没有 status：按 up 布尔回退，绝不把未知显示成在线。
                status = "up" if up else "down"
            out[str(r["key"])] = {
                "up": up,
                "status": status,
                "checked_at": float(r["checked_at"] or 0),
            }
        return out


def probe_put_many(results: dict[str, Any], *, checked_at: float) -> None:
    """写探测结果。值可以是 bool（旧调用）或 {up, status} 字典。"""
    rows = []
    for key, value in results.items():
        if isinstance(value, dict):
            status = str(value.get("status") or ("up" if value.get("up") else "down"))
            up = bool(value.get("up", status == "up"))
        else:
            up = bool(value)
            status = "up" if up else "down"
        rows.append((key, 1 if up else 0, status, checked_at))
    with db.write_tx() as con:
        con.executemany(
            "INSERT INTO probe_cache(key, up, status, checked_at) VALUES(?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET up=excluded.up, status=excluded.status, "
            "checked_at=excluded.checked_at",
            rows,
        )
        # 本轮目标之外/7 天没更新过的行没有保留价值（评审 P2-5）。
        keys = list(results)
        if keys:
            marks = ",".join("?" for _ in keys)
            con.execute(
                f"DELETE FROM probe_cache WHERE key NOT IN ({marks}) "
                "OR checked_at < ?",
                (*keys, checked_at - 7 * 86400),
            )
        else:
            con.execute("DELETE FROM probe_cache WHERE checked_at < ?", (checked_at - 7 * 86400,))
