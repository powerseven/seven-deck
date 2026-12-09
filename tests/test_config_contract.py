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
    """qB 有显式公网需能「打开」；reader 没显式公网时不再回退 services.yaml。"""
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
        # 没有 READER/KREA/CALIBRE_PUBLIC_URL 时，reader 不能拿 services.yaml
        # 的展示地址冒充可 handoff 的公网入口（评审 P2-2）。
        assert by_key["reader"]["public_url"] == ""
        assert by_key["reader"]["configured"] is True
        assert any("READER_PUBLIC_URL" in h for h in by_key["reader"]["hints"])
        assert by_key["qbittorrent"]["public_url"]
        assert "192.168" not in by_key["qbittorrent"]["public_url"]
        assert "100." not in by_key["qbittorrent"]["public_url"]
    finally:
        c.__exit__(None, None, None)


def test_reader_without_explicit_origin_has_no_open_and_handoff_is_not_configured(monkeypatch):
    """configured=true（内网地址齐）但无显式公网：账号中心不开「打开」，
    handoff 明确 not_configured，两个入口口径一致（评审 P2-2）。

    这里故意用内网主机名（而不是裸 IP），且不 monkeypatch 派生属性
    `calibre_public`，确保测到真实的 `CALIBRE_URL` 回退路径。
    """
    from seven_deck import vault

    for name, value in {
        "reader_url": "http://reader.internal:3310",
        "calibre_url": "http://calibre.internal:8083",
        "cw_url": "",
        "reader_public_raw": "",
        "calibre_public_raw": "",
    }.items():
        monkeypatch.setattr(settings, name, value, raising=False)
    c, h = _admin_client()
    try:
        uid = users.find_user("config-admin")["id"]
        vault.set_credential(uid, "calibre", "tinyseven", "pw", "sess")
        rows = c.get("/api/me/bindings", headers=h).json()["bindings"]
        reader = next(row for row in rows if row["key"] == "reader")
        assert reader["configured"] is True
        assert reader["public_url"] == ""
        assert any("READER_PUBLIC_URL" in hint for hint in reader["hints"])
        # calibre 的 handoff 基址与账号中心同源：没有显式公网就是空。
        assert sso_svc.public_url(sso_mod.get("calibre")) == ""

        r = c.post("/api/handoff/reader", json={"then": "/reader/"}, headers=h)
        assert r.status_code == 400, r.text
        assert r.json()["error"]["code"] == "not_configured"
        assert "calibre.internal" not in r.text
    finally:
        c.__exit__(None, None, None)


def test_public_origin_rejects_lan_hostnames(monkeypatch):
    """显式公网填成 .internal/.lan/单标签主机名时，账号中心/handoff/书架都不能当公网（P2-1）。"""
    from seven_deck.services import bookshelf as bookshelf_svc
    from seven_deck.services.net import looks_internal

    reader_spec = next(s for s in catalog_svc.REQUIRED if s.key == "reader")
    for host in (
        "book.internal",
        "book.lan",
        "book.home",
        "book.local",
        "book.localdomain",
        "calibre-web",  # 单标签主机名（Docker 服务名）
        "localhost",
    ):
        monkeypatch.setattr(settings, "reader_public_raw", f"http://{host}:7777", raising=False)
        monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)
        monkeypatch.setattr(settings, "reader_url", "http://reader.internal:3310", raising=False)
        monkeypatch.setattr(settings, "calibre_url", "http://calibre.internal:8083", raising=False)
        assert looks_internal(f"http://{host}:7777") is True, host
        assert catalog_svc.public_url(reader_spec) == "", host
        assert sso_svc.public_url(sso_mod.get("calibre")) == "", host
        # 消费方（书架）不能把内网主机名拼进 read_url/cover_url。
        assert bookshelf_svc._read_url("44") == "", host
        assert bookshelf_svc._cover_url("44") == "", host
        assert any("内网/CGNAT" in hint for hint in catalog_svc.reader_config_hints()), host

    # 真公网域名不能被误杀。
    monkeypatch.setattr(settings, "reader_public_raw", "https://book.tinyseven.cc:7777", raising=False)
    assert looks_internal("https://book.tinyseven.cc:7777") is False
    assert catalog_svc.public_url(reader_spec) == "https://book.tinyseven.cc:7777"
    assert sso_svc.public_url(sso_mod.get("calibre")) == "https://book.tinyseven.cc:7777"
    assert settings.book_public_origin == "https://book.tinyseven.cc:7777"
    assert not any("内网/CGNAT" in hint for hint in catalog_svc.reader_config_hints())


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


def test_origin_of_normalizes_public_paths_and_rejects_relative():
    from seven_deck.core.config import origin_of

    assert origin_of("https://book.example/reader/") == "https://book.example"
    assert origin_of("https://book.example:7777/reader") == "https://book.example:7777"
    assert origin_of("https://book.example") == "https://book.example"
    assert origin_of("book.example/reader") == ""
    assert origin_of("") == ""


def test_reader_public_path_is_normalized_in_account_center_and_links(monkeypatch):
    from seven_deck import inprogress

    monkeypatch.setattr(settings, "reader_public_raw", "https://book.example/reader/", raising=False)
    monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)
    spec = next(s for s in catalog_svc.REQUIRED if s.key == "reader")
    assert catalog_svc.public_url(spec) == "https://book.example"
    assert sso_svc.public_url(sso_mod.get("calibre")) == "https://book.example"
    assert inprogress._reader_link("/reader/read/", "44") == "https://book.example/reader/read/44"


def test_reader_config_hints_name_variables_without_values(monkeypatch):
    monkeypatch.setattr(settings, "reader_url", "", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    hints = catalog_svc.reader_config_hints()
    text = "\n".join(hints)
    assert "READER_URL" in text and "CALIBRE_URL" in text
    assert "READER_PUBLIC_URL" in text
    assert "http" not in text

    monkeypatch.setattr(settings, "reader_url", "http://reader.internal/reader", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "http://cw.internal/book", raising=False)
    monkeypatch.setattr(settings, "reader_public_raw", "https://book.example/reader/", raising=False)
    text = "\n".join(catalog_svc.reader_config_hints())
    assert "带了路径" in text
    assert "reader.internal" not in text and "book.example" not in text

    monkeypatch.setattr(settings, "reader_url", "http://reader.internal", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "http://cw.internal", raising=False)
    monkeypatch.setattr(settings, "reader_public_raw", "http://192.168.9.9:7777", raising=False)
    text = "\n".join(catalog_svc.reader_config_hints())
    assert "内网" in text or "CGNAT" in text


def test_account_center_reader_row_exposes_hints(monkeypatch):
    monkeypatch.setattr(settings, "reader_url", "", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    c, h = _admin_client()
    try:
        rows = c.get("/api/me/bindings", headers=h).json()["bindings"]
        reader = next(row for row in rows if row["key"] == "reader")
        assert reader["configured"] is False
        assert reader["hints"]
        assert "READER_URL" in "\n".join(reader["hints"])
        assert all("http" not in hint for hint in reader["hints"])
    finally:
        c.__exit__(None, None, None)


def test_origin_rejects_userinfo_bad_ports_and_normalizes_host():
    """origin_of 是唯一严格入口：凭据/非法端口不放过，末尾点/IPv6 归一（P2-3）。"""
    from seven_deck.core.config import origin_of

    for bad in (
        "https://user:pass@book.example:7777",
        "https://user@book.example",
        "https://book.example:abc",
        "https://book.example:0",
        "https://book.example:65536",
        "https://book.example:80:90",
        "https:///reader",
        "ftp://book.example",
        "book.example/reader",
        "https://book example:7777",
        # urlsplit 会静默删除 \t/\r/\n；必须在解析前拒绝，不能拼成另一个域名。
        "https://book.example\t.evil.com",
        "https://book.example\n.evil.com",
        "https://book.example\r.evil.com",
        "https://book.example\x00.evil.com",
        "https://book.example\x7f.evil.com",
    ):
        assert origin_of(bad) == "", bad

    assert origin_of("https://BOOK.example.:7777/reader/") == "https://book.example:7777"
    assert origin_of("https://book.example:7777/reader") == "https://book.example:7777"
    assert origin_of("https://[2001:4860::8888]:7777/x") == "https://[2001:4860::8888]:7777"


def test_internal_detection_covers_legacy_ipv4_dots_and_public_ipv6():
    """`.internal.`/legacy IPv4 判内网；公网 IPv6 不误杀（P2-3）。"""
    from seven_deck.netutil import host_only, is_lan_host

    assert host_only("book.internal.:7777") == "book.internal"
    for host in (
        "book.internal.",
        "book.internal.:7777",
        "127.1",
        "0177.0.0.1",
        # Chromium 会把这些 legacy 写法按 inet_aton 解释成 127.0.0.1。
        "0x7f.1",
        "0x7f.0.0.1",
        "0x7f000001",
        "2130706433",
        "127.0.0.1.",
        "localhost.",
        "[::1]",
        "fd00::1",
        "100.73.100.77",
        # 数字形状但连 inet_aton 都不接受：fail-closed，不当作公网。
        "999.999.999.999",
    ):
        assert is_lan_host(host) is True, host
    for host in ("book.tinyseven.cc", "8.8.8.8", "2001:4860::8888", "[2001:4860::8888]"):
        assert is_lan_host(host) is False, host


def test_public_hosts_includes_explicit_book_origin_only(monkeypatch):
    """public_hosts 只收显式 raw；book 域纳入，内网取数地址绝不纳入（P3-4）。"""
    from seven_deck import netutil

    for name, value in {
        "deck_public": "https://deck.example:7777",
        "emby_public_raw": "",
        "abs_public_raw": "",
        "mp_public_raw": "",
        "qb_public_raw": "https://qb.example:7777",
        "reader_public_raw": "https://book.example:7777",
        "calibre_public_raw": "",
        "calibre_url": "http://calibre.internal:8083",
        "cw_url": "http://cw.internal:8083",
    }.items():
        monkeypatch.setattr(settings, name, value, raising=False)

    hosts = netutil.public_hosts()
    assert {"deck.example", "qb.example", "book.example"} <= hosts
    assert "calibre.internal" not in hosts
    assert "cw.internal" not in hosts

    # 派生属性回退内网也不能被当成公网（只认 raw）。
    monkeypatch.setattr(settings, "reader_public_raw", "", raising=False)
    monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)
    monkeypatch.setattr(settings, "calibre_public", "https://derived.example", raising=False)
    assert "derived.example" not in netutil.public_hosts()


def test_malformed_public_origin_has_no_links_and_no_credentials(monkeypatch):
    """userinfo/非法端口时账号中心、handoff、书架都不下发，hints 不回显值（P2-3）。"""
    from seven_deck import vault
    from seven_deck.services import bookshelf as bookshelf_svc

    monkeypatch.setattr(settings, "reader_url", "http://reader.internal:3310", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "http://calibre.internal:8083", raising=False)
    monkeypatch.setattr(settings, "cw_url", "", raising=False)
    monkeypatch.setattr(settings, "reader_public_raw", "https://user:pass@book.example:7777", raising=False)
    monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)

    c, h = _admin_client()
    try:
        uid = users.find_user("config-admin")["id"]
        vault.set_credential(uid, "calibre", "tinyseven", "pw", "sess")
        reader = next(
            row for row in c.get("/api/me/bindings", headers=h).json()["bindings"]
            if row["key"] == "reader"
        )
        assert reader["public_url"] == ""
        hints = "\n".join(reader["hints"])
        assert "地址形状不对" in hints
        assert "user" not in hints and "pass" not in hints

        handoff = c.post("/api/handoff/reader", json={"then": "/reader/"}, headers=h)
        assert handoff.status_code == 400, handoff.text
        assert handoff.json()["error"]["code"] == "not_configured"
        assert "user:pass" not in handoff.text

        assert settings.book_public_origin == ""
        assert bookshelf_svc._read_url("44") == ""
        assert bookshelf_svc._cover_url("44") == ""
    finally:
        c.__exit__(None, None, None)


def test_family_todo_uses_explicit_book_origin(monkeypatch):
    """family 的 CW 待办链接只拼显式公网；没有公网时为空并给 hint（P3-4）。"""
    import asyncio

    from seven_deck import family as family_svc

    async def fake_emby(admin_uid, username, password):
        return {"remote_uid": "emby-1", "token": "t", "server_id": ""}

    async def fake_abs(username, password):
        return {"remote_uid": "abs-1", "token": "t", "server_id": ""}

    async def fake_reader(username, password, cw_session):
        return {"remote_uid": username}

    monkeypatch.setattr(family_svc, "_emby_create", fake_emby)
    monkeypatch.setattr(family_svc, "_abs_create", fake_abs)
    monkeypatch.setattr(family_svc, "_reader_create", fake_reader)
    monkeypatch.setattr(settings, "reader_url", "http://reader.internal:3310", raising=False)

    monkeypatch.setattr(settings, "reader_public_raw", "https://book.example", raising=False)
    monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)
    out = asyncio.run(family_svc.provision("Public Todo", admin_uid="admin-uid"))
    assert out["todo"][0]["url"] == "https://book.example/admin/user"
    assert out["hint"] == ""

    monkeypatch.setattr(settings, "reader_public_raw", "", raising=False)
    monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)
    monkeypatch.setattr(settings, "calibre_url", "http://calibre.internal:8083", raising=False)
    out = asyncio.run(family_svc.provision("No Public Todo", admin_uid="admin-uid"))
    assert out["todo"][0]["url"] == ""
    assert "READER_PUBLIC_URL" in out["hint"]
    assert "calibre.internal" not in out["hint"]

    # 显式但指向内网/CGNAT 的 origin 同样不下发（评审 P3-1 残余）。
    monkeypatch.setattr(
        settings, "reader_public_raw", "http://192.168.9.9:7777", raising=False
    )
    monkeypatch.setattr(settings, "calibre_public_raw", "", raising=False)
    out = asyncio.run(family_svc.provision("Internal Book", admin_uid="admin-uid"))
    assert out.get("todo"), out
    assert out["todo"][0]["url"] == ""
    assert "内网" in out["hint"] or "CGNAT" in out["hint"]
    import json

    dumped = json.dumps(out, ensure_ascii=False)
    assert "192.168.9.9" not in dumped
