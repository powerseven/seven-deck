# -*- coding: utf-8 -*-
"""音乐页（web/music.html）的静态不变量（decisions/0054、0079）。

没有浏览器测试，这里守最容易静默坏掉的结构：id 撞车/引用不存在的元素、
年份控件与曲目视图被误删、页面又回到内联事件里用 esc() 拼 JS 串。
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "web" / "music.html"


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _markup_ids(html: str) -> list[str]:
    return re.findall(r'\sid="([^"]+)"', html)


def test_no_duplicate_ids():
    dup = {key: value for key, value in Counter(_markup_ids(_page())).items() if value > 1}
    assert not dup, f"id 撞了（getElementById 只会拿到第一个）：{dup}"


def test_every_dom_lookup_target_exists():
    html = _page()
    ids = set(_markup_ids(html))
    targets = set(re.findall(r"""getElementById\(['"]([^'"]+)['"]\)""", html))
    targets |= set(re.findall(r"""querySelector\(['"]#([A-Za-z0-9_-]+)""", html))
    targets |= set(re.findall(r"""\$\('([A-Za-z0-9_-]+)'\)""", html))
    missing = sorted(target for target in targets if target not in ids)
    assert not missing, f"JS 在取页面上没有的 id：{missing}"


def test_all_views_exist():
    html = _page()
    views = ["home", "albums", "tracks", "artists", "album", "search",
             "playlist", "favorites", "recent"]
    for view in views:
        assert f'id="view-{view}"' in html, f"缺少视图 view-{view}"


def test_year_filter_and_track_view_are_wired():
    html = _page()
    for marker in ('id="yearBar"', 'id="yearSel"', 'id="view-tracks"',
                   'id="trackList"', 'id="trackMoreBtn"', 'id="tracksCount"'):
        assert marker in html, f"缺少年份筛选/曲目视图节点：{marker}"
    for api in ("/api/music/years", "/api/music/tracks"):
        assert api in html, f"前端没有接 {api}"
    assert "year=${encodeURIComponent(yearValue())}" in html, "曲目/专辑请求必须带年份"
    assert "未标注" in html


def test_no_html_only_escaper_in_inline_event_js_slots():
    html = _page()
    assert "const jsq=" in html, "内联事件属性缺少 jsq 转义器（decisions/0055）"
    hits = [
        (html[: match.start()].count("\n") + 1, match.group(0))
        for match in re.finditer(r"""onclick="[^"]*'\$\{esc\(""", html)
    ]
    assert not hits, f"内联事件属性里用 esc() 喂 JS 串（0055），改用 jsq：{hits}"
