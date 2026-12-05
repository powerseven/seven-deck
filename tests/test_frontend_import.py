# -*- coding: utf-8 -*-
"""Node 直接 import 所有非 boot 模块：import 时不许访问 DOM、不许创建 Audio。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "web" / "js"


def test_modules_import_without_dom_side_effects():
    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node")
    script = r"""
const js = process.env.DECK_JS_DIR;
let touched = 0;
globalThis.document = new Proxy({}, {
  get() { touched++; throw new Error('import touched document'); },
});
globalThis.window = new Proxy({}, {
  get() { touched++; throw new Error('import touched window'); },
});
for (const name of ['api','dom','deck','services','now','player','player-state','player-session','ask','autogo','markdown','admin','pages','bookmarks']) {
  await import(js + '/' + name + '.js');
}
const { getAudio } = await import(js + '/player-state.js');
const before = touched;
class FakeAudio { constructor(){ this.paused = true; this.currentTime = 0; } }
globalThis.Audio = FakeAudio;
const a = getAudio();
const b = getAudio();
console.log(JSON.stringify({ touched: before, lazy: a === b && a instanceof FakeAudio }));
"""
    out = subprocess.run(
        [node, "--experimental-default-type=module", "-e", script],
        capture_output=True, text=True, timeout=60,
        env={**__import__("os").environ, "DECK_JS_DIR": str(JS)},
    )
    assert out.returncode == 0, out.stderr or out.stdout
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data == {"touched": 0, "lazy": True}
