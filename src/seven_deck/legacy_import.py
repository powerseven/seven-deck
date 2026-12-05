"""旧 `.data/*.json` → SQLite 的一次性导入（decisions/0084）。

规矩：

- **dry-run 不写**：只读解析，不建库、不建目录、不改权限；
- 正式导入在**一个事务**里完成，任何结构错误/条数不符都整体回滚；
- 坏行默认中止；只有显式 `DECK_MIGRATE_SKIP_BAD_LOG_LINES=1` 才跳过并计数；
- 条数与抽样双校验；报告里只写字段名和「一致/不一致」，不写密码/令牌原值；
- 成功写 `meta.legacy_json_imported`，之后重复 migrate 直接跳过。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterable

from . import db

#: 运行时可能存在的 legacy 文件（密钥文件不参与导入）
JSON_FILES = (
    "users.json",
    "tokens.json",
    "vault.json",
    "bookmarks.json",
    "favorites.json",
    "annotations.json",
    "reminders.json",
    "chat.json",
    "summaries.json",
    "notifications.json",
    "notify_read.json",
    "watch_state.json",
    "resume.json",
    "publish_tokens.json",
)
LOG_FILES = ("plays.log", "writes.log")

MAX_NOTIFICATIONS = 200
MAX_PLAYS = 200
MAX_SNAPSHOTS = 200
MAX_CHAT = 40


class LegacyImportError(db.DatabaseMigrationError):
    """legacy 数据坏了 / 条数对不上 / 归属不明确。"""


# ── 路径与读取 ──────────────────────────────────────────────────────────

def _root() -> Path:
    return db.data_dir(create=False)


def has_legacy() -> bool:
    root = _root()
    if not root.is_dir():
        return False
    if any((root / name).is_file() for name in JSON_FILES + LOG_FILES):
        return True
    pages = root / "pages"
    return pages.is_dir() and any(p.is_dir() for p in pages.iterdir())


def _read_json(name: str, *, required_type: type, default: Any) -> Any:
    path = _root() / name
    if not path.is_file():
        return default
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LegacyImportError(f"{name}: 读取失败（{type(exc).__name__}）") from exc
    # 设计 §7.4：文件缺失或空文件（含只有空白）按空处理。
    if not text.strip():
        return default
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LegacyImportError(f"{name}: 解析失败（{type(exc).__name__}）") from exc
    if raw is None or raw == "":
        return default
    if not isinstance(raw, required_type):
        wanted = (
            "/".join(t.__name__ for t in required_type)
            if isinstance(required_type, tuple)
            else required_type.__name__
        )
        raise LegacyImportError(f"{name}: 根节点类型不对，期望 {wanted}")
    return raw


def _read_lines(name: str) -> tuple[list[dict[str, Any]], list[int]]:
    path = _root() / name
    if not path.is_file():
        return [], []
    skip_bad = os.getenv("DECK_MIGRATE_SKIP_BAD_LOG_LINES", "").strip() in ("1", "true", "yes")
    rows: list[dict[str, Any]] = []
    bad: list[int] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = line.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except json.JSONDecodeError as exc:
            if skip_bad:
                bad.append(lineno)
                continue
            raise LegacyImportError(f"{name}: 第 {lineno} 行不是 JSON") from exc
        if not isinstance(row, dict):
            if skip_bad:
                bad.append(lineno)
                continue
            raise LegacyImportError(f"{name}: 第 {lineno} 行不是对象")
        rows.append(row)
    return rows, bad


def _chmod_legacy_readonly() -> None:
    """导入成功后的归档：JSON/日志只读；密钥文件只收权限、不改内容。"""
    root = _root()
    for name in JSON_FILES + LOG_FILES:
        path = root / name
        if path.is_file():
            try:
                os.chmod(path, 0o400)
            except OSError:
                pass
    for name in ("session.key", "vault.key"):
        path = root / name
        if path.is_file():
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass


def harden_permissions() -> None:
    """启动时把仍带 group/other 权限的敏感文件收紧到 0600。

    归档后的 0400 已经更严，不再改动（不会把只读文件放开）。
    """
    root = _root()
    for name in JSON_FILES:
        path = root / name
        if not path.is_file():
            continue
        try:
            if path.stat().st_mode & 0o077:
                os.chmod(path, 0o600)
        except OSError:
            pass
    for name in ("session.key", "vault.key"):
        path = root / name
        if not path.is_file():
            continue
        try:
            if path.stat().st_mode & 0o077:
                os.chmod(path, 0o600)
        except OSError:
            pass


def _chmod_legacy_before_read() -> None:
    """读之前先把含敏感字段的旧文件收成 0600（只改权限，不改内容）。"""
    root = _root()
    for name in ("tokens.json", "vault.json", "favorites.json", "annotations.json", "bookmarks.json"):
        path = root / name
        if path.is_file():
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass


# ── 解析 ────────────────────────────────────────────────────────────────

def _require(row: dict[str, Any], fields: tuple[str, ...], where: str) -> dict[str, Any]:
    """结构型 JSON 的必填字段：缺了默认中止，不能写空串/0 蒙混过关。"""
    missing = [f for f in fields if f not in row]
    if missing:
        raise LegacyImportError(f"{where}: 缺必填字段 {', '.join(missing)}")
    return row


def _require_nonempty(row: dict[str, Any], fields: tuple[str, ...], where: str) -> None:
    _require(row, fields, where)
    for field in fields:
        if str(row.get(field) or "").strip() == "":
            raise LegacyImportError(f"{where}: 必填字段 {field} 为空")


def _users() -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    raw = _read_json("users.json", required_type=dict, default={"users": []})
    rows = raw.get("users")
    if not isinstance(rows, list):
        raise LegacyImportError("users.json: users 必须是数组")
    users: list[dict[str, Any]] = []
    bindings: dict[str, dict[str, str]] = {}
    ids: set[str] = set()
    names: set[str] = set()
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            raise LegacyImportError(f"users.json: 第 {idx + 1} 个用户不是对象")
        uid = str(row.get("id") or "").strip()
        name = str(row.get("name") or "").strip()
        if not uid or not name:
            raise LegacyImportError(f"users.json: 第 {idx + 1} 个用户缺 id/name")
        _require_nonempty(row, ("password_hash",), f"users.json: 第 {idx + 1} 个用户")
        _require(row, ("created",), f"users.json: 第 {idx + 1} 个用户")
        role = str(row.get("role") or "member")
        if role not in ("admin", "member"):
            raise LegacyImportError(f"users.json: 第 {idx + 1} 个用户 role 非法（{role}）")
        if uid in ids:
            raise LegacyImportError(f"users.json: 用户 id 重复（{uid}）")
        if name.lower() in names:
            raise LegacyImportError(f"users.json: 用户名重复（{name}）")
        ids.add(uid)
        names.add(name.lower())
        users.append(row)
        simple: dict[str, str] = {}
        raw_bind = row.get("bindings")
        if isinstance(raw_bind, dict):
            for svc in ("emby", "abs"):
                value = raw_bind.get(svc)
                if value not in (None, ""):
                    simple[svc] = str(value).strip()
        if simple:
            bindings[uid] = simple
    return users, bindings


def _parse_annotations(
    users: list[dict[str, Any]], explicit_owner: str
) -> tuple[dict[str, list[dict[str, Any]]], str]:
    raw = _read_json("annotations.json", required_type=dict, default={})
    books: dict[str, list[dict[str, Any]]] = {}
    for book, items in raw.items():
        if not isinstance(items, list):
            raise LegacyImportError(f"annotations.json: 书 {book} 的值必须是数组")
        clean: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            where = f"annotations.json: 书 {book} 第 {idx + 1} 条"
            if not isinstance(item, dict):
                raise LegacyImportError(f"{where}不是对象")
            _require_nonempty(item, ("id", "cfi"), where)
            clean.append(item)
        if clean:
            books[str(book)] = clean
    owner = str(explicit_owner or "").strip()
    if books and not owner:
        admins = [str(u.get("id") or "") for u in users if u.get("role") == "admin"]
        if len(admins) != 1:
            raise LegacyImportError(
                "annotations.json 非空且管理员不唯一："
                "请用 --annotations-owner <user_id> 或 DECK_ANNOTATIONS_OWNER 指定归属"
            )
        owner = admins[0]
    if owner and owner not in {str(u.get("id") or "") for u in users}:
        raise LegacyImportError("annotations owner 不是已存在的 deck 用户")
    return books, owner


def _parse_pages() -> list[dict[str, Any]]:
    pages_dir = _root() / "pages"
    if not pages_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for d in sorted(pages_dir.iterdir()):
        if not d.is_dir():
            continue
        html = d / "index.html"
        if not html.is_file():
            continue
        meta: dict[str, Any] = {}
        meta_file = d / "meta.json"
        if meta_file.is_file():
            try:
                raw = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                raise LegacyImportError(f"pages/{d.name}/meta.json: 解析失败")
            if not isinstance(raw, dict):
                raise LegacyImportError(f"pages/{d.name}/meta.json: 根节点必须是对象")
            meta = raw
        try:
            size = html.stat().st_size
            mtime = html.stat().st_mtime
        except OSError as exc:
            raise LegacyImportError(f"pages/{d.name}/index.html: 读不到") from exc
        out.append(
            {
                "slug": d.name,
                "title": str(meta.get("title") or d.name)[:80],
                "public": 1 if meta.get("public") else 0,
                "created": float(meta.get("created") or mtime),
                "bytes": int(meta.get("bytes") or size),
                "updated": time.time(),
            }
        )
    return out


def _scan(annotations_owner: str = "") -> dict[str, Any]:
    users, bindings = _users()
    user_ids = {str(u.get("id") or "") for u in users}
    annotations, owner = _parse_annotations(users, annotations_owner)

    tokens_raw = _read_json("tokens.json", required_type=dict, default={"tokens": {}})
    token_rows = tokens_raw.get("tokens")
    if not isinstance(token_rows, dict):
        raise LegacyImportError("tokens.json: tokens 必须是对象")
    tokens: list[tuple[str, dict[str, Any]]] = []
    for digest, row in token_rows.items():
        if not isinstance(row, dict):
            raise LegacyImportError("tokens.json: 令牌值不是对象")
        _require_nonempty(row, ("user",), f"tokens.json: 令牌 {digest[:12]}")
        _require(row, ("created",), f"tokens.json: 令牌 {digest[:12]}")
        uid = str(row.get("user") or "")
        if uid and uid not in user_ids:
            raise LegacyImportError(f"tokens.json: 归属用户不存在（{uid}）")
        tokens.append((str(digest), row))

    publish_raw = _read_json("publish_tokens.json", required_type=dict, default={"items": {}})
    publish_items = publish_raw.get("items")
    if not isinstance(publish_items, dict):
        raise LegacyImportError("publish_tokens.json: items 必须是对象")
    for tid, item in publish_items.items():
        if not isinstance(item, dict):
            raise LegacyImportError(f"publish_tokens.json: 令牌 {tid} 不是对象")
        _require_nonempty(item, ("hash",), f"publish_tokens.json: 令牌 {tid}")
        _require(item, ("created",), f"publish_tokens.json: 令牌 {tid}")

    vault_raw = _read_json("vault.json", required_type=dict, default={})
    vault: list[tuple[str, str, dict[str, Any]]] = []
    for uid, rows in vault_raw.items():
        if uid not in user_ids:
            raise LegacyImportError(f"vault.json: 归属用户不存在（{uid}）")
        if not isinstance(rows, dict):
            raise LegacyImportError(f"vault.json: 用户 {uid} 的值不是对象")
        for svc, row in rows.items():
            if not isinstance(row, dict):
                raise LegacyImportError(f"vault.json: {uid}/{svc} 不是对象")
            if not (row.get("username") or row.get("secret_enc") or row.get("token_user_id")):
                raise LegacyImportError(f"vault.json: {uid}/{svc} 没有 username/secret_enc")
            vault.append((str(uid), str(svc), row))

    bookmarks_raw = _read_json("bookmarks.json", required_type=dict, default={})
    bookmarks: list[tuple[str, dict[str, Any]]] = []
    seen_bookmarks: set[tuple[str, str]] = set()
    for uid, rows in bookmarks_raw.items():
        if uid not in user_ids:
            raise LegacyImportError(f"bookmarks.json: 归属用户不存在（{uid}）")
        if not isinstance(rows, dict):
            raise LegacyImportError(f"bookmarks.json: 用户 {uid} 的值不是对象")
        for bid, item in rows.items():
            where = f"bookmarks.json: {uid}/{bid}"
            if not isinstance(item, dict):
                raise LegacyImportError(f"bookmarks.json: {uid}/{bid} 不是对象")
            _require_nonempty(item, ("id", "name", "url"), where)
            _require(item, ("created",), where)
            key = (str(uid), str(item.get("id") or ""))
            if key in seen_bookmarks:
                raise LegacyImportError(f"bookmarks.json: 重复 id（{uid}/{key[1]}）")
            seen_bookmarks.add(key)
            bookmarks.append((str(uid), item))

    favorites_raw = _read_json("favorites.json", required_type=dict, default={})
    favorites: list[tuple[str, list[dict[str, Any]]]] = []
    for uid, rows in favorites_raw.items():
        if uid not in user_ids:
            raise LegacyImportError(f"favorites.json: 归属用户不存在（{uid}）")
        if not isinstance(rows, list):
            raise LegacyImportError(f"favorites.json: 用户 {uid} 的值必须是数组")
        clean: list[dict[str, Any]] = []
        seen_refs: set[str] = set()
        for idx, row in enumerate(rows):
            where = f"favorites.json: {uid} 第 {idx + 1} 条"
            if not isinstance(row, dict):
                raise LegacyImportError(f"{where}不是对象")
            _require_nonempty(row, ("ref",), where)
            ref = str(row.get("ref") or "").strip()
            if ref in seen_refs:
                raise LegacyImportError(f"favorites.json: 用户 {uid} 重复 ref（{ref}）")
            seen_refs.add(ref)
            clean.append(row)
        favorites.append((str(uid), clean))

    reminders_raw = _read_json("reminders.json", required_type=(dict, list), default={"reminders": []})
    if isinstance(reminders_raw, list):
        reminders = reminders_raw
    else:
        reminders = reminders_raw.get("reminders")
    if not isinstance(reminders, list):
        raise LegacyImportError("reminders.json: reminders 必须是数组")
    clean_reminders: list[dict[str, Any]] = []
    seen_reminders: set[str] = set()
    for idx, row in enumerate(reminders):
        where = f"reminders.json: 第 {idx + 1} 条"
        if not isinstance(row, dict):
            raise LegacyImportError(f"{where}不是对象")
        _require_nonempty(row, ("id", "text", "due"), where)
        rid = str(row.get("id"))
        if rid in seen_reminders:
            raise LegacyImportError(f"reminders.json: 重复 id（{rid}）")
        seen_reminders.add(rid)
        clean_reminders.append(row)
    reminders = clean_reminders

    chat_raw = _read_json("chat.json", required_type=dict, default={})
    chat: list[tuple[str, list[dict[str, Any]]]] = []
    trimmed_chat = 0
    for key, rows in chat_raw.items():
        if not isinstance(rows, list):
            raise LegacyImportError(f"chat.json: {key} 的值必须是数组")
        clean: list[dict[str, Any]] = []
        for idx, row in enumerate(rows):
            where = f"chat.json: {key} 第 {idx + 1} 条"
            if not isinstance(row, dict):
                raise LegacyImportError(f"{where}不是对象")
            _require(row, ("role", "content"), where)
            clean.append(row)
        if len(clean) > MAX_CHAT:
            trimmed_chat += len(clean) - MAX_CHAT
            clean = clean[-MAX_CHAT:]
        chat.append((str(key), clean))

    summaries_raw = _read_json("summaries.json", required_type=dict, default={})
    summaries: list[tuple[str, dict[str, Any]]] = []
    for key, value in summaries_raw.items():
        where = f"summaries.json: {key}"
        if not isinstance(value, dict):
            raise LegacyImportError(f"{where} 不是对象")
        if "summary" not in value and "error" not in value:
            raise LegacyImportError(f"{where}: 缺必填字段 summary/error")
        summaries.append((str(key), value))

    notifications_raw = _read_json(
        "notifications.json", required_type=dict, default={"events": []}
    )
    notifications = notifications_raw.get("events")
    if not isinstance(notifications, list):
        raise LegacyImportError("notifications.json: events 必须是数组")
    clean_events: list[dict[str, Any]] = []
    seen_events: set[str] = set()
    for idx, event in enumerate(notifications):
        where = f"notifications.json: 第 {idx + 1} 条"
        if not isinstance(event, dict):
            raise LegacyImportError(f"{where}不是对象")
        _require_nonempty(event, ("id", "ts", "kind", "title"), where)
        eid = str(event.get("id"))
        if eid in seen_events:
            raise LegacyImportError(f"notifications.json: 重复 id（{eid}）")
        seen_events.add(eid)
        clean_events.append(event)
    notifications = clean_events
    trimmed_notifications = max(0, len(notifications) - MAX_NOTIFICATIONS)
    notifications = notifications[:MAX_NOTIFICATIONS]

    notify_read = _read_json("notify_read.json", required_type=dict, default={})
    for key, value in notify_read.items():
        if not isinstance(value, str):
            raise LegacyImportError(f"notify_read.json: {key} 的值必须是字符串")
    watch_state = _read_json("watch_state.json", required_type=dict, default={})

    resume_raw = _read_json("resume.json", required_type=list, default=[])
    snapshots: list[dict[str, Any]] = []
    seen_snapshots: set[tuple[str, str, str]] = set()
    for idx, row in enumerate(resume_raw):
        where = f"resume.json: 第 {idx + 1} 条"
        if not isinstance(row, dict):
            raise LegacyImportError(f"{where}不是对象")
        _require_nonempty(row, ("src", "ref"), where)
        _require(row, ("t",), where)
        key = (str(row.get("src")), str(row.get("ref")), str(row.get("ep") or ""))
        if key in seen_snapshots:
            raise LegacyImportError(f"resume.json: 重复 (src,ref,ep)（{key[0]}/{key[1]}/{key[2]}）")
        seen_snapshots.add(key)
        snapshots.append(row)
    trimmed_snapshots = max(0, len(snapshots) - MAX_SNAPSHOTS)
    snapshots = snapshots[:MAX_SNAPSHOTS]

    plays, bad_plays = _read_lines("plays.log")
    trimmed_plays = max(0, len(plays) - MAX_PLAYS)
    plays = plays[-MAX_PLAYS:]

    audit, bad_writes = _read_lines("writes.log")

    pages = _parse_pages()

    return {
        "users": users,
        "bindings": bindings,
        "tokens": tokens,
        "publish_items": publish_items,
        "vault": vault,
        "bookmarks": bookmarks,
        "favorites": favorites,
        "annotations": annotations,
        "annotations_owner": owner,
        "reminders": reminders,
        "chat": chat,
        "summaries": summaries,
        "notifications": notifications,
        "notify_read": notify_read,
        "watch_state": watch_state,
        "snapshots": snapshots,
        "plays": plays,
        "audit": audit,
        "pages": pages,
        "trimmed": {
            "notifications": trimmed_notifications,
            "snapshots": trimmed_snapshots,
            "plays": trimmed_plays,
            "chat": trimmed_chat,
        },
        "retained": {
            "notifications": len(notifications),
            "snapshots": len(snapshots),
            "plays": len(plays),
            "chat": sum(len(v) for _, v in chat),
        },
        "bad_lines": {"plays.log": bad_plays, "writes.log": bad_writes},
    }


def _binding_keys(scan: dict[str, Any]) -> set[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for uid, binds in scan["bindings"].items():
        for svc in binds:
            keys.add((str(uid), str(svc)))
    for uid, svc, _row in scan["vault"]:
        keys.add((str(uid), str(svc)))
    return keys


def _summary(scan: dict[str, Any]) -> dict[str, Any]:
    return {
        "users": len(scan["users"]),
        "bindings": len(_binding_keys(scan)),
        "tokens": len(scan["tokens"]),
        "publish_tokens": len(scan["publish_items"]),
        "bookmarks": len(scan["bookmarks"]),
        "favorites": sum(len(rows) for _, rows in scan["favorites"]),
        "annotations_books": len(scan["annotations"]),
        "annotations_items": sum(len(v) for v in scan["annotations"].values()),
        "annotations_owner": scan["annotations_owner"] or None,
        "reminders": len(scan["reminders"]),
        "chat_messages": sum(len(v) for _, v in scan["chat"]),
        "summaries": len(scan["summaries"]),
        "notifications": len(scan["notifications"]),
        "notify_read": len(scan["notify_read"]),
        "watch_state": bool(scan["watch_state"]),
        "snapshots": len(scan["snapshots"]),
        "plays": len(scan["plays"]),
        "audit": len(scan["audit"]),
        "pages": len(scan["pages"]),
        "trimmed": scan["trimmed"],
        "retained": scan["retained"],
        "bad_lines": {k: len(v) for k, v in scan["bad_lines"].items()},
    }


def dry_run_report(annotations_owner: str = "") -> dict[str, Any]:
    """只读预演：返回每类 expected 与归属，不写任何东西。

    `annotations_owner` 必须由调用方（CLI）传进来；否则多管理员环境会连
    dry-run 都跑不了（评审 P0-2）。
    """
    scan = _scan(annotations_owner or os.getenv("DECK_ANNOTATIONS_OWNER", ""))
    return {
        "dry_run": True,
        "exists": db.db_path().exists(),
        "expected": _summary(scan),
    }


def scan_legacy(annotations_owner: str = "") -> dict[str, Any]:
    """只读解析全部 legacy 文件，供 `db_cli verify --legacy` 复用。"""
    return _scan(annotations_owner or os.getenv("DECK_ANNOTATIONS_OWNER", ""))


# ── 导入 ────────────────────────────────────────────────────────────────

def import_all(
    con: Any, *, annotations_owner: str = "", force: bool = False
) -> dict[str, Any]:
    """在单个事务里导入全部 legacy 数据，并做条数/抽样双校验。

    `BEGIN IMMEDIATE` 之后**重新读取** `meta.legacy_json_imported`：两个进程
    首次同时启动时，后到者会等先到者提交，然后看到标记直接跳过，不会因为
    重复 INSERT 撞 `UNIQUE constraint failed: users.name`（评审 P1-1）。
    """
    _chmod_legacy_before_read()
    scan = _scan(annotations_owner)
    con.execute("BEGIN IMMEDIATE")
    try:
        if db._meta_get(con, "legacy_json_imported") is not None and not force:  # noqa: SLF001
            con.execute("ROLLBACK")
            return {"skipped": "already_imported"}
        report = _insert_all(con, scan)
        # owner 先落 meta，再让共用的 verify_legacy 校验「源 owner == 行 == meta」；
        # meta 只是记录，校验基准仍是 scan 从 users.json/显式参数算出的 owner。
        if scan["annotations_owner"]:
            con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('annotations_owner', ?)",
                (scan["annotations_owner"],),
            )
        _verify(con, scan, report)
        iso, ns = db.now_marker()
        con.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('legacy_json_imported', ?)", (iso,)
        )
        con.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('legacy_json_imported_ns', ?)",
            (str(ns),),
        )
        con.execute(
            "INSERT OR REPLACE INTO meta(key, value) VALUES('legacy_import_report', ?)",
            (json.dumps(report, ensure_ascii=False),),
        )
        con.execute("COMMIT")
    except BaseException:
        try:
            con.execute("ROLLBACK")
        except Exception:  # noqa: BLE001
            pass
        raise
    _chmod_legacy_readonly()
    return report


def _insert_all(con: Any, scan: dict[str, Any]) -> dict[str, Any]:
    for u in scan["users"]:
        extra = {
            k: v
            for k, v in u.items()
            if k
            not in {
                "id",
                "name",
                "role",
                "password_hash",
                "session_epoch",
                "created",
                "visibility",
                "my_links",
                "bindings",
            }
        }
        con.execute(
            "INSERT INTO users(id, name, role, password_hash, session_epoch, created, "
            "visibility_json, my_links_json, extra_json) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                str(u.get("id")),
                str(u.get("name")),
                "admin" if u.get("role") == "admin" else "member",
                str(u.get("password_hash") or ""),
                int(u.get("session_epoch") or 0),
                str(u.get("created") or ""),
                json.dumps(u["visibility"], ensure_ascii=False) if isinstance(u.get("visibility"), dict) else None,
                json.dumps(u.get("my_links") if isinstance(u.get("my_links"), list) else [], ensure_ascii=False),
                json.dumps(extra, ensure_ascii=False),
            ),
        )

    for uid, binds in scan["bindings"].items():
        for svc, remote in binds.items():
            con.execute(
                "INSERT OR REPLACE INTO bindings(user_id, service, remote_id) VALUES(?,?,?)",
                (uid, svc, remote),
            )

    for uid, svc, row in scan["vault"]:
        con.execute(
            "INSERT INTO bindings(user_id, service, remote_id, username, secret_enc, "
            "token_user_id, server_id, updated) VALUES(?,?,'',?,?,?,?,?) "
            "ON CONFLICT(user_id, service) DO UPDATE SET "
            "username=excluded.username, secret_enc=excluded.secret_enc, "
            "token_user_id=excluded.token_user_id, server_id=excluded.server_id, "
            "updated=excluded.updated",
            (
                uid,
                svc,
                str(row.get("username") or ""),
                str(row.get("secret_enc") or ""),
                str(row.get("token_user_id") or ""),
                str(row.get("server_id") or ""),
                str(row.get("updated") or ""),
            ),
        )

    for digest, row in scan["tokens"]:
        con.execute(
            "INSERT INTO tokens(token_id, token_hash, kind, user_id, label, created, last_used) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                digest,
                digest,
                "personal",
                str(row.get("user") or "") or None,
                str(row.get("label") or ""),
                float(row.get("created") or 0),
                float(row.get("last_used") or 0),
            ),
        )

    for tid, row in scan["publish_items"].items():
        con.execute(
            "INSERT INTO tokens(token_id, token_hash, kind, user_id, label, created, last_used) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                str(tid),
                str(row.get("hash") or ""),
                "publish",
                None,
                str(row.get("label") or ""),
                float(row.get("created") or 0),
                float(row.get("last_used") or 0),
            ),
        )

    for uid, item in scan["bookmarks"]:
        con.execute(
            "INSERT INTO bookmarks(user_id, id, name, url, description, builtin, created, updated) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                uid,
                str(item.get("id") or ""),
                str(item.get("name") or ""),
                str(item.get("url") or ""),
                str(item.get("desc") or ""),
                1 if item.get("builtin") else 0,
                int(item.get("created") or 0),
                int(item.get("updated") or 0),
            ),
        )

    for uid, rows in scan["favorites"]:
        for pos, row in enumerate(rows):
            ref = str(row.get("ref") or "")
            con.execute(
                "INSERT OR REPLACE INTO favorites(user_id, ref, title, sub, image, position) "
                "VALUES(?,?,?,?,?,?)",
                (
                    uid,
                    ref,
                    str(row.get("title") or ""),
                    str(row.get("sub") or ""),
                    str(row.get("image") or ""),
                    pos,
                ),
            )

    owner = scan["annotations_owner"]
    for book, items in scan["annotations"].items():
        updated = max(
            (float(it.get("updated") or 0) for it in items), default=time.time()
        )
        con.execute(
            "INSERT OR REPLACE INTO annotations(user_id, book_id, items_json, updated) "
            "VALUES(?,?,?,?)",
            (owner, str(book), json.dumps(items, ensure_ascii=False), updated),
        )

    for row in scan["reminders"]:
        con.execute(
            "INSERT OR REPLACE INTO reminders(id, user_name, text, due, created, fired, fired_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (
                str(row.get("id") or ""),
                str(row.get("user") or ""),
                str(row.get("text") or ""),
                str(row.get("due") or ""),
                str(row.get("created") or ""),
                1 if row.get("fired") else 0,
                str(row.get("fired_at") or ""),
            ),
        )

    now = time.time()
    for key, rows in scan["chat"]:
        for seq, row in enumerate(rows):
            con.execute(
                "INSERT OR REPLACE INTO chat_messages(user_key, seq, role, content, created) "
                "VALUES(?,?,?,?,?)",
                (
                    key,
                    seq,
                    str(row.get("role") or ""),
                    str(row.get("content") or ""),
                    now + seq / 1000.0,
                ),
            )

    for key, row in scan["summaries"]:
        con.execute(
            "INSERT OR REPLACE INTO summaries(url_key, summary, title, description, source, error, fetched_at) "
            "VALUES(?,?,?,?,?,?,?)",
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

    for idx, row in enumerate(scan["notifications"]):
        con.execute(
            "INSERT OR REPLACE INTO notifications(id, ts, kind, severity, title, body, event_key, created) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (
                str(row.get("id") or f"evt-{idx}"),
                str(row.get("ts") or ""),
                str(row.get("kind") or ""),
                str(row.get("severity") or "info"),
                str(row.get("title") or ""),
                str(row.get("body") or ""),
                str(row.get("key") or ""),
                now - idx / 1000.0,
            ),
        )

    for key, value in scan["notify_read"].items():
        con.execute(
            "INSERT OR REPLACE INTO notification_reads(user_key, last_read_ts, updated) VALUES(?,?,?)",
            (str(key), str(value or ""), now),
        )

    if scan["watch_state"]:
        con.execute(
            "INSERT OR REPLACE INTO runtime_state(key, value_json, updated) VALUES('main',?,?)",
            (json.dumps(scan["watch_state"], ensure_ascii=False), now),
        )

    for row in scan["snapshots"]:
        con.execute(
            "INSERT OR REPLACE INTO snapshots(src, ref, ep, pos, dur, title, sub, ts, t) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                str(row.get("src") or ""),
                str(row.get("ref") or ""),
                str(row.get("ep") or ""),
                float(row.get("pos") or 0),
                float(row.get("dur") or 0),
                str(row.get("title") or ""),
                str(row.get("sub") or ""),
                str(row.get("ts") or ""),
                float(row.get("t") or 0),
            ),
        )

    for row in scan["plays"]:
        con.execute(
            "INSERT INTO plays(ts, t, src, ref, ep, title, sub) VALUES(?,?,?,?,?,?,?)",
            (
                str(row.get("ts") or ""),
                float(row.get("t") or 0),
                str(row.get("src") or ""),
                str(row.get("ref") or ""),
                str(row.get("ep") or ""),
                str(row.get("title") or ""),
                str(row.get("sub") or ""),
            ),
        )

    for row in scan["audit"]:
        con.execute(
            'INSERT INTO audit(ts, tool, params_json, result_json, "user", chain, step) '
            "VALUES(?,?,?,?,?,?,?)",
            (
                str(row.get("ts") or ""),
                str(row.get("tool") or ""),
                json.dumps(row.get("params") or {}, ensure_ascii=False),
                json.dumps(row.get("result") or {}, ensure_ascii=False),
                str(row.get("user") or ""),
                str(row.get("chain") or ""),
                int(row.get("step") or 0),
            ),
        )

    for page in scan["pages"]:
        con.execute(
            "INSERT OR REPLACE INTO pages(slug, title, is_public, created, bytes, updated) "
            "VALUES(?,?,?,?,?,?)",
            (
                page["slug"],
                page["title"],
                page["public"],
                page["created"],
                page["bytes"],
                page["updated"],
            ),
        )

    return {"imported_at": now, "summary": _summary(scan)}


def _count(con: Any, sql: str) -> int:
    return int(con.execute(sql).fetchone()[0])


def _spread(seq: Iterable[Any], limit: int = 3) -> list[Any]:
    """均匀取最多 limit 条：n<=limit 全取，否则取首/中/尾。"""
    items = list(seq)
    return [items[i] for i in _spread_indices(len(items), limit)]


def _spread_indices(n: int, limit: int = 3) -> list[int]:
    if n <= limit:
        return list(range(n))
    if limit <= 1:
        return [0]
    return sorted({int(round(i * (n - 1) / (limit - 1))) for i in range(limit)})


def _text(value: Any) -> str:
    return str(value or "")


def _int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _float(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def verify_legacy(scan: dict[str, Any], con: Any) -> dict[str, Any]:
    """逐类条数 + 字段/owner 抽样，返回可定位到表的 diffs。

    这是导入事务内和 `db_cli verify --legacy` **共用**的唯一校验实现
    （评审 P0-1）：不能只比条数，否则改坏 bookmark.name、user.password_hash、
    token_hash 或把 annotations.user_id 挪到另一个用户都会假通过。

    抽样规则：每类 `min(3, n)` 条，n>3 时取首/中/尾；bookmarks/favorites
    按用户各抽最多 3 条；chat 抽最多 3 个 user_key、每个 key 再抽最多 3 条；
    annotations 的 owner 从 `scan`（legacy users.json 唯一管理员或显式 owner）
    取得，所有 DB 行都必须等于它，meta.annotations_owner 只作比对对象。
    报告只写字段名，不写 password_hash/token hash 等原值。
    """
    diffs: dict[str, Any] = {}
    checks: dict[str, Any] = {}
    samples: dict[str, Any] = {}

    def record_count(check_name: str, expected: int, actual: int, *, table: str | None = None) -> None:
        checks[check_name] = {"expected": expected, "actual": actual, "ok": expected == actual}
        if expected != actual:
            diffs.setdefault(table or check_name, {}).setdefault("counts", {})[check_name] = {
                "expected": expected,
                "actual": actual,
            }

    def mismatch(key: Any, fields: list[str]) -> dict[str, Any]:
        return {"key": _text(key), "fields": sorted(set(fields))}

    def record_samples(
        table: str, fields: list[str], checked: int, bad: list[dict[str, Any]]
    ) -> None:
        samples[table] = {"fields": fields, "checked": checked, "ok": not bad}
        if bad:
            diffs.setdefault(table, {})["samples"] = {
                "checked": checked,
                "mismatches": bad[:10],
            }

    expected_bindings = _binding_keys(scan)
    annotation_items = sum(len(v) for v in scan["annotations"].values())
    watch_expected = 1 if scan["watch_state"] else 0

    record_count("users", len(scan["users"]), _count(con, "SELECT COUNT(*) FROM users"))
    record_count("bindings", len(expected_bindings), _count(con, "SELECT COUNT(*) FROM bindings"))
    record_count(
        "tokens",
        len(scan["tokens"]) + len(scan["publish_items"]),
        _count(con, "SELECT COUNT(*) FROM tokens"),
    )
    record_count("bookmarks", len(scan["bookmarks"]), _count(con, "SELECT COUNT(*) FROM bookmarks"))
    record_count(
        "favorites",
        sum(len(rows) for _, rows in scan["favorites"]),
        _count(con, "SELECT COUNT(*) FROM favorites"),
    )
    record_count("annotations", len(scan["annotations"]), _count(con, "SELECT COUNT(*) FROM annotations"))
    record_count(
        "annotations_items",
        annotation_items,
        sum(len(_json_list(row["items_json"])) for row in con.execute("SELECT items_json FROM annotations")),
        table="annotations",
    )
    record_count("reminders", len(scan["reminders"]), _count(con, "SELECT COUNT(*) FROM reminders"))
    record_count(
        "notifications", len(scan["notifications"]), _count(con, "SELECT COUNT(*) FROM notifications")
    )
    record_count(
        "notification_reads", len(scan["notify_read"]), _count(con, "SELECT COUNT(*) FROM notification_reads")
    )
    record_count(
        "watch_state",
        watch_expected,
        _count(con, "SELECT COUNT(*) FROM runtime_state WHERE key='main'"),
        table="runtime_state",
    )
    record_count(
        "chat_messages", sum(len(v) for _, v in scan["chat"]), _count(con, "SELECT COUNT(*) FROM chat_messages")
    )
    record_count("summaries", len(scan["summaries"]), _count(con, "SELECT COUNT(*) FROM summaries"))
    record_count("snapshots", len(scan["snapshots"]), _count(con, "SELECT COUNT(*) FROM snapshots"))
    record_count("plays", len(scan["plays"]), _count(con, "SELECT COUNT(*) FROM plays"))
    record_count("audit", len(scan["audit"]), _count(con, "SELECT COUNT(*) FROM audit"))
    record_count("pages", len(scan["pages"]), _count(con, "SELECT COUNT(*) FROM pages"))

    # users: id/name/role/password_hash
    picked = _spread(scan["users"])
    bad: list[dict[str, Any]] = []
    for want in picked:
        uid = _text(want.get("id"))
        row = con.execute(
            "SELECT id, name, role, password_hash FROM users WHERE id=?", (uid,)
        ).fetchone()
        fields: list[str] = []
        if row is None:
            fields.append("missing_row")
        else:
            if _text(row["name"]) != _text(want.get("name")):
                fields.append("name")
            if _text(row["role"]) != ("admin" if want.get("role") == "admin" else "member"):
                fields.append("role")
            if _text(row["password_hash"]) != _text(want.get("password_hash")):
                fields.append("password_hash")
        if fields:
            bad.append(mismatch(uid, fields))
    record_samples("users", ["id", "name", "role", "password_hash"], len(picked), bad)

    # bookmarks: 每用户最多 3 条，逐字段核对 id/name/url/created
    by_user: dict[str, list[dict[str, Any]]] = {}
    for uid, item in scan["bookmarks"]:
        by_user.setdefault(_text(uid), []).append(item)
    checked = 0
    bad = []
    for uid, items in by_user.items():
        for want in _spread(items):
            checked += 1
            bid = _text(want.get("id"))
            row = con.execute(
                "SELECT user_id, id, name, url, created FROM bookmarks WHERE user_id=? AND id=?",
                (uid, bid),
            ).fetchone()
            fields = []
            if row is None:
                fields.append("missing_row")
            else:
                if _text(row["name"]) != _text(want.get("name")):
                    fields.append("name")
                if _text(row["url"]) != _text(want.get("url")):
                    fields.append("url")
                if _int(row["created"]) != _int(want.get("created")):
                    fields.append("created")
            if fields:
                bad.append(mismatch(f"{uid}/{bid}", fields))
    record_samples("bookmarks", ["id", "name", "url", "created"], checked, bad)

    # tokens: personal 与 publish 各最多 3 条，核对 token_id/hash/user/label
    token_samples: list[tuple[str, dict[str, Any], str]] = []
    for digest, row in _spread(scan["tokens"]):
        token_samples.append(("personal", row, _text(digest)))
    for tid, row in _spread(scan["publish_items"].items()):
        token_samples.append(("publish", row, _text(tid)))
    checked = 0
    bad = []
    for kind, want, token_id in token_samples:
        checked += 1
        row = con.execute(
            "SELECT token_id, token_hash, kind, user_id, label FROM tokens WHERE token_id=?",
            (token_id,),
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        else:
            expected_hash = _text(want.get("hash")) or token_id
            expected_user = _text(want.get("user")) or None
            got_user = _text(row["user_id"]) or None
            if _text(row["token_hash"]) != expected_hash:
                fields.append("token_hash")
            if _text(row["kind"]) != kind:
                fields.append("kind")
            if got_user != expected_user:
                fields.append("user_id")
            if _text(row["label"]) != _text(want.get("label")):
                fields.append("label")
        if fields:
            bad.append(mismatch(token_id, fields))
    record_samples("tokens", ["token_id", "token_hash", "kind", "user_id", "label"], checked, bad)

    # bindings: 用户绑定 + vault 凭证合并后抽 3 条
    if expected_bindings:
        want_bind: dict[tuple[str, str], dict[str, Any]] = {}
        for uid, binds in scan["bindings"].items():
            for svc, remote in binds.items():
                want_bind[(_text(uid), _text(svc))] = {"remote_id": _text(remote)}
        for uid, svc, row in scan["vault"]:
            want_bind.setdefault((_text(uid), _text(svc)), {}).update(
                {
                    "username": _text(row.get("username")),
                    "secret_enc": _text(row.get("secret_enc")),
                    "token_user_id": _text(row.get("token_user_id")),
                    "server_id": _text(row.get("server_id")),
                    "updated": _text(row.get("updated")),
                }
            )
        checked = 0
        bad = []
        for key in _spread(list(want_bind)):
            checked += 1
            row = con.execute(
                "SELECT user_id, service, remote_id, username, secret_enc, "
                "token_user_id, server_id, updated FROM bindings "
                "WHERE user_id=? AND service=?",
                key,
            ).fetchone()
            fields = []
            if row is None:
                fields.append("missing_row")
            else:
                want = want_bind[key]
                for column in (
                    "remote_id",
                    "username",
                    "secret_enc",
                    "token_user_id",
                    "server_id",
                    "updated",
                ):
                    if _text(row[column]) != want.get(column, ""):
                        fields.append(column)
            if fields:
                bad.append(mismatch(f"{key[0]}/{key[1]}", fields))
        record_samples(
            "bindings",
            [
                "user_id",
                "service",
                "remote_id",
                "username",
                "secret_enc",
                "token_user_id",
                "server_id",
                "updated",
            ],
            checked,
            bad,
        )

    # favorites: 每用户最多 3 条，核对 title/sub/image/position
    checked = 0
    bad = []
    for uid, rows in scan["favorites"]:
        for pos in _spread_indices(len(rows)):
            checked += 1
            want = rows[pos]
            ref = _text(want.get("ref"))
            row = con.execute(
                "SELECT user_id, ref, title, sub, image, position FROM favorites "
                "WHERE user_id=? AND ref=?",
                (uid, ref),
            ).fetchone()
            fields = []
            if row is None:
                fields.append("missing_row")
            else:
                if _text(row["title"]) != _text(want.get("title")):
                    fields.append("title")
                if _text(row["sub"]) != _text(want.get("sub")):
                    fields.append("sub")
                if _text(row["image"]) != _text(want.get("image")):
                    fields.append("image")
                if _int(row["position"]) != pos:
                    fields.append("position")
            if fields:
                bad.append(mismatch(f"{uid}/{ref}", fields))
    record_samples("favorites", ["user_id", "ref", "title", "sub", "image", "position"], checked, bad)

    # annotations: owner 的真相源是 legacy 源数据（users.json 唯一管理员或显式
    # --annotations-owner），不是 DB 的 meta。这里同时校验：
    # 1) 所有 DB 行的 user_id 都必须等于源 owner（不只抽样到的那几本）；
    # 2) meta.annotations_owner 必须与源 owner 一致（meta 仅作记录，不能自证）。
    owner = _text(scan["annotations_owner"])
    picked_books = _spread(list(scan["annotations"].items()))
    checked = 0
    bad = []
    for book, want_items in picked_books:
        checked += 1
        row = con.execute(
            "SELECT user_id, book_id, items_json FROM annotations WHERE book_id=? AND user_id=?",
            (_text(book), owner),
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
            other = con.execute(
                "SELECT user_id FROM annotations WHERE book_id=? AND user_id<>? LIMIT 1",
                (_text(book), owner),
            ).fetchone()
            if other is not None:
                fields.append("user_id")
        else:
            got = _json_list(row["items_json"])
            want_tuples = [
                (x.get("id"), x.get("cfi"), x.get("text"), x.get("updated")) for x in want_items
            ]
            got_tuples = [(x.get("id"), x.get("cfi"), x.get("text"), x.get("updated")) for x in got]
            if want_tuples != got_tuples:
                fields.append("items")
        if fields:
            bad.append(mismatch(_text(book), fields))
    if owner:
        bad_keys = {item["key"] for item in bad}
        for row in con.execute(
            "SELECT book_id, user_id FROM annotations WHERE user_id<>? "
            "ORDER BY book_id LIMIT 10",
            (owner,),
        ).fetchall():
            key = _text(row["book_id"])
            if key not in bad_keys:
                bad.append(mismatch(key, ["user_id"]))
                bad_keys.add(key)
        meta = con.execute(
            "SELECT value FROM meta WHERE key='annotations_owner'"
        ).fetchone()
        if meta is None or _text(meta["value"]) != owner:
            bad.append(mismatch("meta.annotations_owner", ["owner"]))
    record_samples(
        "annotations",
        ["user_id", "book_id", "items.id", "items.cfi", "items.text", "items.updated"],
        checked,
        bad,
    )

    # reminders: 最多 3 条，核对 id/text/due/fired/user_name
    picked = _spread(scan["reminders"])
    bad = []
    for want in picked:
        rid = _text(want.get("id"))
        row = con.execute(
            "SELECT id, user_name, text, due, fired FROM reminders WHERE id=?", (rid,)
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        else:
            if _text(row["text"]) != _text(want.get("text")):
                fields.append("text")
            if _text(row["due"]) != _text(want.get("due")):
                fields.append("due")
            if _int(row["fired"]) != (1 if want.get("fired") else 0):
                fields.append("fired")
            if _text(row["user_name"]) != _text(want.get("user")):
                fields.append("user_name")
        if fields:
            bad.append(mismatch(rid, fields))
    record_samples("reminders", ["id", "text", "due", "fired", "user_name"], len(picked), bad)

    # notifications: 最多 3 条
    picked = _spread(scan["notifications"])
    bad = []
    for want in picked:
        nid = _text(want.get("id"))
        row = con.execute(
            "SELECT id, ts, kind, severity, title, body FROM notifications WHERE id=?", (nid,)
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        else:
            for column, source in (
                ("ts", "ts"),
                ("kind", "kind"),
                ("severity", "severity"),
                ("title", "title"),
                ("body", "body"),
            ):
                expected = _text(want.get(source))
                if column == "severity" and not expected:
                    expected = "info"
                if _text(row[column]) != expected:
                    fields.append(column)
        if fields:
            bad.append(mismatch(nid, fields))
    record_samples("notifications", ["id", "ts", "kind", "severity", "title", "body"], len(picked), bad)

    # notification_reads: 最多 3 个 key
    keys = _spread(list(scan["notify_read"]))
    bad = []
    for key in keys:
        row = con.execute(
            "SELECT last_read_ts FROM notification_reads WHERE user_key=?", (_text(key),)
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        elif _text(row["last_read_ts"]) != _text(scan["notify_read"][key]):
            fields.append("last_read_ts")
        if fields:
            bad.append(mismatch(key, fields))
    record_samples("notification_reads", ["user_key", "last_read_ts"], len(keys), bad)

    # runtime_state: 值必须与旧 watch_state.json 完全一致
    if scan["watch_state"]:
        row = con.execute(
            "SELECT value_json FROM runtime_state WHERE key='main'"
        ).fetchone()
        bad = []
        if row is None:
            bad.append(mismatch("main", ["missing_row"]))
        else:
            try:
                got_state = json.loads(row["value_json"] or "{}")
            except (json.JSONDecodeError, TypeError):
                got_state = None
            if got_state != scan["watch_state"]:
                bad.append(mismatch("main", ["value_json"]))
        record_samples("runtime_state", ["value_json"], 1, bad)

    # summaries: 最多 3 条
    picked = _spread(scan["summaries"])
    bad = []
    for key, want in picked:
        row = con.execute(
            "SELECT url_key, source, fetched_at, title FROM summaries WHERE url_key=?",
            (_text(key),),
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        else:
            if _text(row["source"]) != _text(want.get("source")):
                fields.append("source")
            if _float(row["fetched_at"]) != _float(want.get("fetched_at")):
                fields.append("fetched_at")
            if _text(row["title"]) != _text(want.get("title")):
                fields.append("title")
        if fields:
            bad.append(mismatch(key, fields))
    record_samples("summaries", ["url_key", "source", "fetched_at", "title"], len(picked), bad)

    # snapshots: 最多 3 条
    picked = _spread(scan["snapshots"])
    bad = []
    for want in picked:
        key = (_text(want.get("src")), _text(want.get("ref")), _text(want.get("ep")))
        row = con.execute(
            "SELECT pos, dur, title, ts, t FROM snapshots WHERE src=? AND ref=? AND ep=?", key
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        else:
            if _float(row["pos"]) != _float(want.get("pos")):
                fields.append("pos")
            if _float(row["dur"]) != _float(want.get("dur")):
                fields.append("dur")
            if _text(row["title"]) != _text(want.get("title")):
                fields.append("title")
            if _text(row["ts"]) != _text(want.get("ts")):
                fields.append("ts")
            if _float(row["t"]) != _float(want.get("t")):
                fields.append("t")
        if fields:
            bad.append(mismatch("/".join(key), fields))
    record_samples("snapshots", ["src", "ref", "ep", "pos", "dur", "title", "ts", "t"], len(picked), bad)

    # chat: 最多 3 个 user_key，每个 key 最多 3 条消息
    entries = list(scan["chat"])
    keys = _spread([key for key, _ in entries])
    rows_by_key = {_text(key): rows for key, rows in entries}
    checked = 0
    bad = []
    for key in keys:
        rows = rows_by_key[_text(key)]
        for seq in _spread_indices(len(rows)):
            checked += 1
            want = rows[seq]
            row = con.execute(
                "SELECT role, content FROM chat_messages WHERE user_key=? AND seq=?",
                (_text(key), seq),
            ).fetchone()
            fields = []
            if row is None:
                fields.append("missing_row")
            else:
                if _text(row["role"]) != _text(want.get("role")):
                    fields.append("role")
                if _text(row["content"]) != _text(want.get("content")):
                    fields.append("content")
            if fields:
                bad.append(mismatch(f"{key}/{seq}", fields))
    record_samples("chat_messages", ["user_key", "seq", "role", "content"], checked, bad)

    # pages: 最多 3 条
    picked = _spread(sorted(scan["pages"], key=lambda p: p["slug"]))
    bad = []
    for want in picked:
        slug = _text(want.get("slug"))
        row = con.execute(
            "SELECT slug, title, is_public, bytes FROM pages WHERE slug=?", (slug,)
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        else:
            if _text(row["title"]) != _text(want.get("title")):
                fields.append("title")
            if _int(row["is_public"]) != _int(want.get("public")):
                fields.append("is_public")
            if _int(row["bytes"]) != _int(want.get("bytes")):
                fields.append("bytes")
        if fields:
            bad.append(mismatch(slug, fields))
    record_samples("pages", ["slug", "title", "is_public", "bytes"], len(picked), bad)

    # audit: 按插入顺序抽首/中/尾，核对 ts/tool
    indices = _spread_indices(len(scan["audit"]))
    bad = []
    for idx in indices:
        want = scan["audit"][idx]
        row = con.execute(
            "SELECT ts, tool FROM audit ORDER BY id LIMIT 1 OFFSET ?", (idx,)
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        else:
            if _text(row["ts"]) != _text(want.get("ts")):
                fields.append("ts")
            if _text(row["tool"]) != _text(want.get("tool")):
                fields.append("tool")
        if fields:
            bad.append(mismatch(idx, fields))
    record_samples("audit", ["ts", "tool"], len(indices), bad)

    # plays: 按插入顺序抽首/中/尾，核对 t/src/ref
    indices = _spread_indices(len(scan["plays"]))
    bad = []
    for idx in indices:
        want = scan["plays"][idx]
        row = con.execute(
            "SELECT t, src, ref FROM plays ORDER BY id LIMIT 1 OFFSET ?", (idx,)
        ).fetchone()
        fields = []
        if row is None:
            fields.append("missing_row")
        else:
            if _float(row["t"]) != _float(want.get("t")):
                fields.append("t")
            if _text(row["src"]) != _text(want.get("src")):
                fields.append("src")
            if _text(row["ref"]) != _text(want.get("ref")):
                fields.append("ref")
        if fields:
            bad.append(mismatch(idx, fields))
    record_samples("plays", ["t", "src", "ref"], len(indices), bad)

    return {"ok": not diffs, "diffs": diffs, "checks": checks, "samples": samples}


def _verify(con: Any, scan: dict[str, Any], report: dict[str, Any]) -> None:
    """导入事务内的校验：任何条数/字段/owner 不一致都抛错，让外层回滚。"""
    result = verify_legacy(scan, con)
    if not result["ok"]:
        tables = "、".join(sorted(result["diffs"]))
        raise LegacyImportError(
            f"迁移校验不一致（{tables}），已回滚；"
            "请用 db_cli verify --legacy 查看具体表/字段"
        )
    report["checks"] = result["checks"]
    report["samples"] = result["samples"]
    report["annotations_owner"] = scan["annotations_owner"] or None
    report["trimmed"] = scan["trimmed"]
    report["retained"] = scan["retained"]
    report["bad_lines"] = {k: len(v) for k, v in scan["bad_lines"].items()}


def _json_list(raw: Any) -> list[Any]:
    try:
        value = json.loads(raw or "[]")
    except (json.JSONDecodeError, TypeError):
        return []
    return value if isinstance(value, list) else []
