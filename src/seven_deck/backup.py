"""状态库备份与恢复（decisions/0084）。

- 迁移前：`backups/pre-migrate-v<from>-v<to>-<UTC>.db`（`.backup`，不是 `cp`）；
  首次没有旧库时写一个空 v0 基线，恢复流程统一。
- legacy JSON：`backups/json-<UTC>/`，0600，附 `SHA256SUMS`；不备份密钥文件。
- 每日：`backups/daily/deck-YYYYMMDD.db`，同名不重复，保留最新 14 份。
- 恢复：校验来源 → 安全备份当前 → 清 WAL/SHM → 原子替换 → 重新 initialize。
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import db

#: 参与 legacy 备份的文件名（不含 session.key / vault.key：密钥单独离线备份）
LEGACY_FILES = (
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
    "plays.log",
    "writes.log",
    "publish_tokens.json",
)

DAILY_KEEP = 14
_DAILY_RE = "deck-"


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def backups_dir(*, create: bool = True) -> Path:
    d = db.data_dir(create=create) / "backups"
    if create:
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            os.chmod(d, 0o700)
    return d


def daily_dir(*, create: bool = True) -> Path:
    d = backups_dir(create=create) / "daily"
    if create:
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


def _harden(path: Path) -> None:
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def _quick_check(path: Path) -> str:
    try:
        con = sqlite3.connect(str(path))
    except sqlite3.Error as exc:
        raise db.DatabaseError(f"备份文件打不开：{path.name}") from exc
    try:
        row = con.execute("PRAGMA quick_check").fetchone()
        return str(row[0]) if row else "unknown"
    finally:
        con.close()


def backup_database(dest: Path, *, source: Path | None = None) -> Path:
    """用 SQLite 在线备份 API 复制数据库（WAL 一致）。"""
    src = source or db.db_path()
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = dest.with_name(dest.name + f".tmp-{os.getpid()}")
    with contextlib.suppress(FileNotFoundError):
        tmp.unlink()
    # 先按 0600 预创建临时文件，避免 sqlite 按 umask 建出 0644 的短暂窗口
    # （评审 P3-1）。写入/rename 后再 _harden 一次。
    if not tmp.exists():
        fd = os.open(tmp, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
    _harden(tmp)
    try:
        source_con = sqlite3.connect(str(src))
        try:
            target_con = sqlite3.connect(str(tmp))
            try:
                source_con.backup(target_con)
            finally:
                target_con.close()
        finally:
            source_con.close()
        check = _quick_check(tmp)
        if check.lower() != "ok":
            raise db.DatabaseError(f"备份 quick_check 失败：{check}")
        os.replace(tmp, dest)
        _harden(dest)
        return dest
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise


def _empty_baseline(dest: Path, version: int = 0) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(FileNotFoundError):
        dest.unlink()
    con = sqlite3.connect(str(dest))
    try:
        con.execute(f"PRAGMA user_version={int(version)}")
        con.commit()
    finally:
        con.close()
    _harden(dest)
    return dest


def pre_migrate_backup(*, db_exists: bool, from_version: int, to_version: int) -> dict[str, Any]:
    """迁移前快照。失败必须抛错，让调用方中止迁移。"""
    stamp = _utc()
    name = f"pre-migrate-v{from_version}-v{to_version}-{stamp}-{os.getpid()}.db"
    dest = backups_dir() / name
    if db_exists:
        backup_database(dest)
    else:
        _empty_baseline(dest, 0)
    return {"db": str(dest), "empty_baseline": not db_exists}


def legacy_files_backup() -> dict[str, Any]:
    """把 legacy JSON/日志复制到独立目录并写 SHA256SUMS。"""
    root = db.data_dir(create=False)
    out = backups_dir() / f"json-{_utc()}"
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    with contextlib.suppress(OSError):
        os.chmod(out, 0o700)
    copied: list[str] = []
    sums: list[str] = []
    for name in LEGACY_FILES:
        src = root / name
        if not src.is_file():
            continue
        dst = out / name
        shutil.copyfile(src, dst)
        _harden(dst)
        digest = hashlib.sha256(dst.read_bytes()).hexdigest()
        sums.append(f"{digest}  {name}\n")
        copied.append(name)
    # pages 的元数据也要进 JSON 备份；HTML 本体不复制（体积大且原位不动）。
    pages_root = root / "pages"
    if pages_root.is_dir():
        for meta in sorted(pages_root.glob("*/meta.json")):
            rel = Path("pages") / meta.parent.name / "meta.json"
            dst = out / rel
            dst.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            shutil.copyfile(meta, dst)
            _harden(dst)
            digest = hashlib.sha256(dst.read_bytes()).hexdigest()
            sums.append(f"{digest}  {rel.as_posix()}\n")
            copied.append(rel.as_posix())
    if sums:
        sum_file = out / "SHA256SUMS"
        sum_file.write_text("".join(sums), encoding="utf-8")
        _harden(sum_file)
    return {"dir": str(out), "files": copied, "count": len(copied)}


def daily_backup(*, keep: int = DAILY_KEEP) -> dict[str, Any]:
    """每日一份；同日重复触发直接返回已有文件。"""
    if not db.db_path().exists():
        raise db.DatabaseError("状态库还不存在，先 initialize")
    day = datetime.now(timezone.utc).strftime("%Y%m%d")
    dest = daily_dir() / f"{_DAILY_RE}{day}.db"
    if dest.exists():
        return {"path": str(dest), "created": False, "pruned": []}
    backup_database(dest)
    pruned = prune_daily(keep=keep)
    return {"path": str(dest), "created": True, "pruned": pruned}


def prune_daily(*, keep: int = DAILY_KEEP) -> list[str]:
    keep = max(1, int(keep))
    files = sorted(
        (p for p in daily_dir(create=False).glob(f"{_DAILY_RE}*.db") if p.is_file()),
        key=lambda p: p.name,
        reverse=True,
    )
    removed: list[str] = []
    for old in files[keep:]:
        with contextlib.suppress(OSError):
            old.unlink()
            removed.append(old.name)
    return removed


def restore(
    source: str | Path,
    *,
    yes: bool = False,
    migrate: bool = True,
    safety_backup: bool = True,
) -> dict[str, Any]:
    """从备份恢复。默认先给当前库做安全备份，失败不动原库。"""
    if not yes:
        raise db.DatabaseError("恢复是破坏性操作，请显式传 --yes")
    src = Path(source)
    if not src.is_file():
        raise db.DatabaseError(f"备份文件不存在：{src}")
    try:
        con = sqlite3.connect(str(src))
        try:
            integrity = str(con.execute("PRAGMA integrity_check").fetchone()[0])
            version = int(con.execute("PRAGMA user_version").fetchone()[0])
        finally:
            con.close()
    except sqlite3.Error as exc:
        raise db.DatabaseError(f"备份文件不是有效的 SQLite 库：{src.name}") from exc
    if integrity.lower() != "ok":
        raise db.DatabaseError(f"备份完整性检查失败：{integrity}")
    if version > db.SCHEMA_VERSION:
        raise db.DatabaseError(f"备份版本 v{version} 高于代码支持 v{db.SCHEMA_VERSION}")

    target = db.db_path()
    safety: str | None = None
    if safety_backup and target.exists():
        safety = str(backup_database(backups_dir() / f"pre-restore-{_utc()}-{os.getpid()}.db"))

    tmp = target.with_name(target.name + f".restore-{os.getpid()}")
    shutil.copyfile(src, tmp)
    _harden(tmp)
    # 先清 WAL/SHM，再原子替换，避免旧 WAL 覆盖新文件
    for suffix in ("-wal", "-shm"):
        with contextlib.suppress(FileNotFoundError):
            Path(str(target) + suffix).unlink()
    os.replace(tmp, target)
    _harden(target)
    db.reset_cache()

    report: dict[str, Any] = {
        "restored": str(target),
        "from": str(src),
        "safety_backup": safety,
        "migrated": {},
    }
    if migrate:
        try:
            report["migrated"] = db.initialize(import_legacy=True, backup=False)
        except BaseException:
            # 恢复出来的库如果连 initialize 都过不了，回退到安全备份，别把原库留成半坏状态。
            if safety:
                for suffix in ("-wal", "-shm"):
                    with contextlib.suppress(FileNotFoundError):
                        Path(str(target) + suffix).unlink()
                shutil.copyfile(safety, target)
                _harden(target)
                db.reset_cache()
            raise
    return report


def list_backups() -> dict[str, list[str]]:
    def _names(p: Path) -> list[str]:
        if not p.is_dir():
            return []
        return sorted((x.name for x in p.iterdir() if x.is_file()), reverse=True)

    return {"pre_migrate": _names(backups_dir(create=False)), "daily": _names(daily_dir(create=False))}
