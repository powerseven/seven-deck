# -*- coding: utf-8 -*-
"""X-Request-Id（decisions/0084）：生成、回显、非法替换、401/404 也有。"""
from __future__ import annotations

import re

from fastapi.testclient import TestClient

from seven_deck.main import create_app


def test_request_id_is_generated_and_unique():
    c = TestClient(create_app())
    a = c.get("/").headers.get("x-request-id", "")
    b = c.get("/").headers.get("x-request-id", "")
    assert re.fullmatch(r"[0-9a-f]{32}", a)
    assert re.fullmatch(r"[0-9a-f]{32}", b)
    assert a != b


def test_valid_inbound_request_id_is_echoed():
    c = TestClient(create_app())
    h = c.get("/api/health", headers={"X-Request-Id": "trace-123_ok"}).headers
    assert h["x-request-id"] == "trace-123_ok"


def test_invalid_inbound_request_id_is_replaced():
    c = TestClient(create_app())
    h = c.get("/api/health", headers={"X-Request-Id": "bad id !"}).headers
    assert h["x-request-id"] != "bad id !"
    assert re.fullmatch(r"[0-9a-f]{32}", h["x-request-id"])


def test_401_and_404_carry_request_id():
    c = TestClient(create_app())
    assert c.get("/api/deck").headers.get("x-request-id")
    assert c.get("/definitely-missing").headers.get("x-request-id")


def test_abs_proxy_path_does_not_get_request_id():
    c = TestClient(create_app())
    h = c.get("/audiobookshelf/api/libraries").headers
    assert "x-request-id" not in h
