"""旧 JSON 自动迁移（decisions/0084，AC-06、AC-07、AC-09）。"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from seven_deck import annotations, db, legacy_import


def _write(name: str, data, *, text: bool = False) -> Path:
    p = db.data_dir() / name
    p.write_text(data if text else json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return p


@pytest.fixture(autouse=True)
def clear_cache():
    db.reset_cache()
    yield
    db.reset_cache()


@pytest.fixture()
def legacy_fixture():
    users = {
        "users": [
            {
                "id": "u_admin",
                "name": "七七",
                "role": "admin",
                "password_hash": "pbkdf2$1$aa$bb",
                "created": "2026-01-01T00:00:00",
                "bindings": {"emby": "e1"},
                "visibility": {"modules": ["now"], "services": None, "ext": None},
            },
            {
                "id": "u_member",
                "name": "kiwi",
                "role": "member",
                "password_hash": "pbkdf2$1$cc$dd",
                "created": "2026-01-02T00:00:00",
            },
        ]
    }
    _write("users.json", users)
    _write("tokens.json", {"tokens": {"digest-1": {"user": "u_admin", "label": "手机", "created": 1, "last_used": 2}}})
    _write("publish_tokens.json", {"items": {"tid1": {"label": "外部", "hash": "hash-1", "created": 3, "last_used": 0}}})
    _write("vault.json", {"u_admin": {"emby": {"username": "tinyseven", "secret_enc": "gAAAA", "token_user_id": "e1", "server_id": "srv", "updated": "2026-01-03"}}})
    _write(
        "bookmarks.json",
        {
            "u_admin": {
                "bm_1": {"id": "bm_1", "name": "少数派", "url": "https://sspai.com/", "desc": "科技", "created": 10, "updated": 11}
            },
            "u_member": {
                "bm_2": {"id": "bm_2", "name": "知乎", "url": "https://zhihu.com/", "desc": "", "created": 12, "updated": 13}
            },
        },
    )
    _write("favorites.json", {"u_member": [{"ref": "emby:1", "title": "歌", "sub": "", "image": ""}]})
    _write("annotations.json", {"222": [{"id": "a1", "cfi": "epubcfi(/6/2!/4,/1:0,/1:5)", "text": "旧划线", "updated": 20}]})
    _write("reminders.json", {"reminders": [{"id": "r1", "text": "关火", "due": "2026-12-01T08:00:00+08:00", "created": "2026-11-01T08:00:00+08:00", "fired": False, "user": "七七"}]})
    _write("chat.json", {"七七": [{"role": "user", "content": "你好"}, {"role": "assistant", "content": "在"}]})
    _write("summaries.json", {"https://sspai.com": {"summary": "科技媒体", "title": "少数派", "description": "", "source": "llm", "error": "", "fetched_at": 30}})
    _write("notifications.json", {"events": [{"id": "ev1", "ts": "2026-11-01T10:00:00+08:00", "kind": "service_down", "severity": "warn", "title": "Emby 连不上了", "body": ""}]})
    _write("notify_read.json", {"七七": "2026-11-01T09:00:00+08:00"})
    _write("watch_state.json", {"services": {"emby": {"up": True}}})
    _write("resume.json", [{"src": "emby", "ref": "113359", "ep": "", "pos": 30, "dur": 234, "title": "歌", "sub": "", "ts": "2026-11-01 10:00:00", "t": 40}])
    _write("plays.log", '{"ts": "2026-11-01 10:00:00", "t": 41, "src": "emby", "ref": "1", "ep": "", "title": "歌"}\n', text=True)
    _write("writes.log", '{"ts": "2026-11-01T10:00:00+08:00", "tool": "set_emby_progress", "params": {"item_id": "1"}, "result": {}, "user": "七七"}\n', text=True)
    pages = db.data_dir() / "pages" / "weekly"
    pages.mkdir(parents=True)
    (pages / "index.html").write_text("<html>hi</html>", encoding="utf-8")
    (pages / "meta.json").write_text(json.dumps({"title": "周报", "public": True, "created": 50, "bytes": 14}), encoding="utf-8")
    return db.data_dir()


def test_dry_run_writes_nothing(legacy_fixture):
    before = {p.name: p.stat().st_mtime_ns for p in legacy_fixture.iterdir() if p.is_file()}
    report = db.initialize(dry_run=True)
    assert report["dry_run"] is True
    assert not db.db_path().exists()
    assert not (legacy_fixture / "backups").exists()
    after = {p.name: p.stat().st_mtime_ns for p in legacy_fixture.iterdir() if p.is_file()}
    assert after == before
    assert report["expected"]["users"] == 2
    assert report["expected"]["annotations_books"] == 1


def test_import_counts_samples_and_ownership(legacy_fixture):
    report = db.initialize()
    assert report["version"] == db.SCHEMA_VERSION
    counts = report["imported"]["summary"]
    assert counts["users"] == 2
    assert counts["bookmarks"] == 2
    assert counts["annotations_books"] == 1
    assert report["imported"]["annotations_owner"] == "u_admin"
    with db.read_conn() as con:
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2
        assert con.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0] == 2
        assert con.execute("SELECT COUNT(*) FROM tokens").fetchone()[0] == 2
        assert con.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 1
        assert con.execute("SELECT SUM(pos) FROM snapshots").fetchone()[0] == 30
        row = con.execute("SELECT remote_id FROM bindings WHERE user_id='u_admin' AND service='emby'").fetchone()
        assert row[0] == "e1"
        username = con.execute("SELECT username FROM bindings WHERE user_id='u_admin' AND service='emby'").fetchone()
        assert username[0] == "tinyseven"
    # 旧批注归唯一管理员；成员同一本书看不到
    assert [x["text"] for x in annotations.list_for("u_admin", "222")] == ["旧划线"]
    assert annotations.list_for("u_member", "222") == []
    # 含敏感字段的 legacy 文件归档后权限收紧
    mode = os.stat(legacy_fixture / "tokens.json").st_mode & 0o777
    assert mode & 0o077 == 0, oct(mode)
    # 二次 migrate 幂等
    again = db.initialize()
    assert again["imported"] == {}
    with db.read_conn() as con:
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2


def test_pre_migrate_and_json_backups_exist(legacy_fixture):
    db.initialize()
    backups = legacy_fixture / "backups"
    names = [p.name for p in backups.iterdir()]
    assert any(n.startswith(f"pre-migrate-v0-v{db.SCHEMA_VERSION}-") for n in names)
    assert any(n.startswith("json-") for n in names)
    json_dir = next(p for p in backups.iterdir() if p.name.startswith("json-"))
    assert (json_dir / "SHA256SUMS").exists()
    assert (json_dir / "pages" / "weekly" / "meta.json").exists()
    assert not (json_dir / "session.key").exists()
    assert not (json_dir / "vault.key").exists()


def test_bad_json_aborts_without_half_import(legacy_fixture):
    _write("bookmarks.json", [1, 2, 3])
    with pytest.raises(legacy_import.LegacyImportError):
        db.initialize()
    import sqlite3

    con = sqlite3.connect(str(db.db_path()))
    try:
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0] == 0
        assert con.execute("SELECT COUNT(*) FROM meta WHERE key='legacy_json_imported'").fetchone()[0] == 0
    finally:
        con.close()


def test_annotations_owner_required_when_admin_ambiguous(legacy_fixture):
    users = json.loads((legacy_fixture / "users.json").read_text(encoding="utf-8"))
    users["users"][1]["role"] = "admin"
    _write("users.json", users)
    with pytest.raises(legacy_import.LegacyImportError):
        db.initialize()
    report = db.initialize(annotations_owner="u_member")
    assert report["imported"]["annotations_owner"] == "u_member"
    assert [x["text"] for x in annotations.list_for("u_member", "222")] == ["旧划线"]


def test_bad_log_line_aborts_by_default_and_can_skip(legacy_fixture):
    _write("plays.log", '{"t": 1, "src": "emby", "ref": "1"}\n坏行\n', text=True)
    with pytest.raises(legacy_import.LegacyImportError):
        db.initialize()
    os.environ["DECK_MIGRATE_SKIP_BAD_LOG_LINES"] = "1"
    try:
        report = db.initialize()
    finally:
        os.environ.pop("DECK_MIGRATE_SKIP_BAD_LOG_LINES", None)
    assert report["imported"]["bad_lines"]["plays.log"] == 1


def test_legacy_file_written_after_import_refuses_start(legacy_fixture):
    import os
    import time

    db.initialize()
    db.reset_cache()
    p = legacy_fixture / "users.json"
    os.utime(p, (time.time() + 30, time.time() + 30))
    with pytest.raises(db.DatabaseMigrationError):
        db.initialize()


def test_dry_run_accepts_explicit_annotations_owner(legacy_fixture):
    """评审 P0-2：两个管理员时 dry-run 也必须能指定 owner。"""
    users = json.loads((legacy_fixture / "users.json").read_text(encoding="utf-8"))
    users["users"][1]["role"] = "admin"
    _write("users.json", users)
    report = db.initialize(dry_run=True, annotations_owner="u_member")
    assert report["dry_run"] is True
    assert report["expected"]["annotations_owner"] == "u_member"
    assert not db.db_path().exists()


def test_verify_legacy_detects_deleted_tokens_and_bindings(legacy_fixture, capsys):
    """评审 P0-1：tokens/bindings 被删空时 verify --legacy 必须非 0。"""
    from seven_deck import db_cli

    db.initialize()
    with db.write_tx() as con:
        con.execute("DELETE FROM tokens")
        con.execute("DELETE FROM bindings")
    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2
    assert out["legacy"]["ok"] is False
    assert "tokens" in out["legacy"]["diffs"]
    assert "bindings" in out["legacy"]["diffs"]


def test_verify_legacy_multi_user_chat_passes(legacy_fixture, capsys):
    """评审 P0-1：多用户 chat 的 expected 不能按元组长度算。"""
    from seven_deck import db_cli

    _write(
        "chat.json",
        {"七七": [{"role": "user", "content": "你好"}], "kiwi": [{"role": "user", "content": "在"}]},
    )
    db.initialize()
    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out["legacy"]["diffs"]
    assert out["legacy"]["expected"]["chat_messages"] == 2


@pytest.mark.parametrize(
    ("name", "payload", "needle"),
    [
        ("favorites.json", {"u_member": [{"ref": "ok"}, "GARBAGE"]}, "不是对象"),
        ("notifications.json", {"events": [{"id": "e1", "ts": "x", "kind": "k", "title": "t"}, "BAD"]}, "不是对象"),
        ("resume.json", [{"src": "emby", "ref": "1", "t": 1}, "BAD"], "不是对象"),
        ("bookmarks.json", {"u_admin": {"bm_1": {"id": "bm_1", "name": "只有名字", "url": "https://x"}}}, "created"),
    ],
)
def test_structural_bad_entries_abort(legacy_fixture, name, payload, needle):
    """评审 P0-3：非对象/缺必填字段默认中止，不能静默丢。"""
    _write(name, payload)
    with pytest.raises(legacy_import.LegacyImportError, match=needle):
        db.initialize()


def test_chat_over_limit_is_trimmed_and_reported(legacy_fixture):
    """评审 P0-3：chat 超过 40 条要裁剪，但必须在报告里写明 trimmed/retained。"""
    rows = [{"role": "user", "content": str(i)} for i in range(45)]
    _write("chat.json", {"七七": rows})
    report = db.initialize()
    summary = report["imported"]["summary"]
    assert summary["chat_messages"] == 40
    assert summary["trimmed"]["chat"] == 5
    assert summary["retained"]["chat"] == 40
    with db.read_conn() as con:
        assert con.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0] == 40
        last = con.execute(
            "SELECT content FROM chat_messages WHERE user_key='七七' ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        assert last[0] == "44"


def test_favorites_over_500_are_not_silently_dropped(legacy_fixture):
    """评审 P0-3：favorites 超 500 不能再静默只取前 500。"""
    rows = [{"ref": f"emby:{i}", "title": str(i), "sub": "", "image": ""} for i in range(505)]
    _write("favorites.json", {"u_member": rows})
    report = db.initialize()
    assert report["imported"]["summary"]["favorites"] == 505
    with db.read_conn() as con:
        assert con.execute("SELECT COUNT(*) FROM favorites").fetchone()[0] == 505


def test_first_start_without_legacy_then_late_json_refuses_start():
    """评审 P1-4：首次无 legacy 也要留时间戳，晚到 JSON 不能被静默忽略。"""
    import time as _time

    db.initialize()
    with db.read_conn() as con:
        marker = con.execute(
            "SELECT value FROM meta WHERE key='legacy_json_imported'"
        ).fetchone()[0]
    assert marker, "首次无 legacy 也必须写带时间戳的标记"
    path = db.data_dir() / "users.json"
    path.write_text(
        json.dumps({"users": [{"id": "u1", "name": "晚到", "role": "admin",
                               "password_hash": "x", "created": "2026-01-01"}]}),
        encoding="utf-8",
    )
    os.utime(path, (_time.time() + 30, _time.time() + 30))
    db.reset_cache()
    with pytest.raises(db.DatabaseMigrationError):
        db.initialize()


# ── 独立评审返工：校验门 / 抽样 / 晚到 JSON / 空文件 ──────────────────


@pytest.mark.parametrize(
    ("sql", "table"),
    [
        ("UPDATE bookmarks SET name='CORRUPTED'", "bookmarks"),
        ("UPDATE users SET password_hash='CORRUPTED' WHERE id='u_admin'", "users"),
        ("UPDATE tokens SET token_hash='CORRUPTED-HASH' WHERE kind='personal'", "tokens"),
        ("UPDATE annotations SET user_id='u_member'", "annotations"),
    ],
)
def test_verify_legacy_rejects_corrupted_fields_and_wrong_owner(
    legacy_fixture, capsys, sql, table
):
    """评审 P0-1：字段损坏/批注错 owner 必须 exit=2，且 diffs 定位到具体表。"""
    from seven_deck import db_cli

    db.initialize()
    with db.write_tx() as con:
        con.execute(sql)
    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2, out
    assert out["legacy"]["ok"] is False
    assert table in out["legacy"]["diffs"], out["legacy"]["diffs"]


@pytest.mark.parametrize(
    "sqls",
    [
        ("UPDATE annotations SET user_id='u_member'",),
        ("UPDATE meta SET value='u_member' WHERE key='annotations_owner'",),
        (
            "UPDATE annotations SET user_id='u_member'",
            "UPDATE meta SET value='u_member' WHERE key='annotations_owner'",
        ),
    ],
    ids=["row-only", "meta-only", "row-and-meta"],
)
def test_verify_legacy_annotation_owner_truth_is_legacy_source(
    legacy_fixture, capsys, sqls
):
    """评审 P0-1：owner 只能从 users.json 推导，不能拿 DB meta 自证。

    三种对抗场景都必须 exit=2 且 diffs 定位到 annotations：
    - 只改批注行 user_id；
    - 只改 meta.annotations_owner；
    - 批注行与 meta 同时改（旧实现会假通过）。
    """
    from seven_deck import db_cli

    db.initialize()
    with db.write_tx() as con:
        for sql in sqls:
            con.execute(sql)
    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2, out
    assert out["legacy"]["ok"] is False
    # expected 必须仍来自 users.json 的唯一管理员，而不是 DB 的 meta。
    assert out["legacy"]["expected"]["annotations_owner"] == "u_admin"
    assert "annotations" in out["legacy"]["diffs"], out["legacy"]["diffs"]


def test_verify_legacy_passes_after_clean_import(legacy_fixture, capsys):
    """正向用例：正常导入后 verify --legacy 必须通过。"""
    from seven_deck import db_cli

    db.initialize()
    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    assert out["legacy"]["ok"] is True
    assert out["legacy"]["diffs"] == {}
    assert out["legacy"]["expected"]["annotations_owner"] == "u_admin"


def test_verify_legacy_multi_admin_requires_explicit_owner(legacy_fixture, capsys):
    """多管理员时 verify 必须要求显式 owner，不能回退到 DB meta。"""
    from seven_deck import db_cli

    users = json.loads((legacy_fixture / "users.json").read_text(encoding="utf-8"))
    users["users"][1]["role"] = "admin"
    _write("users.json", users)
    db.initialize(annotations_owner="u_member")
    capsys.readouterr()

    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2, out
    assert out["legacy"]["ok"] is False

    rc = db_cli.main(["verify", "--legacy", "--annotations-owner", "u_member"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0, out
    assert out["legacy"]["diffs"] == {}


@pytest.mark.parametrize("column", ["token_user_id", "server_id"])
def test_verify_legacy_rejects_corrupted_binding_identity_fields(
    legacy_fixture, capsys, column
):
    """评审 P2-1：bindings 的 token_user_id / server_id 改错必须 exit=2。"""
    from seven_deck import db_cli

    db.initialize()
    with db.write_tx() as con:
        con.execute(
            f"UPDATE bindings SET {column}='WRONG' "
            "WHERE user_id='u_admin' AND service='emby'"
        )
    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2, out
    assert "bindings" in out["legacy"]["diffs"], out["legacy"]["diffs"]
    assert column in out["legacy"]["diffs"]["bindings"]["samples"]["mismatches"][0]["fields"]


def test_verify_legacy_samples_per_user_and_multiple_chat_users(legacy_fixture, capsys):
    """评审 P1-2：不是只抽第一条；多用户 bookmark/chat 的第二三个也要查。"""
    from seven_deck import db_cli

    _write(
        "bookmarks.json",
        {
            "u_admin": {
                f"a{i}": {"id": f"a{i}", "name": f"A{i}", "url": f"https://a/{i}", "created": i}
                for i in range(3)
            },
            "u_member": {
                f"c{i}": {"id": f"c{i}", "name": f"C{i}", "url": f"https://c/{i}", "created": i}
                for i in range(3)
            },
        },
    )
    _write(
        "chat.json",
        {
            "七七": [{"role": "user", "content": "a0"}, {"role": "assistant", "content": "a1"}],
            "kiwi": [{"role": "user", "content": "b0"}, {"role": "assistant", "content": "b1"}],
            "third": [{"role": "user", "content": "c0"}, {"role": "assistant", "content": "c1"}],
        },
    )
    db.initialize()
    with db.write_tx() as con:
        # 第 3 个用户 / 最后一个用户的书签：旧实现只看第一条会漏
        con.execute("UPDATE bookmarks SET name='CORRUPTED' WHERE id='c2'")
        con.execute("UPDATE chat_messages SET content='CORRUPTED' WHERE user_key='third' AND seq=1")
    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2, out
    assert "bookmarks" in out["legacy"]["diffs"]
    assert "chat_messages" in out["legacy"]["diffs"]


def test_import_report_samples_at_least_three_per_class():
    """评审 P1-2：每类按 min(3,n) 抽样，报告写明 checked 数。"""
    _write(
        "users.json",
        {
            "users": [
                {"id": "u1", "name": "甲", "role": "member", "password_hash": "h", "created": "c"},
                {"id": "u2", "name": "乙", "role": "member", "password_hash": "h", "created": "c"},
                {"id": "u3", "name": "丙", "role": "member", "password_hash": "h", "created": "c"},
            ]
        },
    )
    _write(
        "bookmarks.json",
        {
            "u1": {f"b{i}": {"id": f"b{i}", "name": f"B{i}", "url": "u", "created": i} for i in range(4)},
            "u2": {f"d{i}": {"id": f"d{i}", "name": f"D{i}", "url": "u", "created": i} for i in range(4)},
        },
    )
    _write(
        "favorites.json",
        {
            "u1": [{"ref": f"r{i}", "title": "t"} for i in range(4)],
            "u2": [{"ref": f"s{i}", "title": "t"} for i in range(4)],
        },
    )
    _write("reminders.json", {"reminders": [
        {"id": f"r{i}", "text": "t", "due": "2026-01-01"} for i in range(4)
    ]})
    _write("notifications.json", {"events": [
        {"id": f"e{i}", "ts": "2026-01-01", "kind": "k", "title": "t"} for i in range(4)
    ]})
    _write("notify_read.json", {f"k{i}": "2026-01-01" for i in range(4)})
    _write("summaries.json", {
        f"u{i}": {"summary": "s", "source": "llm", "fetched_at": i} for i in range(4)
    })
    _write("resume.json", [
        {"src": "emby", "ref": f"r{i}", "ep": "", "pos": i, "t": i} for i in range(4)
    ])
    _write("plays.log", "".join(
        json.dumps({"ts": "2026-01-01", "t": i, "src": "emby", "ref": str(i)}) + "\n"
        for i in range(4)
    ), text=True)
    _write("writes.log", "".join(
        json.dumps({"ts": "2026-01-01", "tool": f"tool{i}"}) + "\n" for i in range(4)
    ), text=True)
    _write("chat.json", {
        f"user{k}": [{"role": "user", "content": f"m{i}"} for i in range(4)]
        for k in range(3)
    })
    pages_root = db.data_dir() / "pages"
    for k in range(4):
        d = pages_root / f"p{k}"
        d.mkdir(parents=True)
        (d / "index.html").write_text("<div>x</div>", encoding="utf-8")
        (d / "meta.json").write_text(json.dumps({"title": f"P{k}", "public": k % 2 == 0}), encoding="utf-8")

    report = db.initialize()
    samples = report["imported"]["samples"]
    for name in (
        "users", "bookmarks", "favorites", "reminders", "notifications",
        "notification_reads", "summaries", "snapshots", "plays", "audit",
        "pages", "chat_messages",
    ):
        assert samples[name]["checked"] >= 3, (name, samples[name])
    # 多用户类必须覆盖到两个用户：2 用户 × 4 条 → 6 条抽样
    assert samples["bookmarks"]["checked"] == 6
    assert samples["favorites"]["checked"] == 6
    # chat：3 个 user_key，各 4 条取 3 条
    assert samples["chat_messages"]["checked"] == 9


def test_empty_or_whitespace_legacy_json_treated_as_empty():
    """评审 P2-1：空文件/只有空白按空处理，不能中止迁移。"""
    _write("users.json", "", text=True)
    _write("bookmarks.json", "   \n\t\n", text=True)
    report = db.initialize()
    assert report["imported"]["summary"]["users"] == 0
    assert report["imported"]["summary"]["bookmarks"] == 0


def test_verify_legacy_does_not_create_db_or_migrate(capsys):
    """评审 P2-7：verify 只读检查，不隐式建库/迁移。"""
    from seven_deck import db_cli

    _write("users.json", {"users": []})
    rc = db_cli.main(["verify", "--legacy"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2, out
    assert not db.db_path().exists()
    assert not (db.data_dir() / "backups").exists()
    assert out["db"]["ok"] is False


def test_late_json_within_marker_second_refused_then_force_imports():
    """评审 P1-3：标记写入窗口内晚到的 JSON 不能被静默忽略。"""
    import time as _time

    db.initialize()
    late = db.data_dir() / "users.json"
    late.write_text(
        json.dumps({"users": [{"id": "u_late", "name": "晚到", "role": "admin",
                               "password_hash": "x", "created": "2026-01-01"}]}),
        encoding="utf-8",
    )
    # 落在标记的同一秒（旧实现 +2s 容差会放行）
    now = _time.time()
    os.utime(late, (now, now))
    db.reset_cache()
    with pytest.raises(db.DatabaseMigrationError):
        db.initialize()
    with db.read_existing() as con:
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0

    # 显式导入是唯一放行方式，且仍走条数/字段校验
    report = db.initialize(force_legacy_import=True)
    assert report["imported"]["summary"]["users"] == 1
    with db.read_existing() as con:
        assert con.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
