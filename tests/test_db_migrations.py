"""状态库 schema / 迁移 / 权限（decisions/0084，AC-01~AC-04、AC-09）。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from seven_deck import db


@pytest.fixture(autouse=True)
def clean_cache():
    db.reset_cache()
    yield
    db.reset_cache()


def _tables() -> set[str]:
    import sqlite3

    con = sqlite3.connect(str(db.db_path()))
    try:
        return {
            str(r[0])
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
    finally:
        con.close()


def test_fresh_db_has_schema_wal_and_tables():
    report = db.initialize()
    assert report["version"] == db.SCHEMA_VERSION
    assert report["applied"] == [1, 2, 3, 4]
    info = db.verify()
    assert info["journal_mode"] == "wal"
    assert info["integrity"] == "ok"
    assert info["version"] == 4
    expected = {
        "users", "bindings", "tokens", "bookmarks", "favorites", "annotations",
        "reminders", "pages", "notifications", "notification_reads", "plays",
        "audit", "jobs", "snapshots", "pending_confirms", "handoff_jti",
        "chat_messages", "summaries", "runtime_state", "probe_cache", "meta",
        "catalog_items", "catalog_contributors", "catalog_tags", "catalog_aliases",
        "catalog_fts", "catalog_sync_state", "catalog_user_shelf",
        "catalog_user_notes", "family_mcp_tokens",
        "schema_migrations",
    }
    assert expected <= _tables()


def test_schema_version_matches_migration_files():
    """SCHEMA_VERSION 不能和 migrations/ 目录双源漂移（评审 P3-2）。"""
    migrations = db._scan_migrations()  # noqa: SLF001 - 校验内部一致性
    assert db.SCHEMA_VERSION == len(migrations)
    assert [m.version for m in migrations] == list(range(1, db.SCHEMA_VERSION + 1))


def test_initialize_is_idempotent():
    db.initialize()
    before = db.verify()["counts"]
    again = db.initialize()
    assert again["applied"] == []
    assert again["imported"] == {}
    assert db.verify()["counts"] == before


def test_migration_failure_rolls_back(monkeypatch, tmp_path):
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    src_dir = Path(db.MIGRATIONS_DIR)
    for name in ("0001_init.sql", "0002_binding_verification.sql"):
        shutil.copyfile(src_dir / name, mig_dir / name)
    (mig_dir / "0003_bad.sql").write_text(
        "CREATE TABLE should_not_exist (id INTEGER);\n"
        "INSERT INTO no_such_table VALUES (1);\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(db, "MIGRATIONS_DIR", mig_dir)
    with pytest.raises(db.DatabaseError):
        db.initialize()
    import sqlite3

    con = sqlite3.connect(str(db.db_path()))
    try:
        assert con.execute("PRAGMA user_version").fetchone()[0] == 2
        names = {
            str(r[0])
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert "should_not_exist" not in names
    finally:
        con.close()


def test_checksum_mismatch_refuses_start(monkeypatch, tmp_path):
    db.initialize()
    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    copy = mig_dir / "0001_init.sql"
    shutil.copyfile(Path(db.MIGRATIONS_DIR) / "0001_init.sql", copy)
    text = copy.read_text(encoding="utf-8")
    copy.write_text(text + "\n-- tampered\n", encoding="utf-8")
    monkeypatch.setattr(db, "MIGRATIONS_DIR", mig_dir)
    with pytest.raises(db.SchemaVersionError):
        db.initialize()


def test_newer_db_than_code_refuses_start():
    db.initialize()
    import sqlite3

    con = sqlite3.connect(str(db.db_path()))
    try:
        con.execute("PRAGMA user_version=99")
        con.commit()
    finally:
        con.close()
    db.reset_cache()
    with pytest.raises(db.SchemaVersionError):
        db.initialize()


def test_db_and_wal_are_private():
    from seven_deck import users

    db.initialize()
    users.add_user("kiwi", "pass123456")
    db.harden_db_files()
    for name in ("deck.db",):
        mode = os.stat(db.data_dir() / name).st_mode & 0o777
        assert mode & 0o077 == 0, oct(mode)
    for suffix in ("-wal", "-shm"):
        p = Path(str(db.db_path()) + suffix)
        if p.exists():
            assert os.stat(p).st_mode & 0o077 == 0


def test_two_processes_initialize_once():
    env = dict(os.environ)
    code = "from seven_deck import db; print(db.initialize()['version'])"
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", code],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outs = [p.communicate(timeout=60) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outs
    assert db.verify()["version"] == 4
    assert db.verify()["integrity"] == "ok"


def test_commit_busy_maps_to_storage_busy(monkeypatch):
    """评审 P1-1：COMMIT 阶段 busy 必须抛 StorageBusy（接口 503），不能裸 500。"""
    import sqlite3

    class _FakeConnection:
        def execute(self, sql, *args):
            if sql == "COMMIT":
                raise sqlite3.OperationalError("database is locked")
            return None

        def close(self):
            return None

    monkeypatch.setattr(db, "_ensure_ready", lambda **_k: None)
    monkeypatch.setattr(db, "_connect_raw", lambda *_a, **_k: _FakeConnection())
    monkeypatch.setattr(db, "harden_db_files", lambda: None)
    with pytest.raises(db.StorageBusy):
        with db.write_tx():
            pass


def test_relative_data_dir_is_resolved_for_verify(monkeypatch, tmp_path):
    """评审 P2-2：相对 DECK_DATA_DIR 不能让 verify 抛 ValueError / 误报 503。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DECK_DATA_DIR", ".data")
    monkeypatch.delenv("DECK_DB_PATH", raising=False)
    db.reset_cache()
    try:
        db.initialize()
        assert db.data_dir().is_absolute()
        assert db.db_path().is_absolute()
        info = db.verify()
        assert info["ok"] is True, info
        assert info["journal_mode"] == "wal"
        assert info["integrity"] == "ok"
    finally:
        db.reset_cache()


def test_conftest_isolates_inherited_deck_db_path(tmp_path):
    """评审 P1-1：外部 DECK_DB_PATH 指向 tmp 外时，测试也不得写那个路径。

    子进程里跑一条代表性用例；tests/conftest.py 的 autouse fixture 必须把
    `DECK_DB_PATH` 覆盖到该用例自己的 tmp_path，而不是继承外部值。
    """
    # 当前用例自己拿到的路径必须就在 tmp_path 下。
    assert db.db_path().parent == tmp_path.resolve()
    assert db.data_dir() == tmp_path.resolve()
    outside = tmp_path / "outside"
    outside.mkdir()
    outside_db = outside / "real.db"
    outside_data = outside / "real-data"
    repo = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["DECK_DB_PATH"] = str(outside_db)
    env["DECK_DATA_DIR"] = str(outside_data)
    env["PYTHONPATH"] = str(repo / "src") + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_db_migrations.py::test_fresh_db_has_schema_wal_and_tables",
        ],
        cwd=repo,
        env=env,
        text=True,
        capture_output=True,
        timeout=120,
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert not outside_db.exists(), f"测试写了外部 DECK_DB_PATH: {outside_db}"
    assert not outside_data.exists(), f"测试写了外部 DECK_DATA_DIR: {outside_data}"
    # 子进程自己确实建了隔离的库（不是把用例跳过）。
    assert "1 passed" in proc.stdout


def test_existing_v2_db_upgrades_to_v3_and_keeps_rows(monkeypatch, tmp_path):
    """真实老库升级：v2 已有数据 → 加 0003 新表，旧行不动（评审 P3-11）。"""
    from seven_deck import users

    real_dir = db.MIGRATIONS_DIR
    v2_dir = tmp_path / "migrations-v2"
    v2_dir.mkdir()
    for name in ("0001_init.sql", "0002_binding_verification.sql"):
        shutil.copyfile(Path(real_dir) / name, v2_dir / name)
    monkeypatch.setattr(db, "MIGRATIONS_DIR", v2_dir)
    db.reset_cache()
    first = db.initialize()
    assert first["version"] == 2
    user = users.add_user("legacy", "1234567890")
    assert user["name"] == "legacy"

    monkeypatch.setattr(db, "MIGRATIONS_DIR", Path(real_dir))
    db.reset_cache()
    report = db.initialize()
    assert report["version"] == 4
    assert 3 in report["applied"] and 4 in report["applied"]
    info = db.verify()
    assert info["version"] == 4 and info["integrity"] == "ok"
    import sqlite3

    con = sqlite3.connect(str(db.db_path()))
    try:
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
        names = {
            str(r[0])
            for r in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
    finally:
        con.close()
    assert {
        "catalog_items", "catalog_user_shelf", "catalog_user_notes", "family_mcp_tokens",
    } <= names


def test_v3_shelf_rows_backfill_reading_fields(monkeypatch, tmp_path):
    """v3 旧书架行升级到 v4：加列、回填时间、合并 legacy note，不丢数据。"""
    from seven_deck import users
    from seven_deck.models import CatalogRecord
    from seven_deck.repository import media_catalog as repo

    real_dir = db.MIGRATIONS_DIR
    v3_dir = tmp_path / "migrations-v3"
    v3_dir.mkdir()
    for name in (
        "0001_init.sql",
        "0002_binding_verification.sql",
        "0003_media_catalog.sql",
    ):
        shutil.copyfile(Path(real_dir) / name, v3_dir / name)
    monkeypatch.setattr(db, "MIGRATIONS_DIR", v3_dir)
    db.reset_cache()
    assert db.initialize()["version"] == 3
    user = users.add_user("shelf-v3", "1234567890")
    with db.write_tx() as con:
        repo.upsert_record(
            con,
            CatalogRecord(
                source="calibre", source_item_id="77", kind="book", title="旧书",
            ),
            "2026-12-08T10:00:00+08:00",
        )
        con.execute(
            "INSERT INTO catalog_user_shelf(user_id, catalog_id, status, note, updated_at) "
            "VALUES(?,?,?,?,?)",
            (user["id"], "calibre:book:77", "in_progress", "", "2026-12-08T10:00:00+08:00"),
        )
        con.execute(
            "INSERT INTO catalog_user_notes(user_id, catalog_id, note, updated_at) "
            "VALUES(?,?,?,?)",
            (user["id"], "calibre:book:77", "旧 MCP 备注", "2026-12-08T10:00:00+08:00"),
        )

    monkeypatch.setattr(db, "MIGRATIONS_DIR", Path(real_dir))
    db.reset_cache()
    report = db.initialize()
    assert report["version"] == 4 and 4 in report["applied"]
    with db.read_conn() as con:
        row = con.execute(
            "SELECT added_at, last_read_at, note, progress_percent, progress_text "
            "FROM catalog_user_shelf WHERE user_id=? AND catalog_id=?",
            (user["id"], "calibre:book:77"),
        ).fetchone()
    assert row["added_at"] == "2026-12-08T10:00:00+08:00"
    assert row["last_read_at"] == "2026-12-08T10:00:00+08:00"
    assert row["note"] == "旧 MCP 备注"
    assert row["progress_percent"] is None
    assert row["progress_text"] == ""
