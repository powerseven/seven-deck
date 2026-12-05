# -*- coding: utf-8 -*-
"""request_id、访问日志与出站透传（decisions/0084）。"""

from __future__ import annotations

import ast
import asyncio
import logging
from pathlib import Path
import re

import pytest
from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

import seven_deck
from seven_deck import observability, users
from seven_deck.adapters.base import make_client
from seven_deck.config import settings
from seven_deck.main import create_app
from seven_deck.observability import REQUEST_ID_HEADER, RequestIdMiddleware

HEX32 = re.compile(r"^[0-9a-f]{32}$")


@pytest.fixture()
def client():
    return TestClient(create_app())


def _access(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == "seven_deck.access"]


def test_generate_echo_and_reject_bad_ids(client, caplog):
    caplog.set_level(logging.INFO, logger="seven_deck.access")

    first = client.get("/api/health")
    second = client.get("/api/health")
    assert first.status_code == 200
    assert HEX32.match(first.headers[REQUEST_ID_HEADER])
    assert first.headers[REQUEST_ID_HEADER] != second.headers[REQUEST_ID_HEADER]

    echoed = client.get(
        "/api/health", headers={REQUEST_ID_HEADER: "abc-123_XYZ.9"}
    )
    assert echoed.headers[REQUEST_ID_HEADER] == "abc-123_XYZ.9"

    for bad in ("bad id", "x" * 65, "a,b"):
        resp = client.get("/api/health", headers={REQUEST_ID_HEADER: bad})
        assert resp.headers[REQUEST_ID_HEADER] != bad
        assert HEX32.match(resp.headers[REQUEST_ID_HEADER])


def test_invalid_raw_header_bytes_are_rejected_without_echo():
    class Dummy:
        async def __call__(self, scope, receive, send):  # pragma: no cover
            pass

    middleware = RequestIdMiddleware(Dummy())
    for raw in (b"", b"a b", b"a\r\nb", "中文".encode("utf-8"), b"a,b", b"x" * 65):
        scope = {"type": "http", "headers": [(b"x-request-id", raw)]}
        rid, rejected = middleware._incoming_id(scope)
        assert rejected is True
        assert HEX32.match(rid)


def test_every_response_kind_has_request_id(client):
    for path in ("/api/health", "/api/version", "/nope", "/index.html"):
        resp = client.get(path)
        assert resp.headers.get(REQUEST_ID_HEADER), path


def test_duplicate_header_is_rejected():
    app = FastAPI()

    @app.get("/x")
    async def x():
        return {"ok": True}

    app.add_middleware(RequestIdMiddleware)
    client = TestClient(app)
    # TestClient 会合并同名头；用原始 headers 列表构造两次同名值。
    resp = client.get("/x", headers=[("X-Request-Id", "aaa"), ("X-Request-Id", "bbb")])
    got = resp.headers[REQUEST_ID_HEADER]
    assert got not in {"aaa", "bbb"}
    assert HEX32.match(got)


def test_access_log_fields_path_without_query_and_app_log_shares_id(client, caplog):
    caplog.set_level(logging.INFO, logger="seven_deck.access")

    resp = client.get("/api/health?token=CANARY_TOKEN_9f3a&q=secret")
    record = _access(caplog)[-1]

    assert record.event == "http_request"
    assert record.request_id == resp.headers[REQUEST_ID_HEADER]
    assert record.method == "GET"
    assert record.path == "/api/health"
    assert "?" not in record.path
    assert "CANARY_TOKEN_9f3a" not in record.path
    assert record.status == 200
    assert isinstance(record.duration_ms, int)
    assert record.user_id is None


def test_one_access_log_per_request(client, caplog):
    caplog.set_level(logging.INFO, logger="seven_deck.access")
    client.get("/api/health")
    assert len(_access(caplog)) == 1


def test_application_log_inside_request_has_same_id():
    app = FastAPI()
    seen: list[str | None] = []

    @app.get("/logged")
    async def logged():
        logger = logging.getLogger("seven_deck.test")
        logger.info("inside request")
        seen.append(observability.current_request_id.get())
        return {"ok": True}

    app.add_middleware(RequestIdMiddleware)
    resp = TestClient(app).get("/logged", headers={REQUEST_ID_HEADER: "rid-abc-1"})
    assert resp.headers[REQUEST_ID_HEADER] == "rid-abc-1"
    assert seen == ["rid-abc-1"]


def test_unhandled_exception_returns_500_json_with_header(caplog):
    app = FastAPI()

    @app.get("/boom")
    async def boom():
        raise RuntimeError("CANARY_EXCEPTION_SECRET")

    app.add_middleware(RequestIdMiddleware)
    client = TestClient(app, raise_server_exceptions=False)
    caplog.set_level(logging.INFO, logger="seven_deck.access")

    resp = client.get("/boom", headers={REQUEST_ID_HEADER: "rid-500"})
    assert resp.status_code == 500
    assert resp.headers[REQUEST_ID_HEADER] == "rid-500"
    assert resp.json() == {"ok": False, "error": "internal_server_error"}
    assert "CANARY_EXCEPTION_SECRET" not in resp.text
    record = _access(caplog)[-1]
    assert record.status == 500
    assert record.error == "RuntimeError"


def test_streaming_response_has_header_and_logs():
    app = FastAPI()

    @app.get("/stream")
    async def stream():
        def gen():
            yield b"a"
            yield b"b"

        return StreamingResponse(gen(), media_type="text/plain")

    app.add_middleware(RequestIdMiddleware)
    resp = TestClient(app).get("/stream")
    assert resp.status_code == 200
    assert resp.text == "ab"
    assert HEX32.match(resp.headers[REQUEST_ID_HEADER])


def test_user_id_anonymous_login_and_token(client, caplog):
    caplog.set_level(logging.INFO, logger="seven_deck.access")
    client.get("/api/health")
    assert _access(caplog)[-1].user_id is None

    if not users.list_users():
        users.add_user("seven", "x" * 12, role="admin")
    user = users.list_users()[0]
    login = client.post(
        "/api/login", json={"name": user["name"], "password": "x" * 12}
    )
    assert login.status_code == 200
    client.get("/api/health")
    assert _access(caplog)[-1].user_id == user["id"]


def test_token_user_id_in_access_log(monkeypatch, caplog):
    import seven_deck.main as main

    token = "t0k-" + "a" * 20

    async def fake_probe(_st, targets):
        return {}

    monkeypatch.setattr(main, "probe_health", fake_probe)
    caplog.set_level(logging.INFO, logger="seven_deck.access")
    client = TestClient(main.create_app(mcp_token=token))
    resp = client.get(
        "/api/health/services", headers={"Authorization": f"Bearer {token}"}
    )
    assert resp.status_code == 200
    assert _access(caplog)[-1].user_id == "token"


def test_make_client_carries_request_id():
    ctx_token = observability.current_request_id.set("rid-out-1")
    try:
        client = make_client(settings)
        assert client.headers["X-Request-Id"] == "rid-out-1"
        assert "authorization" not in {k.lower() for k in client.headers}
        asyncio.run(client.aclose())
    finally:
        observability.current_request_id.reset(ctx_token)

    client = make_client(settings)
    assert "x-request-id" not in {k.lower() for k in client.headers}
    asyncio.run(client.aclose())


def test_unhandled_exception_logs_redacted_exception(caplog):
    app = FastAPI()

    @app.get("/boom-json")
    async def boom_json():
        raise RuntimeError(
            'upstream body {"token": "CANARY_500_TOKEN", '
            '"password": "CANARY_500_PASSWORD"} '
            "https://host/api?access_token=CANARY_500_QUERY"
        )

    app.add_middleware(RequestIdMiddleware)
    client = TestClient(app, raise_server_exceptions=False)
    caplog.set_level(logging.INFO, logger="seven_deck.access")

    resp = client.get("/boom-json", headers={REQUEST_ID_HEADER: "rid-500-stack"})
    assert resp.status_code == 500
    assert resp.headers[REQUEST_ID_HEADER] == "rid-500-stack"

    failed = [
        record
        for record in caplog.records
        if record.name == "seven_deck.access" and record.getMessage() == "http_request_failed"
    ]
    assert failed, "unhandled 500 must leave an exception log record"
    assert failed[0].request_id == "rid-500-stack"
    assert failed[0].exc_info is not None

    rendered = observability.JsonFormatter().format(failed[0])
    assert "http_request_failed" in rendered
    assert "exception" in rendered
    for canary in ("CANARY_500_TOKEN", "CANARY_500_PASSWORD", "CANARY_500_QUERY"):
        assert canary not in rendered


def test_server_package_has_no_print_bypassing_json_logs():
    """print 绕过 formatter/request_id/脱敏；只允许命令行工具 cli.py 使用。"""
    root = Path(seven_deck.__file__).resolve().parent
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        if path.name == "cli.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "print"
            ):
                offenders.append(f"{path.relative_to(root)}:{node.lineno}")
    assert offenders == []


def test_invalid_incoming_request_id_marks_rejected_without_value(client, caplog):
    caplog.set_level(logging.INFO, logger="seven_deck.access")
    client.get("/api/health", headers={REQUEST_ID_HEADER: "bad id CANARY_INVALID_RID"})
    record = _access(caplog)[-1]
    assert record.request_id_rejected is True
    assert "CANARY_INVALID_RID" not in caplog.text

    _access(caplog).clear()
    client.get("/api/health", headers={REQUEST_ID_HEADER: "rid-good-1"})
    record = _access(caplog)[-1]
    assert record.request_id_rejected is False
