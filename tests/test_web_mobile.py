# -*- coding: utf-8 -*-
"""窄屏（≤680px）版式的几条规矩（decisions/0058）。

真踩过：360 宽的手机上整页是 414px 宽，得左右拉。根因是问句框那一行
「星标 + 输入 + 问谁 + 清空 + 发送」横着放不下，而输入框是 flex 子项，
`min-width` 默认 `auto` 不让缩，于是把整个文档撑开。

这类错误在本机用桌面浏览器看不出来：headless Chrome 的窗口最小 500 CSS px，
拖到 400 实际还是 500。这里只能守静态规矩（换行、可收缩、窄屏断开），
"看起来对不对"靠 decisions/0058 里记的那次 iframe 测量与截图。
"""

from __future__ import annotations

import re
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "web" / "index.html"


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _rule(css: str, selector: str) -> str:
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert m, f"找不到规则：{selector}"
    return m.group(1)


def _mobile_block() -> str:
    css = _page()
    assert "@media(max-width:680px)" in css
    return css.split("@media(max-width:680px)", 1)[1].split("@media (prefers-reduced-motion", 1)[0]


def test_ask_row_wraps_and_its_input_can_shrink():
    """问句框允许换行，输入框允许缩到 0（否则 300px 的盒子被 384px 的内容撑开）。"""
    css = _page()
    assert "flex-wrap:wrap" in _rule(css, ".irow")
    assert "min-width:0" in _rule(css, ".irow input")


def test_mobile_player_and_modal_rules_stay():
    """播放条两行、面板悬在条子上方、页脚留白、弹层竖排——少一条窄屏就退化。"""
    mobile = _mobile_block()
    mid = _rule(mobile, ".rbar .rb-mid")
    assert "order:-1" in mid and "flex:1 1 100%" in mid and "min-width:0" in mid
    assert "margin-right:auto" in _rule(mobile, ".rbar .rb-ctl")
    assert "calc(148px" in _rule(mobile, ".rb-q,.rb-lyr")
    assert "calc(200px" in _rule(mobile, "body.rb-on .wrap")
    assert "grid-template-columns:minmax(0,1fr)" in _rule(mobile, ".u-grid")
    assert "flex-wrap:wrap" in _rule(mobile, ".pal-h")


def test_single_column_grids_allow_the_track_to_shrink():
    """`1fr` 的下限是 min-content：真站的长标题把「正在进行的」轨道顶到 500px
    （比 390 的手机还宽）。单列网格一律写 `minmax(0,1fr)`，轨道才跟着容器缩。

    0060 之后 `.svcgrid` 在手机上是两列，但每一列同样要写 `minmax(0,1fr)`；
    外网收藏 / 我的页面（`.svcgrid.stack`）仍是单列。
    """
    css = _page()
    mobile = _mobile_block()
    assert "minmax(0,1fr)" in _rule(css, ".svcgrid.stack")
    for sel in (".nowbar", ".u-grid"):
        assert "minmax(0,1fr)" in _rule(mobile, sel), sel
    assert "repeat(2,minmax(0,1fr))" in _rule(mobile, ".svcgrid")
    wide = css.split("@media(max-width:980px)", 1)[1].split("@media(max-width:680px)", 1)[0]
    for sel in (".split", ".front"):
        assert "minmax(0,1fr)" in _rule(wide, sel), sel


def test_mobile_services_go_two_up():
    """手机上的服务一行两个（0060）：一行一个太费纵向空间。

    只压缩 #groups 里的服务行；右栏的外网收藏 / 我的页面有编辑钮和摘要，
    继续单列。
    """
    mobile = _mobile_block()
    grid = _rule(mobile, ".svcgrid")
    assert "repeat(2,minmax(0,1fr))" in grid and "gap:0 16px" in grid
    assert "padding:8px 0" in _rule(mobile, "#groups .sc")
    assert "width:24px" in _rule(mobile, "#groups .sc .lg")


def test_player_bar_toggles_the_body_class_it_is_styled_by():
    """`body.rb-on` 的留白只有在 rbOpen/rbClose 加/去 class 时才生效。"""
    html = _page()
    assert "document.body.classList.add('rb-on')" in html
    assert "document.body.classList.remove('rb-on')" in html
