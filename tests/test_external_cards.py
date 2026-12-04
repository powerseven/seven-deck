"""公网入口只下发「对外放开的」服务卡片（decisions/0071）。

背景：Lucky 上只留了 emby / book / audiobook / deck 四条规则对外，
其余 40 多条全关。如果 deck 页面在外网仍然把 35 张卡全列出来，人点进去
就是 404。所以按来源分流：公网 Host 只给 `external: true` 的那几张，
内网直连照旧全量。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import config, users
from seven_deck.main import create_app
from seven_deck.registry import load_services

PUBLIC_HOST = "deck.tinyseven.cc"


def _client() -> TestClient:
    users.add_user("七七", "pass123456")
    client = TestClient(create_app(mcp_token=""))
    client.__enter__()
    resp = client.post("/api/login", json={"name": "七七", "password": "pass123456"})
    assert resp.status_code == 200
    return client


def test_public_host_only_returns_external_cards(monkeypatch):
    monkeypatch.setattr(config.settings, "deck_public", f"https://{PUBLIC_HOST}")
    client = _client()
    try:
        resp = client.get("/api/deck", headers={"host": PUBLIC_HOST})
        assert resp.status_code == 200
        cards = resp.json()["services"]

        assert cards, "公网入口至少要有一张卡，否则页面是空的"
        assert all(c["external"] for c in cards), "公网不该出现未对外放开的服务"
        # 以 services.yaml 为准（0083）：`emby-music` 与 `music` 落点相同、显示名都是
        # 「音乐」，已合并成一条；`calibre`/`abs` 是 `external: false`（0075 有意为之），
        # **不许**因为这条断言把它们加回公网清单。
        expected = {c.id for c in load_services() if c.external}
        assert {c["id"] for c in cards} == expected
        assert "emby-music" not in expected
    finally:
        client.__exit__(None, None, None)


def test_lan_host_returns_every_card(monkeypatch):
    monkeypatch.setattr(config.settings, "deck_public", f"https://{PUBLIC_HOST}")
    client = _client()
    try:
        resp = client.get("/api/deck", headers={"host": "192.168.31.231:9100"})
        assert resp.status_code == 200
        ids = {c["id"] for c in resp.json()["services"]}

        expected = {c.id for c in load_services()}
        assert ids == expected
        # 内网必须仍能看到没对外的那些，否则门户在内网就废了
        assert "octop" in ids and "dockge" in ids
    finally:
        client.__exit__(None, None, None)


def test_public_filter_does_not_poison_cache(monkeypatch):
    """先公网后内网，内网仍拿到全量——过滤只作用在响应副本上，不改缓存原件。"""
    monkeypatch.setattr(config.settings, "deck_public", f"https://{PUBLIC_HOST}")
    client = _client()
    try:
        first = client.get("/api/deck", headers={"host": PUBLIC_HOST}).json()["services"]
        second = client.get("/api/deck", headers={"host": "192.168.31.231:9100"}).json()["services"]

        assert len(first) < len(second)
        assert len(second) == len(load_services())
    finally:
        client.__exit__(None, None, None)
