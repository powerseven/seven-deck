"""lifespan：DB 初始化失败拒绝启动、退出收摊调用 ABS close_client、dl 开关。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import seven_deck.main as main
from seven_deck.config import settings


def test_db_initialize_failure_prevents_start(monkeypatch):
    def boom():
        raise RuntimeError("db init failed")

    monkeypatch.setattr(main.state_db, "initialize", boom)
    app = main.create_app(mcp_token="")
    with pytest.raises(RuntimeError):
        with TestClient(app):
            pass


def test_shutdown_calls_abs_close_client(monkeypatch):
    called: list[bool] = []

    async def fake_close() -> None:
        called.append(True)

    monkeypatch.setattr(main.abs_proxy, "close_client", fake_close)
    with TestClient(main.create_app(mcp_token="")) as client:
        assert client.get("/api/health").status_code == 200
    assert called == [True]


def test_dl_ttl_zero_does_not_start_cleanup_loop(monkeypatch):
    monkeypatch.setattr(settings, "dl_ttl_days", 0)

    async def must_not_run() -> None:
        raise AssertionError("dl cleanup loop should not start")

    monkeypatch.setattr(main, "download_cleanup_loop", must_not_run)
    with TestClient(main.create_app(mcp_token="")) as client:
        assert client.get("/api/health").status_code == 200


def _cancellable(record: list[str], label: str):
    async def loop(*_args, **_kwargs):
        try:
            import asyncio

            await asyncio.Event().wait()
        finally:
            record.append(label)

    return loop


def test_shutdown_cancels_backup_watch_and_download_tasks(monkeypatch):
    record: list[str] = []
    monkeypatch.setattr(main, "daily_backup_loop", _cancellable(record, "backup"))
    monkeypatch.setattr(main, "download_cleanup_loop", _cancellable(record, "download"))
    monkeypatch.setattr(settings, "dl_ttl_days", 7)
    monkeypatch.setattr(main.watcher, "enabled", lambda: True)
    monkeypatch.setattr(main.watcher, "loop", _cancellable(record, "watch"))
    with TestClient(main.create_app(mcp_token="")) as client:
        assert client.get("/api/health").status_code == 200
    assert set(record) == {"backup", "download", "watch"}
