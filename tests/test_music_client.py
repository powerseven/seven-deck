# -*- coding: utf-8 -*-
"""音乐页异步竞态的行为测试（decisions/0079 / D2）。

仓库没有 Node 构建链，但测试环境有 node 时，用最小 DOM stub 直接跑
`web/music.html` 里的真实内联脚本，验证「旧视图响应后返回不能把页面拽回去」。
没有 node 的环境跳过，不假装通过。
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HARNESS = Path(__file__).resolve().parent / "music_view_race.js"


@pytest.mark.skipif(shutil.which("node") is None, reason="需要 Node 跑前端内联脚本行为测试")
def test_music_page_async_view_and_year_bar_behavior():
    proc = subprocess.run(
        [shutil.which("node"), str(HARNESS), str(ROOT / "web" / "music.html")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert proc.returncode == 0, output
    assert "ok: stale view response dropped" in proc.stdout, output
    assert "ok: year bar visible after artist -> albums navigation" in proc.stdout, output
    assert "ok: year change requests carry selected year" in proc.stdout, output
    assert "ok: load-more failure keeps retry button" in proc.stdout, output
