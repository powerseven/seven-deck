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
    assert m["name"] == "七小站"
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
    """`/sw.js` 是「自毁版」：不预缓存、不拦请求，只负责卸载（0025 勘误 / 0083）。

    原来这条断言的是「预缓存图标 + manifest、页面不缓存」。11-05 之后 SW 改成
    自毁版（历史 SW 反而让用户卡在旧页面），断言跟着改，但**粒度不降**：
    「不注册 / 不缓存 / 会自我注销」三件事都要钉住。
    """
    client = TestClient(create_app(mcp_token="t0k"))
    r = client.get("/sw.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    # 更严比更松好：no-store 也满足「不许被启发式缓存」，所以用包含而不是全等
    assert "no-cache" in r.headers["cache-control"]

    body = r.text
    assert "ASSETS = [" not in body, "自毁版 SW 不该再预缓存清单"
    assert "skipWaiting" in body
    assert "caches.delete" in body and "unregister" in body
    # 不拦请求：fetch 监听器存在但什么都不做
    assert "addEventListener('fetch'" in body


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
    head = html.split("</head>")[0]
    boot = (WEB / "js" / "boot.js").read_text(encoding="utf-8")
    assert 'rel="manifest" href="/manifest.webmanifest"' in head
    assert 'name="theme-color"' in head
    assert 'apple-touch-icon' in head
    assert 'apple-mobile-web-app-capable' in head
    assert "viewport-fit=cover" in head
    # 2026-11-05：页面不再注册 SW，改为注销历史 SW + 清 cache（0025 勘误 / 0083）。
    # 「不注册」本身是契约，别让旧的 register 悄悄回来——那会让用户重新卡在旧页面。
    combined = html + "\n" + "\n".join(f.read_text(encoding="utf-8") for f in (WEB / "js").glob("*.js"))
    assert "serviceWorker.register('/sw.js')" not in combined
    assert "getRegistrations" in boot
    assert "unregister" in boot


def test_no_orphan_icon_reference():
    """manifest 里指的每个图标文件都真实存在。"""
    m = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    for icon in m["icons"]:
        src = icon["src"].lstrip("/")
        assert (ROOT / "web" / src).exists(), src


def test_sw_is_self_destructing_and_manifest_icons_all_exist():
    """自毁版 SW 不再有预缓存清单；manifest 指的图标仍必须一个个真实存在。

    原来这条比对「SW 预缓存清单 == manifest 图标」。清单没了，比对对象换成
    「manifest 图标 vs 磁盘文件」——防的还是「manifest 指了一张不存在的图」。
    """
    sw = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "ASSETS" not in sw

    m = json.loads((WEB / "manifest.webmanifest").read_text(encoding="utf-8"))
    for icon in m["icons"]:
        assert (WEB / icon["src"].lstrip("/")).exists(), icon["src"]
