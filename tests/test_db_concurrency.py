"""并发写不丢（decisions/0084，AC-05、AC-13）。"""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from seven_deck import audit, bookmarks, db, users

CHILD = """
from seven_deck import bookmarks, users
uid = users.find_user("kiwi")["id"]
for i in range(100):
    bookmarks.add(uid, f"书签{i}", f"https://example.com/{i}")
"""


def test_two_processes_write_100_bookmarks_each():
    uid = users.add_user("kiwi", "pass123456")["id"]
    env = dict(os.environ)
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", CHILD],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outs = [p.communicate(timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outs
    rows = bookmarks.mine(uid)
    assert len(rows) == 200
    assert len({r["id"] for r in rows}) == 200
    # 不留临时文件
    leftovers = [p.name for p in db.data_dir().iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_concurrent_audit_records():
    def one(i: int) -> None:
        audit.record("tool", {"i": i}, {"ok": True}, user="kiwi")

    with ThreadPoolExecutor(max_workers=16) as pool:
        list(pool.map(one, range(100)))
    with db.read_conn() as con:
        assert con.execute("SELECT COUNT(*) FROM audit").fetchone()[0] == 100
        assert con.execute("SELECT COUNT(DISTINCT id) FROM audit").fetchone()[0] == 100
    # 分页无重复无遗漏
    seen: list[int] = []
    before = None
    while True:
        rows = audit.page(17, before)
        if not rows:
            break
        seen.extend(int(r["id"]) for r in rows)
        before = int(rows[-1]["id"])
    assert len(seen) == len(set(seen)) == 100


LEGACY_CHILD = """
import os, time
from pathlib import Path
root = Path(os.environ["DECK_DATA_DIR"])
deadline = time.time() + 60
while not (root / "go").exists():
    if time.time() > deadline:
        raise SystemExit("barrier timeout")
    time.sleep(0.005)
from seven_deck import db
r = db.initialize()
print(r["version"], r.get("imported", {}).get("skipped", "imported"))
"""


def test_two_processes_with_legacy_import_once():
    """评审 P1-1：两进程首次启动且磁盘有 legacy JSON，都必须 exit=0 且不重复导入。"""
    import json

    users = {
        "users": [
            {
                "id": f"u{i}",
                "name": f"user{i}",
                "role": "admin" if i == 0 else "member",
                "password_hash": "h",
                "created": "2026-01-01",
            }
            for i in range(200)
        ]
    }
    bookmarks = {
        f"u{i}": {
            f"b{j}": {"id": f"b{j}", "name": f"n{j}", "url": "https://example.com", "created": j}
            for j in range(50)
        }
        for i in range(100)
    }
    root = db.data_dir()
    (root / "users.json").write_text(json.dumps(users), encoding="utf-8")
    (root / "bookmarks.json").write_text(json.dumps(bookmarks), encoding="utf-8")

    env = dict(os.environ)
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", LEGACY_CHILD],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    import time

    time.sleep(0.5)  # 让两个子进程都到达 barrier
    (root / "go").write_text("go", encoding="utf-8")
    outs = [p.communicate(timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outs
    db.reset_cache()
    info = db.verify()
    assert info["counts"]["users"] == 200
    assert info["counts"]["bookmarks"] == 5000
    with db.read_conn() as con:
        marker = con.execute(
            "SELECT value FROM meta WHERE key='legacy_json_imported'"
        ).fetchone()
        assert marker and marker[0]
