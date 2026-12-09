# -*- coding: utf-8 -*-
"""配置收口与结构化健康（decisions/0091/0093）：Settings 优先、不泄露内网、不伪造在线。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.config import settings
from seven_deck.main import create_app
from seven_deck.registry import health_targets
from seven_deck import sso as sso_mod
from seven_deck.services import catalog as catalog_svc
from seven_deck.services import health as health_svc
from seven_deck.services import sso as sso_svc

SRC = Path(__file__).resolve().parents[1] / "src" / "seven_deck"


def _admin_client() -> tuple[TestClient, dict]:
    user = users.add_user("config-admin", "pass123456", role="admin")
    c = TestClient(create_app(mcp_token=""))
    c.__enter__()
    h = {"Cookie": f"deck_session={users.make_session(user['id'], users.session_epoch(user))}"}
    return c, h


def test_no_hardcoded_lan_ip_in_required_paths():
    for rel in (
        "bindcheck.py",
        "inprogress.py",
        "api/health.py",
        "api/deck.py",
        "services/sso.py",
        "book_session.py",
    ):
        text = (SRC / rel).read_text(encoding="utf-8")
        assert "http://192.168.31" not in text, rel
        assert "192.168.31.231:" not in text, rel


def test_required_services_are_configured_from_settings(monkeypatch):
    for name in ("emby_url", "abs_url", "qb_url", "mp_url", "reader_url", "calibre_url"):
        monkeypatch.setattr(settings, name, "", raising=False)
    assert all(not catalog_svc.configured(spec) for spec in catalog_svc.REQUIRED)
    monkeypatch.setattr(settings, "emby_url", "http://emby.internal", raising=False)
    monkeypatch.setattr(settings, "reader_url", "http://reader.internal", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "http://cw.internal", raising=False)
    assert catalog_svc.configured(catalog_svc.REQUIRED[0]) is True
    assert catalog_svc.configured(catalog_svc.REQUIRED[2]) is True


def test_required_services_health_targets_come_from_settings(monkeypatch):
    """必需服务的健康目标只跟 Settings 走，不再被 services.yaml 固定（P1-1）。"""
    values = {
        "emby_url": "http://cfg-emby.internal:8396",
        "abs_url": "http://cfg-abs.internal:13378",
        "reader_url": "http://cfg-reader.internal:3310",
        "qb_url": "http://cfg-qb.internal:8085",
        "mp_url": "http://cfg-mp.internal:3000",
        "cw_url": "",
        "calibre_url": "http://cfg-cw.internal:8083",
    }
    for name, value in values.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    targets = health_targets()
    for spec in catalog_svc.REQUIRED:
        assert spec.key in targets, spec.key
    assert targets["emby"] == "http://cfg-emby.internal:8396"
    assert targets["abs"] == "http://cfg-abs.internal:13378"
    assert targets["reader"] == "http://cfg-reader.internal:3310"
    assert targets["qbittorrent"] == "http://cfg-qb.internal:8085"
    assert targets["moviepilot"] == "http://cfg-mp.internal:3000"
    assert targets["calibre"] == "http://cfg-cw.internal:8083"
    # 改配置就得跟着改；旧的 YAML 内网地址绝不能顶上来。
    monkeypatch.setattr(settings, "emby_url", "http://custom-emby.local:9999")
    assert health_targets()["emby"] == "http://custom-emby.local:9999"
    monkeypatch.setattr(settings, "emby_url", "")
    targets = health_targets()
    assert "emby" not in targets
    assert "192.168.31.231:8396" not in targets.values()


def test_ting_pod_urls_are_consumed(monkeypatch):
    monkeypatch.setattr(settings, "ting_url", "http://ting.internal:8099", raising=False)
    monkeypatch.setattr(settings, "pod_url", "http://pod.internal:8098", raising=False)
    targets = health_targets()
    assert targets["tingshu"] == "http://ting.internal:8099"
    assert targets["podcast"] == "http://pod.internal:8098"


def test_cw_url_is_the_effective_calibre_address(monkeypatch):
    """只配 CW_URL（旧部署）时，账号中心仍算已配置，适配器也走同一地址（P2-2）。"""
    from seven_deck.adapters import calibre as calibre_mod

    monkeypatch.setattr(settings, "reader_url", "http://reader.internal", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "", raising=False)
    monkeypatch.setattr(settings, "cw_url", "http://cw-old.internal:8083", raising=False)
    assert settings.effective_calibre_url == "http://cw-old.internal:8083"
    assert catalog_svc.configured(catalog_svc.REQUIRED[2]) is True
    assert calibre_mod._base(settings) == "http://cw-old.internal:8083"


def test_account_center_never_returns_internal_address(monkeypatch):
    monkeypatch.setattr(settings, "emby_url", "http://192.168.9.9:8396", raising=False)
    monkeypatch.setattr(settings, "emby_public_raw", "", raising=False)
    c, h = _admin_client()
    try:
        body = c.get("/api/me/bindings", headers=h).text
        rows = c.get("/api/me/bindings", headers=h).json()["bindings"]
        emby = next(x for x in rows if x["key"] == "emby")
        # 显式 PUBLIC 为空时回退 services.yaml 卡片 origin；它不是内网取数地址。
        assert emby["public_url"] == "https://emby.tinyseven.cc:7777"
        assert "192.168" not in body
    finally:
        c.__exit__(None, None, None)


def test_account_center_public_url_for_default_env(monkeypatch):
    """默认 .env.example 下 qB 显式公网、reader 回退 book 域，都要能「打开」。"""
    for name, value in {
        "emby_url": "http://192.168.31.231:8396",
        "abs_url": "http://192.168.31.231:13378",
        "reader_url": "http://192.168.31.231:3310",
        "calibre_url": "http://192.168.31.231:8083",
        "qb_url": "https://qb.tinyseven.cc:7777",
        "mp_url": "http://192.168.31.231:3000",
        "emby_public_raw": "",
        "abs_public_raw": "",
        "reader_public_raw": "",
        "calibre_public_raw": "",
        # .env.example 显式配置：不能回退到 services.yaml 的 CGNAT 展示地址。
        "qb_public_raw": "https://qb.tinyseven.cc:7777",
        "mp_public_raw": "",
    }.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    c, h = _admin_client()
    try:
        rows = c.get("/api/me/bindings", headers=h).json()["bindings"]
        by_key = {row["key"]: row for row in rows}
        assert by_key["qbittorrent"]["public_url"] == "https://qb.tinyseven.cc:7777"
        assert by_key["reader"]["public_url"] == "https://book.tinyseven.cc:7777"
        assert by_key["reader"]["configured"] is True
        for key in ("qbittorrent", "reader"):
            assert by_key[key]["public_url"]
            assert "192.168" not in by_key[key]["public_url"]
            assert "100." not in by_key[key]["public_url"]
    finally:
        c.__exit__(None, None, None)


def test_public_url_rejects_explicit_internal_cgnat_and_ipv6(monkeypatch):
    """显式 *_PUBLIC_URL 也要过内网校验，不能把内网/CGNAT 下发给浏览器（P3-1/3-3）。"""
    spec = next(s for s in catalog_svc.REQUIRED if s.key == "qbittorrent")
    for bad in (
        "http://192.168.1.9:8085",
        "http://10.0.0.8:8085",
        "http://172.20.0.8:8085",
        "http://127.0.0.1:8085",
        "http://100.73.100.77:8085",   # Tailscale/CGNAT，不是公网
        "http://[::1]:8085",
        "http://[fd00::1]:8085",
        "http://localhost:8085",
    ):
        monkeypatch.setattr(settings, "qb_public_raw", bad, raising=False)
        assert catalog_svc.public_url(spec) == "", bad
    monkeypatch.setattr(settings, "qb_public_raw", "https://qb.example:7777", raising=False)
    assert catalog_svc.public_url(spec) == "https://qb.example:7777"


def test_public_url_fallback_refuses_lan_and_cgnat_card(monkeypatch):
    """services.yaml 万一写的是内网/CGNAT 地址，也不能下发到账号中心。"""
    monkeypatch.setattr(settings, "qb_public_raw", "", raising=False)
    spec = next(s for s in catalog_svc.REQUIRED if s.key == "qbittorrent")
    for card in (
        "http://192.168.31.231:8085",
        "http://100.73.100.77:8085",
    ):
        monkeypatch.setattr(catalog_svc, "service_url", lambda key, card=card: card)
        assert catalog_svc.public_url(spec) == ""


def test_handoff_and_related_use_same_internal_url_guard(monkeypatch):
    """handoff 与账号中心共用内网校验，显式内网地址不会从任一入口下发（P3-1）。"""
    monkeypatch.setattr(settings, "qb_public_raw", "http://192.168.1.9:8085", raising=False)
    assert sso_svc.public_url(sso_mod.get("qbittorrent")) == ""

    monkeypatch.setattr(settings, "ting_public", "http://100.73.100.77:8099/ting", raising=False)
    monkeypatch.setattr(settings, "pod_public", "https://pod.example", raising=False)
    abs_spec = next(s for s in catalog_svc.REQUIRED if s.key == "abs")
    related = catalog_svc.related(abs_spec)
    assert related == [{"label": "播客", "url": "https://pod.example/"}]


def test_health_services_is_structured_and_declares_unknown(monkeypatch):
    monkeypatch.setattr(settings, "reader_url", "", raising=False)
    monkeypatch.setattr(health_svc, "health_targets", lambda: {})

    async def fake_probe():
        return {"emby": {"up": True, "status": "up", "checked_at": 1.0}}

    monkeypatch.setattr(health_svc, "probe_detail", fake_probe)
    c, h = _admin_client()
    try:
        r = c.get("/api/health/services", headers=h)
        assert r.status_code == 200
        body = r.json()
        assert body["up"] == {"emby": True}
        assert body["checked_at"]
        by_id = {row["id"]: row for row in body["services"]}
        assert by_id["emby"]["status"] == "up"
        assert by_id["emby"]["required"] is True
        # reader 没配地址：不能因为“没探测”就显示在线
        assert by_id["reader"]["status"] == "unconfigured"
        for row in body["services"]:
            assert set(row) >= {"id", "name", "status", "checked_at", "required"}
            assert "192.168" not in str(row)
    finally:
        c.__exit__(None, None, None)


def test_health_services_unconfigured_beats_stale_probe(monkeypatch):
    """未配置优先于任何探测结果，旧目标/缓存不能把 unconfigured 盖掉（P1-1）。"""
    monkeypatch.setattr(settings, "reader_url", "", raising=False)

    async def fake_probe():
        return {"reader": {"up": True, "status": "up", "checked_at": 1.0}}

    monkeypatch.setattr(health_svc, "probe_detail", fake_probe)
    c, h = _admin_client()
    try:
        body = c.get("/api/health/services", headers=h).json()
        reader = next(row for row in body["services"] if row["id"] == "reader")
        assert reader["status"] == "unconfigured"
        assert reader["checked_at"] == ""
        assert "reader" not in body["up"]
    finally:
        c.__exit__(None, None, None)


def test_health_services_anonymous_401(monkeypatch):
    c = TestClient(create_app(mcp_token=""))
    assert c.get("/api/health/services").status_code == 401


def test_env_example_documents_new_keys():
    env = (Path(__file__).resolve().parents[1] / ".env.example").read_text(encoding="utf-8")
    for key in (
        "READER_URL", "READER_PUBLIC_URL", "KREA_URL", "KREA_PUBLIC_URL",
        "TING_URL", "TING_PUBLIC_URL", "POD_URL", "POD_PUBLIC_URL",
        "QB_PUBLIC_URL", "CW_URL",
    ):
        assert f"{key}=" in env or key in env, key
    # 默认示例必须让看书行「已配置」且能拿到 book 域；否则 R1/U9 在默认部署下不成立。
    lines = dict(
        line.split("=", 1)
        for line in env.splitlines()
        if line and not line.lstrip().startswith("#") and "=" in line
    )
    assert lines["READER_URL"].strip()
    assert lines["READER_PUBLIC_URL"].strip().startswith("https://")
    # qB 账号中心「打开」必须指向公网域，不能回退 services.yaml 的 100.64/10（P2-1）。
    assert lines["QB_PUBLIC_URL"].strip().startswith("https://")


def test_reader_book_deeplink_is_opt_in(monkeypatch):
    """深链默认关闭；只能由显式配置打开，未验证不改变默认落点。"""
    from seven_deck import config

    assert hasattr(config.settings, "reader_book_deeplink")
    assert config.settings.reader_book_deeplink is False
    monkeypatch.setenv("READER_BOOK_DEEPLINK", "1")
    fresh = config.Settings()
    assert fresh.reader_book_deeplink is True
    monkeypatch.setenv("READER_BOOK_DEEPLINK", "0")
    assert config.Settings().reader_book_deeplink is False
