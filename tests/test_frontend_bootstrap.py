# -*- coding: utf-8 -*-
"""首屏 bootstrap（decisions/0084）：Node 跑 boot.init()，只允许一次 /api/deck。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "web" / "js"


def test_boot_makes_exactly_one_deck_request():
    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node")

    script = r"""
const calls = [];
function el(id) {
  const e = {
    id, hidden: false, value: '', checked: false, dataset: {}, style: {}, children: [],
    _html: '', _text: '', options: [],
    classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
    set innerHTML(v){ this._html = v; }, get innerHTML(){ return this._html; },
    set textContent(v){ this._text = v; }, get textContent(){ return this._text; },
    setAttribute(){}, getAttribute(){ return null; }, hasAttribute(){ return false; },
    addEventListener(){}, appendChild(c){ this.children.push(c); }, removeChild(){},
    querySelector(){ return null; }, querySelectorAll(){ return []; },
    closest(){ return null; }, focus(){}, remove(){}, scrollIntoView(){},
  };
  return e;
}
const store = {};
globalThis.document = {
  getElementById(id){ return store[id] || (store[id] = el(id)); },
  querySelector(){ return null; },
  querySelectorAll(){ return []; },
  addEventListener(){}, createElement(t){ return el(t); },
  documentElement: { dataset: {} },
  body: { style: {}, classList: { add(){}, remove(){} } },
  hidden: false,
};
globalThis.window = {
  location: { href: '', hostname: 'x', origin: 'https://x', pathname: '/', search: '', hash: '' },
  open(){}, addEventListener(){}, requestIdleCallback: undefined,
};
globalThis.location = globalThis.window.location;
globalThis.localStorage = { getItem(){ return null; }, setItem(){} };
globalThis.sessionStorage = { getItem(){ return null; }, setItem(){} };
Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true });
class FakeAudio {
  constructor(){ this.paused = true; this.currentTime = 0; this.currentSrc = ''; }
  addEventListener(){} load(){} play(){ return Promise.resolve(); } pause(){} removeAttribute(){}
}
globalThis.Audio = FakeAudio;
globalThis.fetch = async (url) => {
  const u = String(url);
  calls.push(u);
  let body = {};
  if (u.includes('/api/deck')) {
    body = {
      brief: { lead: '今天有 3 件事', generated_at: '2026-11-29T10:00:00', headline: 'h', items: [] },
      services: [], now: [], agents: [], my_links: [], meta: { cached: false },
      user: { name: 'kiwi', role: 'admin', vault: {} }, visibility: {},
    };
  }
  return { ok: true, status: 200, headers: { get(){ return ''; } }, json: async () => body };
};
await import(process.env.BOOT_JS);
await new Promise((r) => setTimeout(r, 120));
const out = {
  deck: calls.filter((u) => u.includes('/api/deck')).length,
  now: calls.filter((u) => u.includes('/api/now')).length,
  me: calls.filter((u) => u.includes('/api/me')).length,
  sso: calls.filter((u) => u.includes('/api/sso-apps')).length,
  lead: document.getElementById('lead').textContent,
};
console.log(JSON.stringify(out));
process.exit(0);
"""
    out = subprocess.run(
        [node, "--experimental-default-type=module", "-e", script],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "BOOT_JS": str(JS / "boot.js")},
    )
    assert out.returncode == 0, out.stderr or out.stdout
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["deck"] == 1, data
    assert data["now"] == 0, data
    assert data["me"] == 0, data
    assert data["sso"] == 0, data
    assert data["lead"] == "今天有 3 件事", data
