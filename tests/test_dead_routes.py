# -*- coding: utf-8 -*-
"""遗留页与死文件（decisions/0083）。

`/settings_legacy` 是 2026-11-05 把设置并入 `/admin/users` 之后留下的壳，
`web/diet-report.html` 全仓库零引用——它之所以还能打开，只是因为 `StaticFiles`
把 `web/` 整个挂上去了。两者都删，并用测试钉住「不会有人顺手加回来」。
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from seven_deck.main import create_app

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"


def _client() -> TestClient:
    return TestClient(create_app(mcp_token=""))


def test_settings_legacy_is_gone():
    c = _client()
    assert c.get("/settings_legacy").status_code == 404
    # 旧链接的 302 仍要留着（页面里还有人存着 /settings 的书签）
    r = c.get("/settings", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/admin/users#me"


def test_settings_and_diet_report_pages_do_not_exist():
    assert not (WEB / "settings.html").exists()
    assert not (WEB / "diet-report.html").exists()


def test_no_source_still_references_the_removed_pages():
    """除测试自身外，代码/页面/配置里不该再有引用。"""
    pat = re.compile(r"settings_legacy|diet-report|settings\.html")
    hits: list[str] = []
    for path in list(ROOT.glob("src/**/*.py")) + list(WEB.glob("*.html")) + list(ROOT.glob("*.yaml")):
        text = path.read_text(encoding="utf-8", errors="ignore")
        if pat.search(text):
            hits.append(str(path.relative_to(ROOT)))
    assert not hits, f"还有地方引用已删的遗留页：{hits}"


def test_static_mount_no_longer_serves_the_dead_file():
    c = _client()
    assert c.get("/diet-report.html").status_code == 404
