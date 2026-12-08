"""SQLite 状态库（decisions/0084）。

`.data/` 下原来散着 15 个 JSON/日志文件，Web 进程、MCP stdio 进程、巡检任务
三个写者共用同一份文件，`_load() → 改 → _save()` 没有跨进程锁，并发写会丢。
这里把状态收进一个 SQLite 文件（WAL），所有写走 `BEGIN IMMEDIATE` + 短事务。

几条硬规矩：

- `PRAGMA user_version` 是唯一的 schema 版本事实源；`migrations/000N_*.sql`
  按版本号顺序幂等执行，任一文件失败就回滚并拒绝启动。
- 不用 `executescript`：它会隐式提交，迁移事务会被撕开。
- 运行时路径全部现取（`DECK_DATA_DIR` / `DECK_DB_PATH`），导入模块时不建目录。
- DB / WAL / SHM 文件 0600，数据目录 0700。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import re
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .config import ROOT

SCHEMA_VERSION = 3
MIGRATIONS_DIR = Path(__file__).with_name("migrations")
_MIGRATION_RE = re.compile(r"^(\d{4})_([a-z0-9_]+)\.sql$")

#: 健康检查必须看到的业务表（meta/schema_migrations 是框架表）。
REQUIRED_TABLES = frozenset(
    {
        "users",
        "bindings",
        "tokens",
        "bookmarks",
        "favorites",
        "annotations",
        "reminders",
        "pages",
        "notifications",
        "notification_reads",
        "plays",
        "audit",
        "jobs",
        "snapshots",
        "pending_confirms",
        "handoff_jti",
        "chat_messages",
        "summaries",
        "runtime_state",
        "probe_cache",
        "meta",
        "catalog_items",
        "catalog_contributors",
        "catalog_tags",
        "catalog_aliases",
        "catalog_fts",
        "catalog_sync_state",
        "catalog_user_shelf",
        "catalog_user_notes",
        "family_mcp_tokens",
    }
)

#: 每个解析后的路径只真正跑一次迁移；restore 之后调用 `reset_cache()`。
_ready: set[str] = set()
_ready_lock = threading.Lock()
_init_lock = threading.Lock()


class DatabaseError(RuntimeError):
    """数据库层的基线错误。"""


class StorageUnavailable(DatabaseError):
    """库文件不可读/不可写：接口应返回 503，不能假装成功。"""


class StorageBusy(DatabaseError):
    """写锁等待超时：接口应返回 503 storage_busy。"""


class SchemaVersionError(DatabaseError):
    """代码与数据版本对不上（迁移文件缺失/校验和不符/库比代码新）。"""


class DatabaseMigrationError(DatabaseError):
    """迁移文件执行失败。"""


# ── 路径 ────────────────────────────────────────────────────────────────

def data_dir(*, create: bool = True) -> Path:
    """数据目录。默认仓库下 `.data/`；`DECK_DATA_DIR` 可覆盖。

    返回值统一为绝对路径：相对 `DECK_DATA_DIR`（例如 `.env` 里写 `.data`）
    也能用于 `Path.as_uri()`，否则只读校验会抛 ValueError，健康检查误报 503
    （评审 P2-2）。
    """
    raw = os.getenv("DECK_DATA_DIR", "").strip()
    p = Path(raw).expanduser() if raw else ROOT / ".data"
    if not p.is_absolute():
        p = Path.cwd() / p
    p = p.resolve()
    if create:
        p.mkdir(parents=True, exist_ok=True, mode=0o700)
        with contextlib.suppress(OSError):
            os.chmod(p, 0o700)
    return p


def db_path() -> Path:
    """DB 路径（绝对）。`DECK_DB_PATH` 优先于 `DECK_DATA_DIR`。"""
    raw = os.getenv("DECK_DB_PATH", "").strip()
    if raw:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = Path.cwd() / p
        return p.resolve()
    return (data_dir(create=False) / "deck.db").resolve()


def reset_cache() -> None:
    with _ready_lock:
        _ready.clear()


def _harden(path: Path) -> None:
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def harden_db_files() -> None:
    """DB 及其 WAL/SHM 只许本账号读。"""
    p = db_path()
    for f in (p, Path(str(p) + "-wal"), Path(str(p) + "-shm")):
        if f.exists():
            _harden(f)


def _precreate(path: Path) -> None:
    """用 0600 预创建空文件，别让 sqlite 按 umask 建出 0644。"""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not path.exists():
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
    _harden(path)


# ── 连接与 PRAGMA ───────────────────────────────────────────────────────

_PRAGMAS = (
    "PRAGMA foreign_keys=ON",
    "PRAGMA synchronous=NORMAL",
)


def _connect_raw(timeout_ms: int = 5000) -> sqlite3.Connection:
    p = db_path()
    existed = p.exists()
    try:
        _precreate(p)
        con = sqlite3.connect(str(p), timeout=max(timeout_ms, 1) / 1000.0, isolation_level=None)
    except (OSError, sqlite3.Error) as exc:  # noqa: PERF203
        raise StorageUnavailable(f"打不开状态库：{p}") from exc
    con.row_factory = sqlite3.Row
    for pragma in _PRAGMAS:
        con.execute(pragma)
    con.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
    if not existed:
        _harden(p)
    return con


def _is_busy(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _ensure_ready(import_legacy: bool = True, backup: bool = True) -> None:
    p = str(db_path().resolve())
    with _ready_lock:
        if p in _ready:
            return
    # 同进程多线程同时首次访问时，只让一个线程跑迁移，其余等它完成。
    with _init_lock:
        with _ready_lock:
            if p in _ready:
                return
        initialize(import_legacy=import_legacy, backup=backup)
        with _ready_lock:
            _ready.add(p)


@contextlib.contextmanager
def connect(timeout_ms: int = 5000, *, initialize: bool = True) -> Iterator[sqlite3.Connection]:
    """短连接。默认保证 schema 已就绪（测试里不必手动 initialize）。"""
    if initialize:
        _ensure_ready()
    con = _connect_raw(timeout_ms)
    try:
        yield con
    finally:
        con.close()
        harden_db_files()


@contextlib.contextmanager
def read_conn(timeout_ms: int = 5000) -> Iterator[sqlite3.Connection]:
    with connect(timeout_ms) as con:
        yield con


@contextlib.contextmanager
def read_existing(timeout_ms: int = 5000) -> Iterator[sqlite3.Connection]:
    """只读打开**已存在**的库：不建库、不迁移、不导入。

    `db_cli verify` 用它做纯检查（评审 P2-7）。WAL 库在存在 `-shm` 时
    可以用 `mode=ro` 打开；极少数只剩 `-wal` 没 `-shm` 的组合会打不开，
    此时退回普通连接（仍然不会创建 DB / 跑迁移）。
    """
    p = db_path()
    if not p.is_file():
        raise StorageUnavailable(f"状态库不存在：{p}")
    con: sqlite3.Connection | None = None
    try:
        con = sqlite3.connect(
            p.as_uri() + "?mode=ro",
            uri=True,
            timeout=max(timeout_ms, 1) / 1000.0,
            isolation_level=None,
        )
        con.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
    except sqlite3.Error:
        if con is not None:
            con.close()
        con = None
    if con is None:
        # `p` 已确认存在，这里不会新建 DB；只是打开已有文件读。
        con = _connect_raw(timeout_ms)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA foreign_keys=ON")
        con.execute(f"PRAGMA busy_timeout={int(timeout_ms)}")
        yield con
    finally:
        con.close()
        harden_db_files()


@contextlib.contextmanager
def write_tx(timeout_ms: int = 5000) -> Iterator[sqlite3.Connection]:
    """写事务：`BEGIN IMMEDIATE`，只在拿锁阶段重试。

    COMMIT 也可能因为别的写者占用而 busy；它同样要映射成 `StorageBusy`，
    否则接口会拿到裸 `sqlite3.OperationalError` 变成 500（评审 P1-1）。
    """
    _ensure_ready()
    con = _connect_raw(timeout_ms)
    try:
        begun = False
        for attempt in range(3):
            try:
                con.execute("BEGIN IMMEDIATE")
                begun = True
                break
            except sqlite3.OperationalError as exc:
                if _is_busy(exc):
                    if attempt < 2:
                        time.sleep(0.02 * (attempt + 1) + random.random() * 0.02)
                        continue
                    raise StorageBusy("状态库忙，稍后再试") from exc
                raise StorageUnavailable(f"状态库无法开始写事务：{exc}") from exc
        if not begun:  # pragma: no cover - 循环只在成功/抛错时结束
            raise StorageBusy("状态库忙，稍后再试")
        try:
            yield con
            try:
                con.execute("COMMIT")
            except sqlite3.OperationalError as exc:
                if _is_busy(exc):
                    raise StorageBusy("状态库忙，稍后再试") from exc
                raise
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                con.execute("ROLLBACK")
            raise
    finally:
        con.close()
        harden_db_files()


# ── migration ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Migration:
    version: int
    path: Path
    text: str
    sha256: str


def _scan_migrations() -> list[Migration]:
    if not MIGRATIONS_DIR.is_dir():
        raise SchemaVersionError(f"找不到迁移目录：{MIGRATIONS_DIR}")
    found: list[Migration] = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        m = _MIGRATION_RE.match(path.name)
        if not m:
            raise SchemaVersionError(f"迁移文件名不合法：{path.name}")
        text = path.read_text(encoding="utf-8")
        found.append(
            Migration(
                version=int(m.group(1)),
                path=path,
                text=text,
                sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            )
        )
    if not found:
        raise SchemaVersionError("没有任何迁移文件")
    for i, mig in enumerate(found, 1):
        if mig.version != i:
            raise SchemaVersionError(f"迁移版本不连续：期望 {i:04d}，实际 {mig.version:04d}")
    return found


def _split_sql(text: str) -> list[str]:
    """按完整语句切分；不用 `executescript`（它隐式提交）。"""
    out: list[str] = []
    buf = ""
    for line in text.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            stmt = buf.strip()
            if stmt:
                out.append(stmt)
            buf = ""
    if buf.strip() and not all(
        not ln.strip() or ln.strip().startswith("--") for ln in buf.splitlines()
    ):
        raise SchemaVersionError("迁移文件最后一条 SQL 没有分号")
    return out


def _table_exists(con: sqlite3.Connection, name: str) -> bool:
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _bootstrap_migrations_table(con: sqlite3.Connection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
          version INTEGER PRIMARY KEY,
          filename TEXT NOT NULL,
          sha256 TEXT NOT NULL,
          applied_at TEXT NOT NULL
        )
        """
    )


def _validate_applied(con: sqlite3.Connection, migrations: list[Migration], version: int) -> None:
    if version > len(migrations):
        raise SchemaVersionError(
            f"状态库版本 v{version} 高于代码支持的 v{len(migrations)}（代码旧于数据），拒绝打开"
        )
    if version == 0:
        return
    if not _table_exists(con, "schema_migrations"):
        raise SchemaVersionError("状态库有 user_version 但缺 schema_migrations，拒绝打开")
    rows = con.execute(
        "SELECT version, filename, sha256 FROM schema_migrations ORDER BY version"
    ).fetchall()
    if len(rows) != version:
        raise SchemaVersionError(
            f"schema_migrations 行数 {len(rows)} 与 user_version {version} 不一致"
        )
    for row in rows:
        mig = migrations[int(row["version"]) - 1]
        if row["filename"] != mig.path.name or row["sha256"] != mig.sha256:
            raise SchemaVersionError(f"迁移文件被改过：{mig.path.name}")


def _apply_migrations(con: sqlite3.Connection, migrations: list[Migration]) -> list[int]:
    applied: list[int] = []
    for mig in migrations:
        con.execute("BEGIN IMMEDIATE")
        try:
            version = int(con.execute("PRAGMA user_version").fetchone()[0])
            if version > len(migrations):
                raise SchemaVersionError(f"状态库版本 v{version} 高于代码支持版本")
            if version >= mig.version:
                con.execute("COMMIT")
                continue
            for stmt in _split_sql(mig.text):
                con.execute(stmt)
            con.execute(f"PRAGMA user_version={mig.version}")
            con.execute(
                "INSERT OR REPLACE INTO schema_migrations(version, filename, sha256, applied_at) "
                "VALUES(?,?,?,?)",
                (
                    mig.version,
                    mig.path.name,
                    mig.sha256,
                    time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
                ),
            )
            con.execute("COMMIT")
            applied.append(mig.version)
        except BaseException:
            with contextlib.suppress(sqlite3.Error):
                con.execute("ROLLBACK")
            raise
    return applied


def now_marker() -> tuple[str, int]:
    """返回 (ISO 微秒时间, epoch 纳秒)。纳秒用于严格比较文件 mtime。"""
    ns = time.time_ns()
    iso = datetime.fromtimestamp(ns / 1_000_000_000).isoformat(timespec="microseconds")
    return iso, ns


def _legacy_report(con: sqlite3.Connection) -> dict[str, Any]:
    raw = _meta_get(con, "legacy_import_report")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _is_no_legacy_report(con: sqlite3.Connection) -> bool:
    return str(_legacy_report(con).get("skipped") or "") == "no_legacy"


def _marker_ns(con: sqlite3.Connection) -> int | None:
    raw_ns = _meta_get(con, "legacy_json_imported_ns")
    if raw_ns and str(raw_ns).strip().isdigit():
        return int(str(raw_ns).strip())
    raw = _meta_get(con, "legacy_json_imported")
    if not raw:
        return None
    try:
        return int(datetime.fromisoformat(raw).timestamp() * 1_000_000_000)
    except (ValueError, OverflowError):
        raise DatabaseMigrationError("meta.legacy_json_imported 时间格式损坏，拒绝启动")


def _check_legacy_mtime(
    con: sqlite3.Connection, *, allow_late: bool = False
) -> None:
    """启动守卫：导入后又出现的 legacy 文件 → 拒绝启动，绝不静默忽略。

    - 首次启动时明确没有 legacy 文件（报告 `skipped=no_legacy`）后，磁盘上
      只要再出现任何 legacy 文件就拒绝；审核/修复后由人工执行
      `db_cli migrate --force-legacy-import` 显式导入。这样晚到的 JSON 不会
      因为标记已存在而被静默丢掉（评审 P1-3）。
    - 正常导入后，文件 mtime 必须早于导入标记（纳秒级，不再有 +2s 容差）。
    """
    raw = _meta_get(con, "legacy_json_imported")
    if raw is None:
        return
    from .legacy_import import JSON_FILES, LOG_FILES, has_legacy

    if not raw:
        if has_legacy() and not allow_late:
            raise DatabaseMigrationError(
                "meta.legacy_json_imported 为空但磁盘上出现 legacy 文件；"
                "无法判断它们是否在首次建库后被回写，拒绝启动。"
                "请先停掉旧进程，确认后用 db_cli migrate --force-legacy-import 重新导入"
            )
        return
    if not allow_late and _is_no_legacy_report(con) and has_legacy():
        raise DatabaseMigrationError(
            "首次建库时没有 legacy 文件，现在磁盘上出现了 legacy JSON/日志；"
            "为避免静默丢数据，拒绝启动。请先停掉旧进程，确认后用 "
            "db_cli migrate --force-legacy-import 显式导入"
        )
    marker_ns = _marker_ns(con)
    if marker_ns is None:
        return
    root = data_dir(create=False)
    for name in JSON_FILES + LOG_FILES:
        path = root / name
        if not path.is_file():
            continue
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            continue
        if mtime_ns > marker_ns and not allow_late:
            raise DatabaseMigrationError(
                f"{name} 在导入后又被修改（mtime 晚于导入时间）；"
                "请先停掉旧进程，确认数据后再重跑迁移"
            )


def _meta_get(con: sqlite3.Connection, key: str) -> str | None:
    if not _table_exists(con, "meta"):
        return None
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return str(row["value"]) if row is not None else None


def _write_no_legacy_marker(con: sqlite3.Connection) -> None:
    """首次建库且确实没有 legacy 文件：写「已检查」标记（同一事务内复查）。

    标记写入前、写入后各再查一次 `has_legacy()`。若文件恰好在检查窗口出现，
    直接抛错回滚，让进程非 0 退出；不会出现「标记写了、数据却没导」。
    """
    from .legacy_import import has_legacy

    iso, ns = now_marker()
    report = json.dumps(
        {"skipped": "no_legacy", "checked_at": iso}, ensure_ascii=False
    )
    con.execute("BEGIN IMMEDIATE")
    try:
        if _meta_get(con, "legacy_json_imported") is None:
            if has_legacy():
                raise DatabaseMigrationError(
                    "初始化检查期间出现 legacy 文件；本次不写「无 legacy」标记，"
                    "请重启由迁移流程导入"
                )
            con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('legacy_json_imported', ?)",
                (iso,),
            )
            con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('legacy_json_imported_ns', ?)",
                (str(ns),),
            )
            con.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES('legacy_import_report', ?)",
                (report,),
            )
            if has_legacy():
                raise DatabaseMigrationError(
                    "写入「无 legacy」标记期间出现 legacy 文件；已回滚，"
                    "请重启由迁移流程导入"
                )
        con.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            con.execute("ROLLBACK")
        raise


def initialize(
    *,
    import_legacy: bool = True,
    backup: bool = True,
    annotations_owner: str = "",
    dry_run: bool = False,
    force_legacy_import: bool = False,
) -> dict[str, Any]:
    """幂等初始化：建表 / 迁移 / 首次导入 legacy JSON。

    返回报告：`{"version", "applied", "imported", "backup"}`。
    任一步失败都抛 `DatabaseError` 子类；调用方应让进程非 0 退出。

    `force_legacy_import` 只给 `db_cli migrate --force-legacy-import` 用：
    首次建库时确认没有 legacy、之后又出现旧文件的场景，必须人工显式导入，
    不允许启动流程静默忽略。
    """
    migrations = _scan_migrations()
    p = db_path()
    if dry_run:
        # 只读预演：不建目录、不建库、不改文件
        import json as _json

        from . import legacy_import

        report = legacy_import.dry_run_report(annotations_owner)
        report["target_version"] = len(migrations)
        report["db_exists"] = p.exists()
        return _json.loads(_json.dumps(report, ensure_ascii=False))

    data_dir(create=True)
    from . import legacy_import as _legacy

    _legacy.harden_permissions()
    existed = p.exists()
    try:
        _precreate(p)
    except OSError as exc:
        raise StorageUnavailable(f"状态库不可写：{p}") from exc

    con = _connect_raw(timeout_ms=30000)
    try:
        con.execute("PRAGMA busy_timeout=30000")
        mode = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        for attempt in range(5):
            if mode == "wal":
                break
            try:
                mode = str(con.execute("PRAGMA journal_mode=WAL").fetchone()[0]).lower()
            except sqlite3.OperationalError as exc:
                if not _is_busy(exc) or attempt == 4:
                    raise StorageUnavailable("无法开启 WAL 模式") from exc
                time.sleep(0.1 * (attempt + 1))
        if mode != "wal":
            raise StorageUnavailable(f"状态库不是 WAL 模式（{mode}）")
        _bootstrap_migrations_table(con)

        version = int(con.execute("PRAGMA user_version").fetchone()[0])
        _validate_applied(con, migrations, version)

        from . import legacy_import

        _check_legacy_mtime(con, allow_late=force_legacy_import)
        marker = _meta_get(con, "legacy_json_imported")
        no_legacy_marker = _is_no_legacy_report(con)
        legacy_present = legacy_import.has_legacy()
        if (
            force_legacy_import
            and marker is not None
            and not no_legacy_marker
        ):
            raise DatabaseMigrationError(
                "库里已有 legacy 导入记录，拒绝 --force-legacy-import 重复导入"
            )
        needs_import = bool(
            import_legacy
            and legacy_present
            and (marker is None or force_legacy_import)
        )
        needs_migration = version < len(migrations)

        backup_info: dict[str, Any] = {}
        if backup and (needs_migration or needs_import):
            from . import backup as backup_mod

            backup_info = backup_mod.pre_migrate_backup(
                db_exists=existed,
                from_version=version,
                to_version=len(migrations),
            )
            if needs_import:
                backup_info["legacy"] = backup_mod.legacy_files_backup()

        applied = _apply_migrations(con, migrations)

        imported: dict[str, Any] = {}
        if needs_import:
            imported = legacy_import.import_all(
                con,
                annotations_owner=annotations_owner or os.getenv("DECK_ANNOTATIONS_OWNER", ""),
                force=force_legacy_import,
            )
        elif import_legacy and marker is None:
            # 没有 legacy 文件时也留一个带纳秒时间戳的「已检查」标记；
            # 之后出现的旧文件由 `_check_legacy_mtime` 显式拒绝，不静默忽略。
            _write_no_legacy_marker(con)

        # 启动窗口内可能有旧进程回写：提交后再查一次，异常则本次不 ready。
        _check_legacy_mtime(con, allow_late=force_legacy_import)

        version = int(con.execute("PRAGMA user_version").fetchone()[0])
        with _ready_lock:
            _ready.add(str(p.resolve()))
        return {
            "version": version,
            "applied": applied,
            "imported": imported,
            "backup": backup_info,
        }
    except (SchemaVersionError, DatabaseMigrationError):
        raise
    except sqlite3.Error as exc:
        raise DatabaseError(f"状态库初始化失败：{exc}") from exc
    finally:
        con.close()
        harden_db_files()


def verify() -> dict[str, Any]:
    """只读健康检查：版本、WAL、完整性、必需表。

    不隐式建库/迁移（评审 P2-7）；`ok=False` 时调用方必须返回非 0 / 503，
    不能把损坏库当成「验证通过」。
    """
    with read_existing() as con:
        version = int(con.execute("PRAGMA user_version").fetchone()[0])
        mode = str(con.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        integrity = str(con.execute("PRAGMA integrity_check").fetchone()[0])
        tables = [
            str(r[0])
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        counts = {
            t: int(con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]) for t in tables
        }
    missing = sorted(REQUIRED_TABLES - set(tables))
    ok = (
        integrity.lower() == "ok"
        and mode == "wal"
        and version == SCHEMA_VERSION
        and not missing
    )
    return {
        "path": str(db_path().resolve()),
        "ok": ok,
        "version": version,
        "journal_mode": mode,
        "integrity": integrity,
        "missing_tables": missing,
        "tables": tables,
        "counts": counts,
    }
