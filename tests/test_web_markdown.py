# -*- coding: utf-8 -*-
"""聊天回复的富文本渲染（decisions/0022）。

前端是单文件、无构建链，渲染器只能靠静态检查守着：
- 回复必须走 mdToHtml，而不是 textContent；
- 渲染器必须存在且先做实体转义（mdEsc 在 mdInline 之前）；
- 样式里得有表格 / 图片 / 代码块的块级样式。
"""

from __future__ import annotations

from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "web" / "index.html"


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def test_bot_reply_uses_markdown_renderer():
    html = _page()
    assert "function mdToHtml(src)" in html
    # 机器人消息走 innerHTML + mdToHtml；用户消息仍是 textContent
    assert "div.innerHTML = mdToHtml(text)" in html
    assert "div.textContent = text;" in html


def test_renderer_escapes_before_building_tags():
    html = _page()
    assert "function mdEsc(s)" in html
    # 先转义再拼标签：mdInline 的入参一律来自 mdEsc
    assert "mdInline(mdEsc(" in html
    # 链接白名单：只放行 http(s)、mailto、站内绝对路径
    assert r"/^(https?:\/\/|mailto:|\/)/i.test(u)" in html


def test_markdown_block_styles_present():
    html = _page()
    for rule in (".msg.md table", ".msg.md img", ".msg.md pre", ".msg.md blockquote"):
        assert rule in html
