"""存储不可用 / 忙时的降级（decisions/0084，AC-18）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import db
from seven_deck.main import create_app


def test_storage_errors_map_to_503(monkeypatch):
    app = create_app(mcp_token="")
    with TestClient(app, raise_server_exceptions=False) as client:
        def down(*_a, **_k):
            raise db.StorageUnavailable("down")

        monkeypatch.setattr(db, "read_conn", down)
        r = client.post("/api/login", json={"name": "x", "password": "y"})
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "storage_unavailable"

        def busy(*_a, **_k):
            raise db.StorageBusy("busy")

        monkeypatch.setattr(db, "read_conn", busy)
        r = client.post("/api/login", json={"name": "x", "password": "y"})
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "storage_busy"


def test_db_failure_after_login_returns_503_not_401(monkeypatch):
    """评审 P2-3：已登录用户在 DB 故障时得到 503，不能被 _current_user 吞成 401。"""
    app = create_app(mcp_token="")
    with TestClient(app, raise_server_exceptions=False) as client:
        login = client.post("/api/login", json={"name": "七七", "password": "pass123456"})
        assert login.status_code == 200, login.text

        def down(*_a, **_k):
            raise db.StorageUnavailable("down")

        monkeypatch.setattr(db, "read_conn", down)
        for path in ("/api/deck", "/api/notifications", "/api/me"):
            r = client.get(path)
            assert r.status_code == 503, (path, r.status_code, r.text)
            assert r.json()["error"]["code"] == "storage_unavailable", (path, r.text)


def test_health_reports_db_unavailable(monkeypatch):
    """评审 P2-7：DB 故障时 /api/health 不能继续 200/ok=true。"""
    app = create_app(mcp_token="")
    with TestClient(app, raise_server_exceptions=False) as client:
        def down():
            raise db.StorageUnavailable("down")

        monkeypatch.setattr(db, "verify", down)
        r = client.get("/api/health")
        assert r.status_code == 503
        body = r.json()
        assert body["ok"] is False
        assert body["error"]["code"] == "storage_unavailable"


def test_health_reports_integrity_failure(monkeypatch):
    app = create_app(mcp_token="")
    with TestClient(app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(
            db,
            "verify",
            lambda: {
                "ok": False,
                "version": 1,
                "journal_mode": "wal",
                "integrity": "database disk image is malformed",
            },
        )
        r = client.get("/api/health")
        assert r.status_code == 503
        assert r.json()["ok"] is False


def test_recent_writes_tool_returns_structured_failure(monkeypatch):
    """评审 P2-8：DB 不可用时 MCP 工具返回 {ok:false,error}，不抛协议错误。"""
    import asyncio

    from seven_deck import mcp_tools

    def down(**_kwargs):
        raise db.StorageUnavailable("down")

    monkeypatch.setattr(mcp_tools, "recent_write_log", down)
    out = asyncio.run(mcp_tools.tool_recent_writes())
    assert out["ok"] is False
    assert "StorageUnavailable" in out["error"]


def test_audit_failure_after_external_write_does_not_raise(monkeypatch):
    """评审 P2-6：外部写成功后 audit 落库失败只记日志，不把请求变成 503。"""
    from seven_deck import audit
    from seven_deck.repository import activity as act_repo

    def down(**_kwargs):
        raise db.StorageBusy("busy")

    monkeypatch.setattr(act_repo, "audit_record", down)
    # 不抛异常；返回值仍是 DB 路径（内部只 log warning）
    assert audit.record("tool", {}, {"ok": True}, user="kiwi")
