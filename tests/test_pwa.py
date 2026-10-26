"""PWA 契约（decisions/0025）：manifest、SW、图标、页面头部四件事各自到位。

这些全是「加到主屏」能不能成立的硬条件，改坏任何一条 iPhone 上就只剩网页。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from fastapi.testclient import TestClient

from seven_deck.main import create_app

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


def test_manifest_route_and_content():
    client = TestClient(create_app(mcp_token="t0k"))
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/manifest+json")
    # 不许被浏览器启发式缓存：manifest 改了要立刻生效
    assert r.headers["cache-control"] == "no-cache"

    m = json.loads(r.text)
    assert m["name"] == "Seven's Deck"
    assert m["display"] == "standalone"
    assert m["start_url"] == "/"
    assert m["scope"] == "/"
    # 缺省主题改版了（浅色杂志感）：manifest 的颜色要跟着页面的缺省底色走，
    # 否则「加到主屏」的启动图是深色、打开后跳到浅色，闪一下。
    assert m["theme_color"] == "#f2f4f6"
    assert m["background_color"] == "#f2f4f6"
    sizes = {icon["sizes"] for icon in m["icons"]}
    assert {"192x192", "512x512"} <= sizes
    purposes = {icon.get("purpose") for icon in m["icons"]}
    assert "maskable" in purposes  # Android 自适应图标


def test_sw_route_no_cache_and_conservative():
    client = TestClient(create_app(mcp_token="t0k"))
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-cache"

    body = r.text
    # SW 只许碰图标和 manifest；页面 / API 必须走网络（HTML 不缓存是硬规则）
    assert "'/manifest.webmanifest'" in body
    assert "startsWith('/icons/')" in body
    for path in ("/api/", "/login", "'/'"):
        assert path not in body.split("addEventListener('fetch'")[1], path


def test_icons_exist_and_are_png():
    for name, px in [
        ("icon-192.png", 192),
        ("icon-512.png", 512),
        ("icon-maskable-512.png", 512),
        ("apple-touch-icon.png", 180),
    ]:
        raw = (WEB / "icons" / name).read_bytes()
        assert raw[:8] == b"\x89PNG\r\n\x1a\n", name
        width = int.from_bytes(raw[16:20], "big")
        height = int.from_bytes(raw[20:24], "big")
        assert (width, height) == (px, px), name


def test_index_head_has_pwa_tags():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    head = html.split("<style>")[0]
    assert 'rel="manifest" href="/manifest.webmanifest"' in head
    assert 'name="theme-color"' in head
    assert 'apple-touch-icon' in head
    assert 'apple-mobile-web-app-capable' in head
    assert "viewport-fit=cover" in head
    # SW 注册在页面尾部
    assert "serviceWorker.register('/sw.js')" in html


def test_no_orphan_icon_reference():
    """manifest 里指的每个图标文件都真实存在。"""
    m = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    for icon in m["icons"]:
        src = icon["src"].lstrip("/")
        assert (ROOT / "web" / src).exists(), src


def test_sw_icons_match_manifest():
    """SW 预缓存清单 = manifest 里的图标 + manifest 自己，别漏也别多。"""
    sw = (WEB / "sw.js").read_text(encoding="utf-8")
    cached = set(re.findall(r"'(/[^']+)'", sw.split("ASSETS = [")[1].split("];")[0]))
    m = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    expected = {icon["src"] for icon in m["icons"]} | {"/manifest.webmanifest"}
    assert cached == expected
