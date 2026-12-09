# -*- coding: utf-8 -*-
"""书架前端专项：独立模块、转义、空态/错误态与 390px 两列。

这些不是通用 DOM 护栏的重复：通用测试只保证 id 不撞、没有内联事件；
这里真跑 `web/js/shelf.js` 的渲染路径，锁住「恶意备注/书名只显示文本」和
「空/错时不白屏」两条需求验收点。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "web" / "js"
PAGE = ROOT / "web" / "index.html"
CSS = ROOT / "web" / "css" / "index.css"


def _node(script: str, **env: str) -> dict:
    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node")
    out = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "JS_DIR": str(JS), **env},
    )
    assert out.returncode == 0, out.stderr or out.stdout
    return json.loads(out.stdout.strip().splitlines()[-1])


_DOM_STUB = r"""
const nodes = {};
function node(id) {
  return {
    id, hidden: false, value: 0, textContent: '', innerHTML: '', dataset: {}, style: {},
    classList: { _on: false, add(){ this._on = true; }, remove(){ this._on = false; },
      toggle(){}, contains(){ return this._on; } },
    addEventListener(){}, appendChild(){}, removeChild(){}, remove(){},
    querySelector(){ return null; }, querySelectorAll(){ return []; },
    closest(){ return null; }, focus(){}, setAttribute(){}, getAttribute(){ return null; },
    hasAttribute(){ return false; }, scrollIntoView(){},
  };
}
globalThis.document = {
  getElementById(id){ return nodes[id] || (nodes[id] = node(id)); },
  querySelector(){ return null; },
  querySelectorAll(){ return []; },
  addEventListener(){}, createElement(t){ return node(t); },
  documentElement: { dataset: {} },
  body: { style: {}, classList: { add(){}, remove(){} } },
};
globalThis.location = {
  origin: 'https://deck.test', pathname: '/', search: '', hash: '', href: '',
};
globalThis.window = { location: globalThis.location, open(){}, addEventListener(){} };
globalThis.localStorage = { getItem(){ return null; }, setItem(){} };
globalThis.sessionStorage = { getItem(){ return null; }, setItem(){} };
"""

_RESP = r"""
function ok(body, status = 200) {
  return { ok: status >= 200 && status < 300, status,
    headers: { get(k){ return String(k).toLowerCase() === 'content-type' ? 'application/json' : (k === 'X-Request-Id' ? 'rid-1234567890' : ''); } },
    json: async () => body };
}
"""

_RENDER = _DOM_STUB + _RESP + r"""
const mode = process.env.MODE;
const payload = JSON.parse(process.env.PAYLOAD);
let calls = 0;
globalThis.fetch = async (url) => {
  if (String(url) !== '/api/bookshelf') throw new Error('unexpected fetch ' + url);
  calls += 1;
  if (mode === 'error') return ok({ error: { code: 'failed', message: 'boom' } }, 500);
  return ok(payload);
};
const shelf = await import('file://' + process.env.JS_DIR + '/shelf.js');
await shelf.load();
console.log(JSON.stringify({
  calls,
  html: document.getElementById('shelfbody').innerHTML,
  note: document.getElementById('shelf-note').textContent,
}));
process.exit(0);
"""


def _render(mode: str, payload: dict) -> dict:
    return _node(_RENDER, MODE=mode, PAYLOAD=json.dumps(payload, ensure_ascii=False))


def test_shelf_renders_malicious_book_fields_as_text_only():
    payload = {
        "items": [{
            "catalog_id": 'calibre:book:1" onmouseover="alert(1)',
            "title": "<img src=x onerror=alert(1)>",
            "author": '"><script>alert(2)</script>',
            "year": 2008,
            "status": "in_progress",
            "progress_percent": 42,
            "progress_text": "</span><img src=x onerror=alert(3)>",
            "note": "<img src=x onerror=alert(4)>",
            "availability": "active",
            "reader_ready": True,
            "reader_then": "/reader/",
            "cover_url": 'https://book.example/c.png" onerror="alert(5)',
        }],
    }
    data = _render("xss", payload)
    html = data["html"]
    assert data["calls"] == 1
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "&lt;script&gt;alert(2)&lt;/script&gt;" in html
    assert "<img src=x" not in html
    assert "<script>alert(2)" not in html
    assert 'onerror="alert' not in html
    # 恶意字段没有多造出 <img>；唯一那张是封面。
    assert html.count("<img ") == 1
    assert 'data-id="calibre:book:1&quot; onmouseover=&quot;alert(1)"' in html
    assert "&lt;/span&gt;&lt;img src=x onerror=alert(3)&gt;" in html
    assert "&lt;img src=x onerror=alert(4)&gt;" in html


def test_shelf_empty_state_offers_add_book():
    data = _render("empty", {"items": []})
    assert data["calls"] == 1
    assert "书架还是空的" in data["html"]
    assert 'data-action="shelf:pick"' in data["html"]
    assert data["note"] == "还没有书"


def test_shelf_error_state_offers_retry_without_raw_error_text():
    data = _render("error", {})
    assert data["calls"] == 1
    assert "书架暂时取不到" in data["html"]
    assert 'data-action="shelf:retry"' in data["html"]
    assert data["note"] == "取不到"
    assert "boom" not in data["html"] and "boom" not in data["note"]


def test_shelf_module_is_independent_and_escapes_dynamic_fields():
    page = PAGE.read_text(encoding="utf-8")
    boot = (JS / "boot.js").read_text(encoding="utf-8")
    shelf = (JS / "shelf.js").read_text(encoding="utf-8")
    assert 'id="mod-shelf"' in page
    assert page.index('id="mod-shelf"') < page.index('id="svcblock"')
    for node_id in ("shelfbody", "shelf-note", "shelfPickOv", "shelfEditOv"):
        assert f'id="{node_id}"' in page
    assert 'import * as shelf from "./shelf.js"' in boot
    assert "shelf.load()" in boot
    for expr in (
        "esc(it.title)", "esc(it.author || \"\")", "esc(it.year)",
        "esc(it.cover_url)", "esc(it.catalog_id)", "esc(it.progress_text)",
        "esc(it.note)",
    ):
        assert expr in shelf, expr


def test_shelf_mobile_grid_is_two_shrinkable_columns():
    css = CSS.read_text(encoding="utf-8")
    assert "@media(max-width:680px)" in css
    mobile = css.split("@media(max-width:680px)", 1)[1].split(
        "@media (prefers-reduced-motion", 1
    )[0]
    match = re.search(r"\.shelf-grid\{([^}]*)\}", mobile)
    assert match is not None, "390px 区块里没有 .shelf-grid 规则"
    rule = match.group(1)
    assert "repeat(2,minmax(0,1fr))" in rule
    assert "gap:8px" in rule
