# -*- coding: utf-8 -*-
"""看书（Krea/reader）入口与「正在进行」书泳道（decisions/0089）。

不连真实 reader：深链按配置拼，取数用假 AsyncClient。
"""

from __future__ import annotations

import asyncio

from seven_deck import inprogress
from seven_deck.config import settings
from seven_deck.services import catalog as catalog_svc


class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _Client:
    def __init__(self, payload=None, error=None):
        self._payload = payload
        self._error = error

    async def get(self, url, **kwargs):
        if self._error:
            raise self._error
        return _Resp(self._payload)


class _CM:
    def __init__(self, payload=None, error=None):
        self._client = _Client(payload, error)

    async def __aenter__(self):
        if self._client._error:
            raise self._client._error
        return self._client

    async def __aexit__(self, *exc):
        return False


def _mk(payload=None, error=None):
    return lambda *a, **k: _CM(payload, error)


def test_reader_link_uses_configured_public_base(monkeypatch):
    monkeypatch.setattr(settings, "reader_public", "https://book.example", raising=False)
    assert inprogress._reader_link("/reader/read/", "b1") == "https://book.example/reader/read/b1"
    monkeypatch.setattr(settings, "reader_public", "", raising=False)
    assert inprogress._reader_link("/reader/read/", "b1") == ""


def test_reading_now_maps_reader_payload(monkeypatch):
    monkeypatch.setattr(settings, "reader_url", "http://reader.internal:3310", raising=False)
    monkeypatch.setattr(settings, "reader_public", "https://book.example", raising=False)
    monkeypatch.setattr(
        inprogress,
        "make_client",
        _mk({"authenticated": True, "recent": [
            {"id": "b1", "title": "三体", "author": "刘慈欣", "percent": 0.42},
        ]}),
    )
    rows = asyncio.run(inprogress._reading_now("session=abc"))
    assert rows and rows[0]["lens"] == "book"
    assert rows[0]["src"] == "reader"
    assert rows[0]["title"] == "三体"
    assert rows[0]["deep_link"] == "https://book.example/reader/read/b1"
    assert rows[0]["image_url"] == "https://book.example/reader/cover/b1"


def test_reading_now_failure_is_empty_not_500(monkeypatch):
    monkeypatch.setattr(settings, "reader_url", "http://reader.internal:3310", raising=False)
    monkeypatch.setattr(inprogress, "make_client", _mk(error=RuntimeError("reader down")))
    assert asyncio.run(inprogress._reading_now("session=abc")) == []


def test_reader_requires_reader_url_and_effective_calibre(monkeypatch):
    spec = next(s for s in catalog_svc.REQUIRED if s.key == "reader")
    monkeypatch.setattr(settings, "reader_url", "", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "http://cw.internal", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    assert catalog_svc.configured(spec) is False
    monkeypatch.setattr(settings, "reader_url", "http://reader.internal", raising=False)
    assert catalog_svc.configured(spec) is True


def test_abs_now_failure_is_empty_not_500(monkeypatch):
    """ABS 故障注入：听课/播客两格空着，不能拖垮「正在进行」。"""
    monkeypatch.setattr(settings, "abs_url", "http://abs.internal:13378", raising=False)
    monkeypatch.setattr(settings, "abs_key", "k", raising=False)
    monkeypatch.setattr(settings, "abs_user", "default", raising=False)
    monkeypatch.setattr(inprogress, "make_client", _mk(error=RuntimeError("abs down")))
    assert asyncio.run(inprogress._abs_now({"abs": "a1"})) == []
