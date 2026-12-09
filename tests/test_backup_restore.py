"""备份、保留策略与恢复（decisions/0084，AC-07、AC-14）。"""

from __future__ import annotations

import os

import pytest

from seven_deck import backup, bookmarks, db, users


@pytest.fixture(autouse=True)
def clear_cache():
    db.reset_cache()
    yield
    db.reset_cache()


def test_pre_migrate_baseline_and_daily_idempotent():
    db.initialize()
    backups = backup.backups_dir()
    assert any(p.name.startswith(f"pre-migrate-v0-v{db.SCHEMA_VERSION}-") for p in backups.iterdir())
    first = backup.daily_backup()
    assert first["created"] is True
    second = backup.daily_backup()
    assert second["created"] is False
    assert first["path"] == second["path"]
    mode = os.stat(first["path"]).st_mode & 0o777
    assert mode & 0o077 == 0, oct(mode)


def test_prune_keeps_latest_14_only():
    db.initialize()
    daily = backup.daily_dir()
    for i in range(1, 17):
        (daily / f"deck-202601{i:02d}.db").write_bytes(b"")
    removed = backup.prune_daily(keep=14)
    assert len(removed) == 2
    kept = sorted(p.name for p in daily.glob("deck-*.db"))
    assert len(kept) == 14
    assert kept[0] == "deck-20260103.db"
    assert kept[-1] == "deck-20260116.db"


def test_backup_and_restore_roundtrip():
    db.initialize()
    uid = users.add_user("kiwi", "pass123456")["id"]
    bookmarks.add(uid, "一", "https://a.example/")
    snapshot = backup.backups_dir() / "manual.db"
    backup.backup_database(snapshot)
    bookmarks.add(uid, "二", "https://b.example/")
    assert len(bookmarks.mine(uid)) == 2

    report = backup.restore(snapshot, yes=True)
    assert report["safety_backup"]
    assert len(bookmarks.mine(uid)) == 1
    assert db.verify()["integrity"] == "ok"


def test_restore_requires_yes_and_rejects_broken_file():
    db.initialize()
    snapshot = backup.backups_dir() / "manual.db"
    backup.backup_database(snapshot)
    with pytest.raises(db.DatabaseError):
        backup.restore(snapshot, yes=False)
    bad = backup.backups_dir() / "bad.db"
    bad.write_bytes(b"not a sqlite database")
    with pytest.raises(db.DatabaseError):
        backup.restore(bad, yes=True)


def test_restore_pre_migrate_v0_then_reimport_legacy():
    """AC-07：迁到 v1 后用 pre-migrate v0 基线恢复，再重新导入旧 JSON。"""
    import json

    root = db.data_dir()
    (root / "users.json").write_text(
        json.dumps({"users": [{
            "id": "u1", "name": "七七", "role": "admin",
            "password_hash": "h", "created": "2026-01-01",
        }]}),
        encoding="utf-8",
    )
    (root / "bookmarks.json").write_text(
        json.dumps({"u1": {"b1": {"id": "b1", "name": "少数派", "url": "https://sspai.com/", "created": 1}}}),
        encoding="utf-8",
    )
    (root / "annotations.json").write_text(
        json.dumps({"222": [{"id": "a1", "cfi": "cfi", "text": "划线", "updated": 2}]}),
        encoding="utf-8",
    )
    first = db.initialize()
    assert first["imported"]["summary"]["bookmarks"] == 1
    baseline = next(
        p for p in backup.backups_dir().iterdir()
        if p.name.startswith(f"pre-migrate-v0-v{db.SCHEMA_VERSION}-")
    )

    # 迁移后新增数据；恢复 v0 基线会丢掉它，这正是回滚点语义
    uid = "u1"
    bookmarks.add(uid, "新书签", "https://new.example/")
    report = backup.restore(baseline, yes=True)
    assert report["migrated"]["version"] == db.SCHEMA_VERSION

    db.reset_cache()
    info = db.verify()
    assert info["integrity"] == "ok"
    assert info["counts"]["users"] == 1
    assert info["counts"]["bookmarks"] == 1
    assert info["counts"]["annotations"] == 1
    # 旧 JSON 仍是 0400 只读，内容没被回滚破坏
    assert os.stat(root / "users.json").st_mode & 0o077 == 0
