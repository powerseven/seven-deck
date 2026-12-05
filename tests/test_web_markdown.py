# -*- coding: utf-8 -*-
"""聊天回复的富文本渲染（decisions/0022）。

前端是单文件、无构建链，渲染器只能靠静态检查守着：
- 回复必须走 mdToHtml，而不是 textContent；
- 渲染器必须存在且先做实体转义（mdEsc 在 mdInline 之前）；
- 样式里得有表格 / 图片 / 代码块的块级样式。
"""

from __future__ import annotations

from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
JS = WEB / "js"
CSS = WEB / "css" / "index.css"


def _page() -> str:
    return "\n".join(
        [*(f.read_text(encoding="utf-8") for f in sorted(JS.glob("*.js"))), CSS.read_text(encoding="utf-8")]
    )


def _js(name: str) -> str:
    return (JS / name).read_text(encoding="utf-8")


def test_bot_reply_uses_markdown_renderer():
    assert "function mdToHtml(src)" in _js("markdown.js")
    # 机器人消息走 innerHTML + mdToHtml；用户消息仍是 textContent
    ask = _js("ask.js")
    assert "div.innerHTML = mdToHtml(text)" in ask
    assert "div.textContent = text;" in ask


def test_renderer_escapes_before_building_tags():
    md = _js("markdown.js")
    assert "function mdEsc(s)" in md
    # 先转义再拼标签：mdInline 的入参一律来自 mdEsc
    assert "mdInline(mdEsc(" in md
    # 链接白名单：只放行 http(s)、mailto、站内绝对路径
    assert r"/^(https?:\/\/|mailto:|\/)/i.test(u)" in md


def test_markdown_block_styles_present():
    html = _page()
    for rule in (".msg.md table", ".msg.md img", ".msg.md pre", ".msg.md blockquote"):
        assert rule in html
