# -*- coding: utf-8 -*-
"""前端工程化护栏（decisions/0084）：行数、无内联脚本/事件、无裸 fetch、相对 import。"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
JS = WEB / "js"


def _index() -> str:
    return (WEB / "index.html").read_text(encoding="utf-8")


def _js_sources() -> dict[str, str]:
    return {f.name: f.read_text(encoding="utf-8") for f in sorted(JS.glob("*.js"))}


def test_index_is_under_500_lines():
    assert len(_index().splitlines()) < 500


def test_every_module_is_under_400_lines():
    for name, src in _js_sources().items():
        assert len(src.splitlines()) < 400, f"{name} 超过 400 行"


def test_required_modules_exist():
    for name in ("api.js", "dom.js", "deck.js", "player.js", "admin.js", "boot.js"):
        assert (JS / name).exists(), name


def test_single_module_entry_and_no_inline_script():
    html = _index()
    assert html.count('<script type="module" src="/js/boot.js"></script>') == 1
    inline = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
    assert not [x.strip() for x in inline if x.strip()], "首页还有内联脚本"


def test_no_inline_event_attributes_or_pseudo_protocols():
    sources = _index() + "\n" + "\n".join(_js_sources().values())
    assert not re.search(r"\son(?:click|input|change|keydown|keyup|error|load|submit|focus|blur|mouse\w+|touch\w*)=", sources)
    for bad in ("setAttribute('onclick'", 'setAttribute("onclick"', "javascript:", "eval(", "new Function", "document.write"):
        assert bad not in sources, bad


def test_no_bare_fetch_outside_api():
    for name, src in _js_sources().items():
        if name == "api.js":
            continue
        assert not re.search(r"(?<![\w.])fetch\(", src), name


def test_deck_bootstrap_is_single_request():
    src = "\n".join(_js_sources().values())
    assert len(re.findall(r"api\([\"']/api/deck", src)) == 1
    assert "/api/now" not in _js_sources()["deck.js"]
    assert "/api/me" not in src
    assert "/api/sso-apps" not in _js_sources()["boot.js"]


def test_imports_are_relative_only():
    for name, src in _js_sources().items():
        for spec in re.findall(r"\bfrom\s+[\"']([^\"']+)[\"']", src):
            assert spec.startswith(("./", "../")), f"{name}: {spec}"


def test_every_data_action_has_a_handler():
    sources = _index() + "\n" + "\n".join(_js_sources().values())
    used = set(re.findall(r'data-action="([^"$]+)"', sources))
    used |= set(re.findall(r'setAttribute\("data-action",\s*"([^"]+)"\)', sources))
    handlers = set(re.findall(r'"([a-z]+:[a-z-]+)"\s*:', sources))
    assert not (used - handlers), f"没有处理器的 data-action：{sorted(used - handlers)}"


def test_css_is_external_and_covers_motion_preferences():
    html = _index()
    css = (WEB / "css" / "index.css").read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="/css/index.css">' in html
    assert "<style>" not in html
    assert "prefers-reduced-motion" in css


def test_no_node_or_bundler_leftovers():
    assert not (ROOT / "package.json").exists()
    assert not (ROOT / "node_modules").exists()
    assert not (ROOT / "package-lock.json").exists()
