# -*- coding: utf-8 -*-
"""单文件前端的 DOM 结构不变量（decisions/0054、0055）。

`web/index.html` 是一整页手写 HTML + 内联 JS，没有构建链、没有框架、
也没有浏览器测试。这类页面最容易犯的错不是逻辑写错，而是**结构性的手误**：
两个元素用了同一个 `id`、改了名却漏掉一处 `getElementById`。
它们在页面上不报错，只是让某一块**静悄悄地不工作**。

真踩过一次：个人令牌面板与发布令牌面板都叫 `tokList` / `tokLabel`。
`getElementById` 只返回文档里第一个，于是发布令牌那一格永远渲染到
「我的账号」里那个**看不见的** div 上，`newTok()` 也永远从看不见的输入框
读备注——生成出来的发布令牌全都没有 label。两个面板在页面上都"正常打开"，
谁也不报错。

所以这里守几条纯静态的不变量，不需要浏览器：前两条是 id 的形状（0054），
后面几条是转义器与上下文要配对（0055）。
"""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

PAGE = Path(__file__).resolve().parent.parent / "web" / "index.html"


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _markup_ids(html: str) -> list[str]:
    """所有 `id="..."`（含 JS 模板串里写死的那些）。"""
    return re.findall(r'\sid="([^"]+)"', html)


def test_no_duplicate_ids():
    """同一个 id 出现两次 = 其中一块永远拿不到自己的元素。

    这条是上面那次事故的直接护栏：它不关心是哪两个元素撞了，
    撞了就该红。
    """
    dup = {k: v for k, v in Counter(_markup_ids(_page())).items() if v > 1}
    assert not dup, f"id 撞了（getElementById 只会拿到第一个）：{dup}"


def test_every_getelementbyid_target_exists():
    """JS 要取的每个 id 都真的在页面里。

    改名改漏一处就是这个形状：不报错，`getElementById` 返回 null，
    下一行 `.innerHTML` 抛 TypeError，那一块功能整个哑掉。
    """
    html = _page()
    ids = set(_markup_ids(html))
    targets = set(re.findall(r"""getElementById\(['"]([^'"]+)['"]\)""", html))
    targets |= set(re.findall(r"""querySelector\(['"]#([A-Za-z0-9_-]+)""", html))
    missing = sorted(t for t in targets if t not in ids)
    assert not missing, f"JS 在取页面上没有的 id：{missing}"


def test_token_panels_do_not_share_elements():
    """两个令牌面板各用各的元素，且各自指向自己那套接口。

    上面两条是通用的；这一条把**这次的语义**钉住——万一以后有人为了
    "统一命名"又把两边改回同一个 id，通用护栏会红，但红得看不出为什么；
    这条会说清楚是令牌面板撞了。
    """
    html = _page()

    def body(fn: str) -> str:
        m = re.search(rf"(async )?function {fn}\(\)\{{(.*?)\n\}}", html, re.S)
        assert m is not None, f"找不到函数 {fn}"
        return m.group(2)

    # 发布令牌（pub_，窄权限）：renderToks / newTok → /api/publish-tokens
    assert "pubTokList" in body("renderToks")
    assert "pubTokLabel" in body("newTok")
    assert "/api/publish-tokens" in body("newTok")

    # 个人令牌（deck_）：loadTokens / addToken → /api/tokens
    assert "myTokList" in body("loadTokens")
    assert "myTokLabel" in body("addToken")
    assert "/api/tokens" in body("addToken")

    # 交叉污染就是这次的 bug：发布令牌的函数不许碰个人令牌那套 id
    assert "myTokList" not in body("renderToks")
    assert "myTokLabel" not in body("newTok")
    assert "pubTokList" not in body("loadTokens")
    assert "pubTokLabel" not in body("addToken")


# ── 转义器要和上下文配对（decisions/0055，0054 留下的那一条）──────────────
#
# 页面里有两个不同的"输出位置"：
#
#   1. HTML 文本 / 双引号属性 —— `esc()` 管这里，它转 `& < > "`，够用；
#   2. **内联事件属性里的 JS 字符串参数** —— `onclick="delUser('${X}')"`。
#      这个位置要过两道解析：浏览器先把属性值里的 HTML 实体解码，
#      再把解出来的东西**当 JS 源码跑**。单引号在这里是 JS 串的边界，
#      而 `esc()` 根本不转单引号。
#
# 第 2 类位置一共 8 处（`grep "'\${esc("`），其中 `delUser('${esc(u.id)}',
# '${esc(u.name)}')` 的 `u.name` 是**人填的名字**，`users.add_user` 只校验
# 1-20 个字，单引号过得去。拿 Node 的 vm 真跑过一遍：把成员名设成
# `x');alert(1)//`（14 个字），属性解码后 JS 源是
# `delUser('u_abc','x');alert(1)//')` —— delUser 和 alert(1) 都执行了。
# 而且 CSP 拦不住它：整页是内联脚本，`script-src` 必须留 `'unsafe-inline'`。


def test_no_html_only_escaper_in_js_string_slot():
    """JS 串参数位上不许出现 `esc()`。

    `'${esc(` 这个形状只可能出现在内联事件属性里（HTML 文本位不会先写个
    单引号再插值），所以直接扫这个串就够了——它不关心是哪个函数、哪个字段，
    混用就红。
    """
    html = _page()
    hits = [
        (html[:m.start()].count("\n") + 1, m.group(0))
        for m in re.finditer(r"'\$\{esc\(", html)
    ]
    assert not hits, (
        "内联事件属性里用 esc() 喂 JS 串——单引号不被转义，能把串截断（decisions/0055）。"
        f"改用 jsq()：{hits}"
    )


def test_jsq_escapes_the_three_js_string_breakers():
    """jsq 要按 JS 串的规矩转义，最后再过一道 esc 处理属性层。

    能截断单引号 JS 串的只有三样：反斜杠、单引号、换行。
    顺序也有讲究——先 JS 转义再 `esc()`：反过来的话 `esc` 生成的
    `&quot;` 里的 `&` 会被 JS 那层的反斜杠规则再动一次。
    """
    html = _page()
    m = re.search(r"^const jsq = .*$", html, re.M)
    assert m is not None, "页面里没有 jsq（内联事件属性专用的 JS 串转义器）"
    src = m.group(0)
    assert "\\\\" in src, "jsq 没转义反斜杠：`a\\'` 这种名字能把转义吃掉"
    assert r"\'" in src, "jsq 没转义单引号：那正是这次的洞"
    assert r"\n" in src, "jsq 没处理换行：JS 单引号串里不许有裸换行（语法错）"
    assert src.startswith("const jsq = t => esc("), (
        "jsq 最后必须再过一道 esc：属性是双引号包的，值里的 `\"` 会把属性提前关掉，"
        "而裸 `&` 会让浏览器把后面的字面量当实体解"
    )


def test_esc_must_not_escape_single_quote():
    """别"顺手加固" esc 去转单引号——那会把 8 处内联事件属性全弄坏。

    看着像加固，其实两头不讨好：`&#39;` 在属性里会被 HTML **解回** `'`，
    JS 那层照样截断（洞没堵上）；而正常名字里的撇号会变成一个解不开的
    `&#39;` 实体，`onclick` 解析失败，按钮**点了没反应**且控制台无报错。
    JS 串位置的正解是 jsq，不是把 esc 改宽。
    """
    html = _page()
    m = re.search(r"^const esc = .*$", html, re.M)
    assert m is not None, "页面里没有 esc"
    assert "#39" not in m.group(0) and "\\'" not in m.group(0), (
        "esc 被改成转单引号了。它对 HTML 文本/双引号属性是对的，"
        "但对内联事件属性是错的（实体先被解回 '）。JS 串请用 jsq（decisions/0055）"
    )



def test_brief_sits_at_the_page_end():
    """今日简报收在页尾（0059）：服务与右栏之后、页脚之前。

    顶部只留问候；简报的大字、「今日简报」一行和需要留意的事都在页尾同一块里。
    守的是顺序，不锁具体标签——以后换 section 写法也不该红。
    """
    html = _page()
    split = html.index('class="split"')
    front = html.index('class="front"')
    foot = html.index('class="foot"')
    assert split < front < foot, "简报没在页尾：它得排在服务区之后、页脚之前"
    brief = html[front:foot]
    for marker in ('id="lead"', 'class="kicker">今日简报', 'id="blist"'):
        assert marker in brief, f"页尾的简报块里缺 {marker}"
    head = html[:html.index('class="intent"')]
    assert 'id="lead"' not in head and 'id="blist"' not in head, "报头下面不该再留简报"


def test_homepage_no_longer_shows_the_data_source_panel():
    """数据源面板撤出首页（0060）：在线数与异常已经在报头健康点和简报里。

    只删渲染、留下 `#sources` 的壳，会得到一个永远空着的标题；只删壳、
    留下 `getElementById('sources').innerHTML`，渲染会当场抛 TypeError。
    所以两边都得没有。
    """
    html = _page()
    assert 'id="sources"' not in html
    assert ">数据源<" not in html
    assert "getElementById('sources')" not in html
