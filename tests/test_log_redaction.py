# -*- coding: utf-8 -*-
"""日志脱敏（decisions/0084）：message、异常栈、text 回退与 fail-safe。"""

from __future__ import annotations

import json
import logging
import sys

import pytest

from seven_deck import observability
from seven_deck.observability import JsonFormatter, TextFormatter, redact_text


def _record(message: str, exc_info=None, **extra) -> logging.LogRecord:
    record = logging.LogRecord(
        "seven_deck.test",
        logging.ERROR,
        __file__,
        1,
        message,
        (),
        exc_info,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_header_and_auth_values_are_redacted():
    text = (
        "Authorization: Bearer CANARY_BEARER_123456\n"
        "Cookie: deck_session=CANARY_COOKIE_123456\n"
        "Set-Cookie: session=CANARY_SETCOOKIE_123456;\n"
        "X-Api-Key: CANARY_APIKEY_123456\n"
        "Basic Q0FOQVJZX0JBU0lDXzEyMzQ1Ng=="
    )
    out = redact_text(text)
    for canary in (
        "CANARY_BEARER_123456",
        "CANARY_COOKIE_123456",
        "CANARY_SETCOOKIE_123456",
        "CANARY_APIKEY_123456",
        "Q0FOQVJZX0JBU0lDXzEyMzQ1Ng",
    ):
        assert canary not in out


def test_key_values_and_query_strings_are_redacted():
    text = (
        "token=CANARY_TOKEN_9f3a password: CANARY_PASSWORD "
        "api_key=CANARY_APIKEY client_secret=CANARY_CLIENTSECRET "
        "https://host/path?token=CANARY_QUERY&q=CANARY_Q"
    )
    out = redact_text(text)
    for canary in (
        "CANARY_TOKEN_9f3a",
        "CANARY_PASSWORD",
        "CANARY_APIKEY",
        "CANARY_CLIENTSECRET",
        "CANARY_QUERY",
        "CANARY_Q",
    ):
        assert canary not in out


def test_url_userinfo_is_redacted():
    out = redact_text("https://alice:CANARY_PASS@example.com/x")
    assert "CANARY_PASS" not in out
    assert "alice" not in out


def test_registered_secret_exact_and_encoded_forms():
    canary = "CANARY_KNOWN_SECRET_123/+=="
    observability.register_secret(canary)
    out = redact_text(f"value={canary} encoded={canary!r}")
    assert canary not in out
    assert "***" in out


def test_json_formatter_redacts_exception_stack():
    try:
        raise RuntimeError(
            "upstream https://host/api?token=CANARY_EXC_QUERY failed "
            "Authorization: Bearer CANARY_EXC_BEARER password=CANARY_EXC_PW"
        )
    except RuntimeError:
        exc_info = sys.exc_info()

    raw = JsonFormatter().format(_record("boom", exc_info=exc_info))
    assert "\n" not in raw  # 一条日志一行
    data = json.loads(raw)
    assert data["level"] == "ERROR"
    assert data["logger"] == "seven_deck.test"
    assert "exception" in data
    for canary in ("CANARY_EXC_QUERY", "CANARY_EXC_BEARER", "CANARY_EXC_PW"):
        assert canary not in raw


def test_json_formatter_has_request_id_and_extras():
    token = observability.current_request_id.set("rid-log-1")
    try:
        raw = JsonFormatter().format(
            _record("hello", event="http_request", status=200, user_id=None)
        )
    finally:
        observability.current_request_id.reset(token)
    data = json.loads(raw)
    assert data["request_id"] == "rid-log-1"
    assert data["event"] == "http_request"
    assert data["status"] == 200


def test_json_formatter_fail_safe_never_returns_original(monkeypatch):
    canary = "CANARY_REDACTION_CRASH"

    def boom(_text):
        raise ValueError("redactor crashed")

    monkeypatch.setattr(observability, "redact_text", boom)
    raw = JsonFormatter().format(_record(f"message with {canary}"))
    assert canary not in raw
    data = json.loads(raw)
    assert data["message"] == "log_redaction_failed"


def test_text_formatter_still_redacts():
    raw = TextFormatter().format(
        _record("Authorization: Bearer CANARY_TEXT_BEARER token=CANARY_TEXT")
    )
    assert "CANARY_TEXT_BEARER" not in raw
    assert "CANARY_TEXT" not in raw


@pytest.mark.parametrize(
    "text",
    [
        '{"password": "CANARY_JSON_PW"}',
        "{'password': 'CANARY_DICT_PW'}",
        '{"token": "CANARY_JSON_TOKEN"}',
        '{"Cookie": "a=CANARY_COOKIE"}',
        'password="CANARY_QUOTED_PW"',
        'token = "CANARY_SPACE"',
        'headers={"Cookie": "deck_session=CANARY_NESTED"}',
        'headers={"Authorization": "Bearer CANARY_NESTED_AUTH"}',
        '{"accessToken": "CANARY_CAMEL"}',
        '{"secret_key": "CANARY_SECRET_KEY"}',
        '{"csrf_token": "CANARY_CSRF"}',
        '{"deck_session": "CANARY_DECK_SESSION"}',
        '{"password": "CANARY_ESCAPED\\"VALUE"}',
        r'{\"token\": \"CANARY_ESCAPED_JSON\"}',
    ],
)
def test_serialized_key_value_forms_are_redacted(text):
    out = redact_text(text)
    assert "CANARY" not in out, (text, out)


def test_upstream_agent_body_in_exception_is_redacted():
    from seven_deck.adapters.hermes_agents import AgentError

    exc = AgentError(
        '网关返回 HTTP 500：{"error":"bad gateway",'
        '"token":"CANARY_UPSTREAM_TOKEN","password":"CANARY_UPSTREAM_PW"}'
    )
    try:
        raise exc
    except AgentError:
        exc_info = sys.exc_info()

    raw = JsonFormatter().format(
        _record("agent 回答失败，退回 LLM/规则：%s" % exc, exc_info=exc_info)
    )
    assert "\n" not in raw
    assert "exception" in json.loads(raw)
    for canary in ("CANARY_UPSTREAM_TOKEN", "CANARY_UPSTREAM_PW"):
        assert canary not in raw


def test_exception_stack_dict_repr_is_redacted():
    try:
        raise RuntimeError(
            "vault credential = {'token': 'CANARY_EXC_DICT_TOKEN', "
            "'password': 'CANARY_EXC_DICT_PW'}"
        )
    except RuntimeError:
        exc_info = sys.exc_info()

    raw = JsonFormatter().format(_record("boom", exc_info=exc_info))
    for canary in ("CANARY_EXC_DICT_TOKEN", "CANARY_EXC_DICT_PW"):
        assert canary not in raw


def test_nested_object_values_are_redacted_as_a_whole():
    """R1 回归：敏感键的值是对象/数组时，内层凭据不能残留。"""
    bodies = [
        {"token": {"access_token": "CANARY_NESTED_TOKEN"}},
        {"password": {"value": "CANARY_NESTED_PW"}},
        {"token": {"nested": {"value": "CANARY_NESTED_DEEP"}}},
        {"tokens": ["CANARY_NESTED_LIST"]},
        {"api_keys": {"primary": "CANARY_NESTED_KEY"}},
        {"session": {"id": "CANARY_NESTED_SESSION"}},
        {"headers": {"Authorization": {"raw": "Bearer CANARY_NESTED_AUTH"}}},
    ]
    for body in bodies:
        for text in (json.dumps(body, ensure_ascii=False), repr(body)):
            out = redact_text(text)
            assert "CANARY_NESTED" not in out, (body, text, out)


def test_escaped_nested_json_is_redacted():
    body = {"token": {"access_token": "CANARY_ESCAPED_NESTED"}}
    escaped = json.dumps(body, ensure_ascii=False).replace('"', '\\"')
    out = redact_text(f"upstream body: {escaped}")
    assert "CANARY_ESCAPED_NESTED" not in out


def test_json_formatter_redacts_nested_object_message_and_exception():
    body = {"token": {"access_token": "CANARY_FORMATTER_TOKEN"}}
    raw = JsonFormatter().format(
        _record("upstream rejected: " + json.dumps(body, ensure_ascii=False))
    )
    assert "CANARY_FORMATTER_TOKEN" not in raw

    try:
        raise RuntimeError(
            "upstream rejected: "
            + json.dumps(
                {"password": {"value": "CANARY_EXC_NESTED_PW"}}, ensure_ascii=False
            )
        )
    except RuntimeError:
        exc_info = sys.exc_info()
    raw = JsonFormatter().format(_record("boom", exc_info=exc_info))
    assert "CANARY_EXC_NESTED_PW" not in raw


@pytest.mark.parametrize(
    "text",
    [
        "password=abc,CANARY_COMMA_SUFFIX",
        "password=abc;CANARY_SEMI_SUFFIX",
        "token=abc&next=1",
    ],
)
def test_bare_value_separator_suffix_is_not_left_behind(text):
    out = redact_text(text)
    assert "CANARY_COMMA_SUFFIX" not in out
    assert "CANARY_SEMI_SUFFIX" not in out
    assert "password=***" in out or "token=***" in out


def test_text_formatter_keeps_access_fields():
    raw = TextFormatter().format(
        _record(
            "http_request",
            event="http_request",
            method="GET",
            path="/api/health",
            status=200,
            duration_ms=12,
            user_id=None,
            request_id_rejected=True,
        )
    )
    for token in ("event=http_request", "method=GET", "path=/api/health",
                  "status=200", "duration_ms=12", "request_id_rejected=True"):
        assert token in raw


def test_bare_value_with_space_is_fully_redacted_until_next_assignment():
    out = redact_text("password=hunter2 CANARY_SPACE_SUFFIX")
    assert "CANARY_SPACE_SUFFIX" not in out
    assert out == "password=***"

    kept = redact_text("password=hunter2 status=200")
    assert "hunter2" not in kept
    assert kept == "password=*** status=200"
