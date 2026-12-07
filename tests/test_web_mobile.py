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

WEB = Path(__file__).resolve().parent.parent / "web"
PAGE = WEB / "index.html"
CSS = WEB / "css" / "index.css"
JS = WEB / "js"


def _page() -> str:
    return CSS.read_text(encoding="utf-8")


def _js(name: str) -> str:
    return (JS / name).read_text(encoding="utf-8")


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

    0062 之后服务与外网收藏在手机上都是三列，但每一列同样要写
    `minmax(0,1fr)`；我的页面（`.svcgrid.stack`）仍是单列。
    """
    css = _page()
    mobile = _mobile_block()
    assert "minmax(0,1fr)" in _rule(css, ".svcgrid.stack")
    for sel in (".nowbar", ".u-grid"):
        assert "minmax(0,1fr)" in _rule(mobile, sel), sel
    for sel in ("#groups .svcgrid", "#extbody"):
        assert "repeat(3,minmax(0,1fr))" in _rule(mobile, sel), sel
    wide = css.split("@media(max-width:980px)", 1)[1].split("@media(max-width:680px)", 1)[0]
    for sel in (".split", ".front"):
        assert "minmax(0,1fr)" in _rule(wide, sel), sel


def test_mobile_services_and_bookmarks_go_three_up():
    """服务与外网收藏在手机上一行三个（0062）。

    横排的图标 + 名字塞不进三分之一宽，改成竖排小格：图标在上、名字最多两行、
    说明不显示。收藏的编辑/删除钮必须还在，与图标同排靠右并缩到 26px。
    """
    # 2026-11-29：选择器改成活节点 #extbody。原来断言的是 #ext——那个壳 11-05
    # 就删了，于是**测试绿、规则从未生效**，0062 的三列版式在线上一直没落地（0083）。
    mobile = _mobile_block()
    for sel in ("#groups .svcgrid", "#extbody"):
        grid = _rule(mobile, sel)
        assert "repeat(3,minmax(0,1fr))" in grid and "gap:0 10px" in grid, sel
    assert "flex-direction:column" in _rule(mobile, "#groups .sc")
    assert "flex-direction:column" in _rule(mobile, "#extbody .sc")
    assert "display:none" in _rule(mobile, "#extbody .ds")
    act = _rule(mobile, "#extbody .bm-act")
    assert "top:8px" in act and "width:26px" in act


def test_player_bar_toggles_the_body_class_it_is_styled_by():
    """`body.rb-on` 的留白只有在 rbOpen/rbClose 加/去 class 时才生效。"""
    html = _js("player.js")
    assert 'document.body.classList.add("rb-on")' in html or "document.body.classList.add('rb-on')" in html
    assert 'document.body.classList.remove("rb-on")' in html or "document.body.classList.remove('rb-on')" in html


def test_shelf_header_wraps_on_mobile():
    """书架标题栏的两个按钮在 375px 不能把页面撑宽（P2-1）。"""
    mobile = _mobile_block()
    sh = _rule(mobile, "#mod-shelf .sh")
    assert "flex-wrap:wrap" in sh
    acts = _rule(mobile, "#mod-shelf .acts")
    assert "flex:1 1 100%" in acts
    assert "flex-wrap:wrap" in acts
    assert "margin-left:0" in acts
