# -*- coding: utf-8 -*-
"""ready 检查（decisions/0085）：每个检查独立降级，ready 永远 200。"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from seven_deck import health, probe, snapshot, vault
from seven_deck.config import settings
from seven_deck.main import create_app


@pytest.fixture(autouse=True)
def clean_probe():
    probe.reset_state()
    health.reset_readiness_cache()
    yield
    probe.reset_state()
    health.reset_readiness_cache()


def test_db_probe_ok_and_degraded(tmp_path):
    assert health.check_db(tmp_path)["status"] == "ok"
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    result = health.check_db(blocker)
    assert result["status"] == "degraded"
    assert result["kind"] == "json_store"


def test_data_dir_probe_ok_and_degraded(tmp_path):
    assert health.check_data_dir(tmp_path)["status"] == "ok"
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    assert health.check_data_dir(blocker)["status"] == "degraded"


def test_vault_key_missing_unknown_then_valid(monkeypatch, tmp_path):
    key_file = tmp_path / "vault.key"
    vault_file = tmp_path / "vault.json"
    monkeypatch.setattr(vault, "_KEY_FILE", key_file)
    monkeypatch.setattr(vault, "_VAULT_FILE", vault_file)

    missing = health.check_vault_key()
    assert missing["status"] == "unknown"

    key = Fernet.generate_key()
    key_file.write_bytes(key)
    ok = health.check_vault_key()
    assert ok["status"] == "ok"
    assert ok["detail"] == "roundtrip"

    key_file.write_text("not-a-key", encoding="utf-8")
    assert health.check_vault_key()["status"] == "degraded"


def test_vault_key_with_ciphertext(monkeypatch, tmp_path):
    key_file = tmp_path / "vault.key"
    vault_file = tmp_path / "vault.json"
    monkeypatch.setattr(vault, "_KEY_FILE", key_file)
    monkeypatch.setattr(vault, "_VAULT_FILE", vault_file)
    key = Fernet.generate_key()
    key_file.write_bytes(key)
    cipher = Fernet(key).encrypt(json.dumps({"password": "p"}).encode()).decode()
    vault_file.write_text(
        json.dumps({"u1": {"abs": {"secret_enc": cipher}}}), encoding="utf-8"
    )
    result = health.check_vault_key()
    assert result["status"] == "ok"
    assert result["detail"] == "decrypt_ok"

    # key 不在但有密文：degraded，且不自动生成 key。
    key_file.unlink()
    missing = health.check_vault_key()
    assert missing["status"] == "degraded"
    assert not key_file.exists()


def test_disk_threshold_boundary(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "disk_path", str(tmp_path))
    monkeypatch.setattr(settings, "disk_free_percent", 10)

    monkeypatch.setattr(
        health.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=1000, free=100, used=900),
    )
    assert health.check_disk(settings)["status"] == "ok"  # 10.0% 不降级

    monkeypatch.setattr(
        health.shutil,
        "disk_usage",
        lambda _p: SimpleNamespace(total=1000, free=99, used=901),
    )
    assert health.check_disk(settings)["status"] == "degraded"  # 9.9% 降级


def test_snapshot_age_branches(monkeypatch):
    monkeypatch.setattr(settings, "snapshot_max_age_seconds", 100)
    monkeypatch.setattr(snapshot, "last_success_at", lambda: None)
    assert health.check_snapshot(settings)["status"] == "unknown"

    monkeypatch.setattr(snapshot, "last_success_at", lambda: time.time() - 50)
    assert health.check_snapshot(settings)["status"] == "ok"

    monkeypatch.setattr(snapshot, "last_success_at", lambda: time.time() - 200)
    assert health.check_snapshot(settings)["status"] == "degraded"


def _write_backup(status: dict) -> None:
    from seven_deck.audit import data_dir

    (data_dir() / "backup_status.json").write_text(
        json.dumps(status, ensure_ascii=False), encoding="utf-8"
    )


def test_backup_status_contract(monkeypatch):
    monkeypatch.setattr(settings, "backup_status_file", "")
    monkeypatch.setattr(settings, "backup_max_age_hours", 36)

    assert health.read_backup_status(settings)["status"] == "unknown"

    now = datetime.now().astimezone()
    _write_backup(
        {
            "last_run_at": now.isoformat(timespec="seconds"),
            "ok": True,
            "error": None,
        }
    )
    ok = health.read_backup_status(settings)
    assert ok["status"] == "ok"
    assert ok["last_run_at"] is not None

    _write_backup(
        {
            "last_run_at": now.isoformat(timespec="seconds"),
            "ok": False,
            "error": "rsync exit 23 token=CANARY_BACKUP_TOKEN",
        }
    )
    failed = health.read_backup_status(settings)
    assert failed["status"] == "degraded"
    assert failed["detail"] == "backup_failed"
    assert "CANARY_BACKUP_TOKEN" not in (failed["error"] or "")

    stale_at = now - timedelta(hours=48)
    _write_backup(
        {
            "last_run_at": stale_at.isoformat(timespec="seconds"),
            "ok": True,
            "error": None,
        }
    )
    stale = health.read_backup_status(settings)
    assert stale["status"] == "degraded"
    assert stale["detail"] == "backup_stale"

    (health.backup_status_path(settings)).write_text("{not json", encoding="utf-8")
    broken = health.read_backup_status(settings)
    assert broken["status"] == "degraded"
    assert broken["detail"] == "invalid_status_file"


def _ready_with_abs_down(monkeypatch):
    async def fake_now(_st, targets):
        return {sid: False for sid in targets}

    monkeypatch.setattr(probe, "probe_health_now", fake_now)
    monkeypatch.setattr(
        probe,
        "cached_details",
        lambda: {
            "abs": {
                "last_success_at": "2026-12-05T07:00:00+00:00",
                "last_error_code": "connect_timeout",
                "last_error": "connect timeout http://192.168.31.231:13378",
                "latency_ms": 2001,
                "target": "http://192.168.31.231:13378",
            }
        },
    )
    monkeypatch.setattr(settings, "ready_upstreams", ["abs"])
    monkeypatch.setattr(snapshot, "last_success_at", lambda: None)


def test_readiness_degrades_on_abs_and_unknown_is_not_degraded(monkeypatch):
    _ready_with_abs_down(monkeypatch)
    data = asyncio.run(health.readiness(settings))
    assert data["status"] == "degraded"
    assert "abs" in data["degraded"]
    assert data["checks"]["upstreams"]["abs"]["last_error"] == "connect_timeout"
    assert data["checks"]["snapshot"]["status"] == "unknown"
    assert "snapshot" not in data["degraded"]
    assert data["checks"]["backup"]["status"] in {"unknown", "ok", "degraded"}


def test_ready_api_always_200_and_public_shape(monkeypatch):
    _ready_with_abs_down(monkeypatch)
    client = TestClient(create_app())
    ready = client.get("/api/health/ready")
    assert ready.status_code == 200
    assert ready.headers["x-content-type-options"] == "nosniff"
    assert "default-src 'self'" in ready.headers["content-security-policy"]
    body = ready.json()
    assert body["status"] == "degraded"
    assert "abs" in body["degraded"]
    text = json.dumps(body, ensure_ascii=False)
    assert "http://" not in text
    assert "target" not in text
    assert "192.168" not in text

    # liveness 不受 ready 降级影响。
    live = client.get("/api/health")
    assert live.status_code == 200
    assert live.json() == {"ok": True}
    assert live.headers["cache-control"] == "no-store"


def test_ready_route_never_500_even_if_readiness_raises(monkeypatch):
    import seven_deck.main as main

    async def boom(_st):
        raise RuntimeError("ready crashed")

    monkeypatch.setattr(main.health_mod, "readiness", boom)
    client = TestClient(main.create_app())
    resp = client.get("/api/health/ready")
    assert resp.status_code == 200
    assert resp.json()["status"] == "degraded"
    assert resp.headers["cache-control"] == "no-store"


def test_local_checks_run_in_thread_pool(monkeypatch):
    main_thread = threading.get_ident()
    seen: list[int] = []

    def fake_db() -> dict:
        seen.append(threading.get_ident())
        return {"status": "ok", "kind": "json_store"}

    async def fake_upstreams(_st):
        return {}

    monkeypatch.setattr(health, "check_db", fake_db)
    monkeypatch.setattr(health, "_check_upstreams", fake_upstreams)
    monkeypatch.setattr(settings, "ready_cache_seconds", 0)

    data = asyncio.run(health.readiness(settings))
    assert data["checks"]["db"]["status"] == "ok"
    assert seen and seen[0] != main_thread


def test_readiness_cache_is_single_flight(monkeypatch):
    calls: list[int] = []

    async def fake_run(_st):
        calls.append(1)
        await asyncio.sleep(0.05)
        return {
            "status": "ok",
            "checked_at": health.now_iso(),
            "degraded": [],
            "checks": {},
        }

    monkeypatch.setattr(health, "_run_readiness", fake_run)
    monkeypatch.setattr(settings, "ready_cache_seconds", 3)

    async def burst():
        return await asyncio.gather(*(health.readiness(settings) for _ in range(5)))

    results = asyncio.run(burst())
    assert len(calls) == 1
    assert all(item == results[0] for item in results)

    # 缓存命中：不在 single-flight 之外重复执行。
    asyncio.run(health.readiness(settings))
    assert len(calls) == 1


def test_readiness_refresh_bypasses_cache(monkeypatch):
    calls: list[int] = []

    async def fake_run(_st):
        calls.append(1)
        return {
            "status": "ok",
            "checked_at": health.now_iso(),
            "degraded": [],
            "checks": {},
        }

    monkeypatch.setattr(health, "_run_readiness", fake_run)
    monkeypatch.setattr(settings, "ready_cache_seconds", 30)

    asyncio.run(health.readiness(settings))
    asyncio.run(health.readiness(settings))
    assert len(calls) == 1
    asyncio.run(health.readiness(settings, refresh=True))
    assert len(calls) == 2


def test_local_check_timeout_degrades_only_that_check(monkeypatch):
    def slow_db() -> dict:
        time.sleep(1.5)
        return {"status": "ok"}

    monkeypatch.setattr(health, "check_db", slow_db)
    monkeypatch.setattr(health, "check_data_dir", lambda: {"status": "ok"})
    monkeypatch.setattr(health, "check_vault_key", lambda: {"status": "ok"})
    monkeypatch.setattr(health, "check_disk", lambda _st: {"status": "ok"})
    monkeypatch.setattr(health, "check_snapshot", lambda _st: {"status": "ok"})
    monkeypatch.setattr(health, "check_backup", lambda _st: {"status": "ok"})

    async def fast_upstreams(_st):
        return {}

    monkeypatch.setattr(health, "_check_upstreams", fast_upstreams)
    monkeypatch.setattr(settings, "ready_cache_seconds", 0)
    monkeypatch.setattr(settings, "ready_check_timeout_seconds", 1)

    started = time.monotonic()
    data = asyncio.run(health.readiness(settings))
    elapsed = time.monotonic() - started

    assert data["checks"]["db"] == {"status": "degraded", "detail": "timeout"}
    assert data["checks"]["data_dir"]["status"] == "ok"
    assert data["status"] == "degraded"
    assert "db" in data["degraded"]
    assert elapsed < 2.5


def test_ready_probe_does_not_poison_services_probe_cache(monkeypatch):
    calls: list[tuple[str, ...]] = []

    async def fake_run(_st, targets, timeout):
        calls.append(tuple(sorted(targets)))
        return (
            {sid: True for sid in targets},
            {
                sid: {"last_success_at": "2026-12-05T07:00:00+00:00"}
                for sid in targets
            },
        )

    monkeypatch.setattr(probe, "_run_probes", fake_run)
    full = {"abs": "http://abs", "emby": "http://emby"}

    async def scenario():
        await probe.probe_health(settings, full)
        # ready 只探 abs，不能把共享的 60 秒缓存指纹改成子集。
        await probe.probe_health_now(settings, {"abs": "http://abs"})
        await probe.probe_health(settings, full)

    asyncio.run(scenario())
    assert calls == [("abs", "emby"), ("abs",)]
