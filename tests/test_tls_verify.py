"""P0（decisions/0085）：TLS 默认校验、启动告警、自签显式开启、无 verify=False。"""

from __future__ import annotations

import asyncio
import datetime as _dt
import ipaddress
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from seven_deck.adapters.base import make_client
from seven_deck.config import ROOT, Settings, settings
from seven_deck.main import create_app


def _cert_files(tmp_path: Path) -> tuple[Path, Path]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(_dt.datetime.now(_dt.UTC) - _dt.timedelta(days=1))
        .not_valid_after(_dt.datetime.now(_dt.UTC) + _dt.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            ]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


class _OkHandler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D401 - 静音
        pass


def test_settings_default_secure(monkeypatch):
    monkeypatch.delenv("DECK_INSECURE", raising=False)
    # .env 里如果写了 DECK_INSECURE，也要以「未显式开启」为准
    monkeypatch.setattr("seven_deck.config.load_env", lambda *a, **k: None)
    assert Settings().insecure is False
    monkeypatch.setenv("DECK_INSECURE", "1")
    assert Settings().insecure is True


def test_startup_warning_only_when_insecure(monkeypatch, caplog):
    caplog.set_level("WARNING")
    monkeypatch.setattr(settings, "insecure", True)
    create_app(mcp_token="")
    assert any("证书校验已关闭" in r.message for r in caplog.records)

    caplog.clear()
    monkeypatch.setattr(settings, "insecure", False)
    create_app(mcp_token="")
    assert not any("证书校验已关闭" in r.message for r in caplog.records)


def test_env_example_defaults_to_secure():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "DECK_INSECURE=0" in text
    assert "DECK_INSECURE=1" not in text
    assert "DECK_COOKIE_SPLIT" in text and "DECK_DL_TTL_DAYS" in text


def test_no_hardcoded_tls_disable_in_source():
    """评审 M-1：不只扫 `verify=False`，任何等价的硬编码关校验都不许存在。"""
    needles = (
        "verify=False",
        "CERT_NONE",
        "check_hostname = False",
        "check_hostname=False",
        "_create_unverified_context",
    )
    offenders = []
    for path in (ROOT / "src" / "seven_deck").rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for needle in needles:
            if needle in text:
                offenders.append(f"{path.relative_to(ROOT)}: {needle}")
    assert offenders == []


def test_self_signed_upstream_fails_by_default_and_works_when_explicit(tmp_path, monkeypatch):
    cert_path, key_path = _cert_files(tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_path), str(key_path))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _OkHandler)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    url = f"https://127.0.0.1:{httpd.server_address[1]}/"

    async def _get() -> httpx.Response:
        async with make_client(settings, timeout=5.0) as client:
            return await client.get(url)

    try:
        monkeypatch.setattr(settings, "insecure", False)
        with pytest.raises(httpx.HTTPError):
            asyncio.run(_get())

        monkeypatch.setattr(settings, "insecure", True)
        r = asyncio.run(_get())
        assert r.status_code == 200 and r.text == "ok"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_summaries_public_fetch_does_not_follow_deck_insecure():
    """公网摘要不能被 DECK_INSECURE 关掉校验。"""
    text = (ROOT / "src" / "seven_deck" / "summaries.py").read_text(encoding="utf-8")
    assert "verify=settings.verify_tls" not in text


class _CwHandler(BaseHTTPRequestHandler):
    """最小 Calibre-Web 登录页：GET 给 csrf，POST 给 session。"""

    def do_GET(self):  # noqa: N802
        body = b'<input name="csrf_token" value="tok">'
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Set-Cookie", "csrf=1; Path=/")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        body = b"<html>ok</html>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Set-Cookie", "session=CWLOCAL; Path=/; Domain=tinyseven.cc")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # noqa: D401 - 静音
        pass


def test_cw_login_uses_verify_tls(tmp_path, monkeypatch):
    """评审 M-1：book_session._cw_login 也必须走 settings.verify_tls。"""
    from seven_deck import book_session

    cert_path, key_path = _cert_files(tmp_path)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert_path), str(key_path))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _CwHandler)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr(book_session, "CW_BASE", f"https://127.0.0.1:{httpd.server_address[1]}")
    try:
        monkeypatch.setattr(settings, "insecure", False)
        assert book_session._cw_login("cw", "pw") == ""      # 自签证书默认被拒

        monkeypatch.setattr(settings, "insecure", True)
        assert book_session._cw_login("cw", "pw") == "CWLOCAL"
    finally:
        httpd.shutdown()
        httpd.server_close()
