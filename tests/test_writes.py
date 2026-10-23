from __future__ import annotations

import asyncio
import json

import pytest

from seven_deck import audit, writes
from seven_deck.adapters.base import WriteError
from seven_deck.adapters.qbittorrent import QBittorrentAdapter


def test_pause_endpoint_names_follow_qbittorrent_version():
    """v5 把 pause/resume 改名成 stop/start（实测 v5.1.4）；v4 还是老名字。

    同一意图的两个候选语义必须一致：不能把 resume 混进「暂停」的候选里。
    """
    adapter = QBittorrentAdapter(None)
    assert adapter._pause_names("v5.1.4", paused=True) == ["stop", "pause"]
    assert adapter._pause_names("v5.1.4", paused=False) == ["start", "resume"]
    assert adapter._pause_names("v4.6.0", paused=True) == ["pause", "stop"]
    assert adapter._pause_names("v4.6.0", paused=False) == ["resume", "start"]
    # 版本读不到时两个都试
    assert adapter._pause_names("", paused=True) == ["stop", "pause"]


class _FakeEmby:
    """假的 Emby 适配器：只记住被写过的状态。"""

    def __init__(self, settings=None) -> None:
        self.state = {
            "id": "123",
            "name": "测试剧集",
            "type": "Episode",
            "runtime_sec": 3600.0,
            "position_sec": 600.0,
            "played": False,
            "favorite": False,
        }
        self.calls: list[tuple] = []

    async def get_user_data(self, item_id: str) -> dict:
        return dict(self.state)

    async def set_progress(self, item_id, position_sec, watched=None) -> None:
        self.calls.append(("progress", item_id, position_sec))
        self.state["position_sec"] = float(position_sec)
        if watched is not None:
            self.state["played"] = bool(watched)

    async def set_watched(self, item_id, watched) -> None:
        self.calls.append(("watched", item_id, watched))
        self.state["played"] = bool(watched)

    async def set_favorite(self, item_id, favorite) -> None:
        self.calls.append(("favorite", item_id, favorite))
        self.state["favorite"] = bool(favorite)


class _FakeQB:
    def __init__(self, settings=None) -> None:
        self.state = {"hash": "abc", "name": "种子", "state": "uploading", "progress": 1}
        self.calls: list[tuple] = []

    async def get_torrent(self, torrent_hash: str) -> dict:
        if torrent_hash != "abc":
            raise WriteError(f"找不到这个种子：{torrent_hash}")
        return dict(self.state)

    async def set_paused(self, torrent_hash: str, paused: bool) -> str:
        self.calls.append(("paused", torrent_hash, paused))
        self.state["state"] = "pausedUP" if paused else "uploading"
        return "pause" if paused else "resume"


@pytest.fixture()
def fake_adapters(monkeypatch, tmp_path):
    """把真实适配器换成假的，并让审计日志写到临时目录。"""
    emby = _FakeEmby()
    qb = _FakeQB()
    monkeypatch.setattr(writes, "EmbyAdapter", lambda st, overrides=None: emby)
    monkeypatch.setattr(writes, "QBittorrentAdapter", lambda st: qb)
    monkeypatch.setenv("DECK_DATA_DIR", str(tmp_path))
    return emby, qb


def test_preview_does_not_write(fake_adapters):
    emby, _ = fake_adapters
    result = asyncio.run(writes.set_emby_progress("123", 1200.0))

    assert result["ok"] is True
    assert result["applied"] is False
    assert result["before"]["position_sec"] == 600.0
    assert result["after"]["position_sec"] == 1200.0
    assert emby.calls == [], "预览不能真的写"


def test_apply_writes_and_audits(fake_adapters):
    emby, _ = fake_adapters
    result = asyncio.run(writes.set_emby_progress("123", 1200.0, apply=True))

    assert result["applied"] is True
    assert emby.calls == [("progress", "123", 1200.0)]
    assert emby.state["position_sec"] == 1200.0

    log = (audit.data_dir() / "writes.log").read_text(encoding="utf-8").strip().splitlines()
    assert len(log) == 1
    row = json.loads(log[0])
    assert row["tool"] == "set_emby_progress"
    assert row["params"]["item_id"] == "123"
    assert row["result"]["position_sec"] == 1200.0
    assert row["ts"]


def test_watched_and_favorite_are_idempotent(fake_adapters):
    emby, _ = fake_adapters
    asyncio.run(writes.mark_emby_watched("123", True, apply=True))
    asyncio.run(writes.mark_emby_watched("123", True, apply=True))
    assert emby.state["played"] is True

    asyncio.run(writes.mark_emby_favorite("123", True, apply=True))
    asyncio.run(writes.mark_emby_favorite("123", True, apply=True))
    assert emby.state["favorite"] is True

    rows = audit.tail()
    assert len(rows) == 4
    assert {r["tool"] for r in rows} == {"mark_emby_watched", "mark_emby_favorite"}


def test_position_beyond_duration_is_refused(fake_adapters):
    emby, _ = fake_adapters
    with pytest.raises(WriteError):
        asyncio.run(writes.set_emby_progress("123", 99999.0, apply=True))
    assert emby.calls == []


def test_negative_position_is_refused(fake_adapters):
    emby, _ = fake_adapters
    with pytest.raises(WriteError):
        asyncio.run(writes.set_emby_progress("123", -1.0, apply=True))
    assert emby.calls == []


def test_torrent_pause_preview_and_apply(fake_adapters):
    _, qb = fake_adapters
    preview = asyncio.run(writes.set_torrent_paused("abc", True))
    assert preview["applied"] is False
    assert preview["before"]["state"] == "uploading"
    assert qb.calls == []

    applied = asyncio.run(writes.set_torrent_paused("abc", True, apply=True))
    assert applied["applied"] is True
    assert applied["after"]["state"] == "pausedUP"
    assert qb.state["state"] == "pausedUP"


def test_unknown_torrent_fails_loudly(fake_adapters):
    with pytest.raises(WriteError):
        asyncio.run(writes.set_torrent_paused("nope", True, apply=True))


def test_audit_tail_ignores_broken_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("DECK_DATA_DIR", str(tmp_path))
    path = audit.data_dir() / "writes.log"
    path.write_text('{"tool": "a"}\n坏行\n', encoding="utf-8")
    rows = audit.tail()
    assert len(rows) == 1
    assert rows[0]["tool"] == "a"


def test_missing_user_data_is_not_treated_as_zero(monkeypatch):
    """服务端没返回 UserData 时要报错，不能当成「进度 0 秒」——那是把未知当 0。"""
    from seven_deck.adapters import emby as emby_mod

    class _Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"Name": "没有 UserData 的条目", "RunTimeTicks": 36000000000}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(emby_mod, "make_client", lambda st, **k: _Client())

    class _St:
        emby_url = "http://emby.invalid"
        emby_key = "k"
        emby_user = "u"
        emby_public = "http://emby.invalid"

    with pytest.raises(WriteError):
        asyncio.run(emby_mod.EmbyAdapter(_St()).get_user_data("123"))


def test_chain_fields_in_writes_log(tmp_path, monkeypatch):
    """任务链的每一步在 writes.log 里共享 chain、区分 step（decisions/0027）。"""
    import json

    from seven_deck import audit

    monkeypatch.setenv("DECK_DATA_DIR", str(tmp_path))
    audit.record("mark_emby_watched", {"item_id": "e1"}, {"played": True}, user="七七", chain="abc123", step=1)
    audit.record("set_torrent_paused", {"hash": "h1"}, {"state": "stopped"}, user="七七", chain="abc123", step=2)

    lines = [json.loads(x) for x in (tmp_path / "writes.log").read_text(encoding="utf-8").splitlines()]
    assert [ln["chain"] for ln in lines] == ["abc123", "abc123"]
    assert [ln["step"] for ln in lines] == [1, 2]
    assert lines[0]["user"] == "七七"

    # 普通单次写入不写 chain 字段，日志形状保持兼容
    audit.record("mark_emby_favorite", {"item_id": "e1"}, {"favorite": True}, user="七七")
    last = json.loads((tmp_path / "writes.log").read_text(encoding="utf-8").splitlines()[-1])
    assert "chain" not in last
