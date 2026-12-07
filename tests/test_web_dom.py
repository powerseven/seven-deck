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

import pytest

WEB = Path(__file__).resolve().parent.parent / "web"
PAGE = WEB / "index.html"
JS = WEB / "js"
CSS = WEB / "css" / "index.css"


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _js(name: str) -> str:
    return (JS / name).read_text(encoding="utf-8")


def _sources() -> str:
    """HTML + 全部模块 + CSS：模板搬进 JS 后，纯静态扫描要覆盖两边。"""
    parts = [_page(), CSS.read_text(encoding="utf-8")]
    for f in sorted(JS.glob("*.js")):
        parts.append(f.read_text(encoding="utf-8"))
    return "\n".join(parts)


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
    sources = _sources()
    ids = set(_markup_ids(html))
    targets = set(re.findall(r"""getElementById\(['"]([^'"]+)['"]\)""", sources))
    targets |= set(re.findall(r"""querySelector\(['"]#([A-Za-z0-9_-]+)""", sources))
    missing = sorted(t for t in targets if t not in ids)
    assert not missing, f"JS 在取页面上没有的 id：{missing}"


def test_token_panels_do_not_share_elements():
    """令牌面板各用各的元素，且各自指向自己那套接口。

    上面两条是通用的；这一条把**这次的语义**钉住——万一以后有人为了
    "统一命名"又把两边改回同一个 id，通用护栏会红，但红得看不出为什么；
    这条会说清楚是令牌面板撞了。

    2026-11-29：个人令牌（`myTok*`）的页面面板已随 11-05 改版整体下线，
    `/api/tokens` 接口仍在（decisions/0030）。所以护栏改成
    「发布令牌面板必须在；个人令牌面板若重新上线，则不许与它交叉」，
    而不是把这条测试删掉——删掉就没人拦下一次撞名了。
    """
    html = _js("pages.js")

    def body(fn: str) -> str:
        m = re.search(rf"(?:export )?(async )?function {fn}\(\)\s*\{{(.*?)\n\}}", html, re.S)
        assert m is not None, f"找不到函数 {fn}"
        return m.group(2)

    # 发布令牌（pub_，窄权限）：renderToks / newTok → /api/publish-tokens
    assert "pubTokList" in body("renderToks"), "发布令牌面板被删了？0030/0049 仍要它"
    assert "pubTokLabel" in body("newTok")
    assert "/api/publish-tokens" in body("newTok")

    # 个人令牌面板若还在，就必须各用各的 id；不在也要说清楚是「有意下线」
    my_panel = "myTokList" in html
    if my_panel:
        assert "myTokList" in body("loadTokens")
        assert "myTokLabel" in body("addToken")
        assert "/api/tokens" in body("addToken")
        assert "myTokList" not in body("renderToks")
        assert "myTokLabel" not in body("newTok")
        assert "pubTokList" not in body("loadTokens")
        assert "pubTokLabel" not in body("addToken")


def test_personal_token_ui_offline_but_api_kept():
    """个人令牌的页面 UI 已下线（11-05），但 `/api/tokens` 接口不许跟着消失。

    decisions/0030 的接口面是脚本与 MCP 客户端的入口，页面撤掉不等于能力撤掉。
    这条是上一条的配套：别用「删面板」顺手把接口也删了。
    """
    html = _sources()
    assert "loadTokens(" not in html or "id=myTok" in html.replace("'", '"'), (
        "页面上还有 loadTokens 的调用点，却没有对应的面板节点"
    )
    routes = (PAGE.parent.parent / "src" / "seven_deck" / "api" / "auth.py").read_text(encoding="utf-8")
    assert '@router.post("/api/tokens"' in routes
    assert '@router.get("/api/tokens"' in routes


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
    html = _sources()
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
    html = _js("dom.js")
    m = re.search(r"^(?:export )?const jsq = .*$", html, re.M)
    assert m is not None, "页面里没有 jsq（内联事件属性专用的 JS 串转义器）"
    src = m.group(0)
    assert "\\\\" in src, "jsq 没转义反斜杠：`a\\'` 这种名字能把转义吃掉"
    assert r"\'" in src, "jsq 没转义单引号：那正是这次的洞"
    assert r"\n" in src, "jsq 没处理换行：JS 单引号串里不许有裸换行（语法错）"
    assert "=> esc(" in src, (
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
    html = _js("dom.js")
    m = re.search(r"^(?:export )?const esc = .*$", html, re.M)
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
    # 锚点从 `.split` 换成现存的三个真节点：服务区（#svcblock）→ 简报（.front）→ 页脚
    svc = html.index('id="svcblock"')
    front = html.index('class="front"')
    foot = html.index('class="foot"')
    assert svc < front < foot, "简报没在页尾：它得排在服务区之后、页脚之前"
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

# ── 2026-11-29：这几条是 0083 修掉的真破损，别再漏回去 ──────────────────


def test_html_tags_balance():
    """整页标签必须配平。

    `</div>` 多一个时浏览器会容错，但被多吞的那层里的节点会从 `getElementById`
    的结果里消失——这正是「壳明明写了却拿不到」的物理原因之一。
    """
    from html.parser import HTMLParser

    class _Balance(HTMLParser):
        VOID = {
            "meta", "link", "input", "img", "br", "hr", "source", "area", "base",
            "col", "embed", "param", "track", "wbr",
        }

        def __init__(self) -> None:
            super().__init__(convert_charrefs=True)
            self.stack: list[tuple[str, int]] = []
            self.problems: list[str] = []

        def handle_starttag(self, tag, attrs):
            if tag in self.VOID:
                return
            self.stack.append((tag, self.getpos()[0]))

        def handle_endtag(self, tag):
            if tag in self.VOID:
                return
            if not self.stack:
                self.problems.append(f"line {self.getpos()[0]}: 多出来的 </{tag}>")
                return
            if self.stack[-1][0] == tag:
                self.stack.pop()
            else:
                self.problems.append(
                    f"line {self.getpos()[0]}: </{tag}> 对不上，当前开着 {self.stack[-1]}"
                )

    p = _Balance()
    p.feed(_page())
    assert not p.problems, p.problems
    assert not p.stack, f"还有没闭合的标签：{p.stack}"


def test_bookmark_actions_are_reachable():
    """收藏的「加 / 改 / 删」都要有入口。

    11-05 改版把「+ 添加」删了、活渲染器又不画编辑/删除 → 收藏只能读。
    这里同时钉三件事：无参 `openBm()`（新增）、`bm-edit`、`bm-del`。
    """
    html = _page()
    js = _js("bookmarks.js")
    assert 'data-action="bookmarks:new"' in html, "「+ 添加」入口没了"
    assert "bm-edit" in js and "bm-del" in js, "编辑/删除按钮的模板没了"
    body_start = js.index("export async function paintExtBlock(")
    body = js[body_start:js.index("\nexport const actions", body_start)]
    assert "BM_LIST = shown" in body
    assert 'data-action="bookmarks:edit"' in body
    assert 'data-action="bookmarks:delete"' in body
    assert "ensureSummary(b)" in body


def test_publish_and_token_panels_have_entry_points():
    """弹层与函数都在，就必须有按钮能打开它们。

    以前 `openPub()` / `openTok()` 只有定义、零调用点：能力还在，用户点不到。
    """
    html = _page()
    for call in ('data-action="pages:new"', 'data-action="pages:tokens"'):
        assert call in html, f"没有入口：{call}"


def test_account_menu_is_inside_its_panel():
    """账号菜单必须待在 `#aov` 的 `.pal` 里面（0088）。

    踩过：`#accMenu` 写在 `.pal` 外面，成了遮罩层 flex 容器的第二个子项，
    于是菜单和空面板并排渲染——截图里的错位、层级和对齐全从这里来。
    这条只认结构：`.pal` 开标签与菜单之间不许出现 `</div>`。
    """
    html = _page()
    aov = html[html.index('id="aov"'):html.index('id="bmov"')]
    pal = aov.index('class="pal"')
    menu = aov.index('id="accMenu"')
    assert pal < menu, "账号菜单跑到面板前面去了"
    assert "</div>" not in aov[pal:menu], "账号菜单在 .pal 外面（又成了遮罩层的兄弟节点）"


def test_admin_entry_is_not_in_the_personal_account_menu():
    """用户管理是后台功能，不许再出现在个人头像下拉里（0088）。

    页头给管理员一枚独立图标 `#btnAdmin`，默认 hidden，按角色打开；
    账号菜单里只留「我的账号 / 切换账号 / 注销」这类个人操作。
    """
    html = _page()
    js = _js("admin.js")
    start = js.index("export function paintAccMenu(")
    body = js[start:js.index("export function paintAdminEntry(", start)]
    assert '"用户管理"' not in body, "账号菜单里又出现了「用户管理」入口"
    assert 'item("/admin/users", "个人设置"' in body, "成员的个人设置入口没了"
    assert 'id="btnAdmin"' in html and 'aria-label="用户管理" hidden' in html, (
        "页头没有默认隐藏的管理员入口"
    )
    assert 'data-action="admin:users"' in html
    assert '"admin:users"' in js, "点管理图标没有对应动作"
    assert "paintAdminEntry" in _js("boot.js"), "角色拿到后没人打开管理图标"


def test_account_menu_keeps_switch_and_logout():
    """账号菜单里的「切换账号」和「注销」都要有真入口（0088）。

    `openSwitch()` 早就写好，但页面上一直零调用点——「谁在用」只能靠记地址。
    这次把它接回账号菜单；注销保持原动作不变。
    """
    js = _js("admin.js")
    start = js.index("export function paintAccMenu(")
    body = js[start:js.index("export function paintAdminEntry(", start)]
    assert 'data-action="admin:switch-list"' in body
    assert 'data-action="admin:logout"' in body
    assert '"admin:switch-list": () => { closeAccount(); openSwitch(); }' in js


def test_savepub_refreshes_with_the_live_renderer():
    """发布成功后要开新页、并让列表刷新。

    以前 `savePub()` 调 `renderPages()`，而它的壳 `#pages` 早删了 → 服务端已 201，
    前端在这里抛 TypeError，`window.open` 永远不执行。
    """
    html = _js("pages.js")
    start = html.index("export async function savePub()")
    body = html[start:html.index("\nasync function loadToks()", start)]
    assert "paintPubBlock()" in body
    # 只看可执行语句：注释里提到旧函数名是记录，不算「还在调用」
    code = "\n".join(
        line for line in body.splitlines() if not line.strip().startswith("//")
    )
    assert "renderPages(" not in code, "还在调已删除的 renderPages()"
    assert "window.open(d.url" in body


def test_landing_preserves_the_hash():
    """Emby 的详情页全在 hash 里（#!/item?id=…&serverId=…），落点不许把它丢掉。"""
    html = _js("services.js")
    start = html.index("export function landingOf(svc, u)")
    body = html[start:html.index("\n/* 统一走票据", start)]
    assert "(u.hash || '')" in body, "landingOf 又只拼 pathname+search 了"
    assert "const path = u.pathname + (u.search || '') + (u.hash || '')" in body


def test_landing_emby_hash_by_node():
    """用 Node 真跑一遍 `landingOf()`（与页面同一份源码，不另写一份逻辑）。

    静态断言只能证「字符串里有 u.hash」，证明不了「深链真的没被降级成首页」。
    """
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:  # pragma: no cover - 镜像里 node 是预置的，缺了就说清楚没验
        pytest.skip("没有 node，跳过 landingOf 的动态验证")

    js = """
    const src = require('fs').readFileSync(process.argv[1], 'utf8');
    const start = src.indexOf('export function landingOf(svc, u)');
    if (start < 0) { console.log('MISSING'); process.exit(2); }
    const end = src.indexOf('\\n/* 统一走票据', start);
    const fn = src.slice(start, end).replace('export ', '');
    const SSO_APPS = [
      {key:'emby', prefix:'/web'},
      {key:'abs', prefix:'/'},
      {key:'calibre', prefix:'/'},
      {key:'moviepilot', prefix:'/#'},
    ];
    eval(fn);
    const out = {
      emby: landingOf('emby', new URL('https://emby.example/web/index.html#!/item?id=2007359&serverId=d31809')),
      embyRoot: landingOf('emby', new URL('https://emby.example/web/index.html')),
      abs: landingOf('abs', new URL('https://audiobook.example/item/9')),
      calibre: landingOf('calibre', new URL('https://book.example/reader/read/484')),
      mp: landingOf('moviepilot', new URL('https://mp.example/#/subscribe')),
    };
    console.log(JSON.stringify(out));
    """
    out = subprocess.run(
        [node, "-e", js, str(JS / "services.js")],
        capture_output=True, text=True, timeout=30,
    )
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["emby"] == "/web/index.html#!/item?id=2007359&serverId=d31809"
    assert data["embyRoot"] == "/web/index.html"
    assert data["abs"] == "/"
    assert data["calibre"] == "/reader/read/484"
    assert data["mp"] == "/#/subscribe"


def test_music_view_classes_match_their_styles_and_toggle():
    """音乐抽屉的类名必须与 CSS、与打开它的 JS 对上。

    这里踩过一次：节点写 `dw-head`/`dw-body`，CSS 只认 `.dw-h`/`.dw-b`；
    而 `openMusic()` 加的是 `on`，CSS 只认 `.open` —— 点「音乐」卡什么都不会发生，
    不报错、测试也不红（0083）。
    """
    html = _page()
    js = _js("now.js")
    css = CSS.read_text(encoding="utf-8")
    start = html.index('id="musicview"')
    node = html[start:html.index('</div>', html.index('id="mv-body"', start))]
    assert 'class="dw-h"' in node
    assert 'class="dw-b"' in node
    assert "dw-head" not in node and "dw-body" not in node
    assert ".drawer.open,.drawer.on{transform:none}" in css, "CSS 不认 openMusic() 加的类"
    assert 'box.classList.add("on")' in js


def test_render_completes_so_the_headline_is_not_marked_as_a_read_failure():
    """Node 直接 import deck.js，stub 一个最小 DOM/fetch 后跑 bootstrap()。

    render 逻辑搬进模块后，静态断言只能证字符串存在；这里证标题真的写进 #lead。
    """
    import json
    import os
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node，跳过 deck bootstrap 的动态验证")

    stub = r"""
const store = {};
function el(id) {
  return {
    id, _html: '', _text: '', hidden: false, value: '', checked: false, dataset: {}, style: {},
    classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
    set innerHTML(v){ this._html = v; }, get innerHTML(){ return this._html; },
    set textContent(v){ this._text = v; }, get textContent(){ return this._text; },
    setAttribute(){}, getAttribute(){ return null; }, hasAttribute(){ return false; },
    addEventListener(){}, appendChild(){}, removeChild(){}, querySelector(){ return null; },
    querySelectorAll(){ return []; }, closest(){ return null; }, focus(){}, remove(){},
  };
}
globalThis.document = {
  getElementById(id){ return store[id] || (store[id] = el(id)); },
  querySelector(){ return null; },
  querySelectorAll(){ return []; },
  addEventListener(){}, createElement(t){ return el(t); },
  documentElement: { dataset: {} }, body: { style: {}, classList:{ add(){}, remove(){} } },
  hidden: false,
};
globalThis.window = { location: { href:'', hostname:'x', origin:'https://x' }, open(){}, addEventListener(){} };
globalThis.location = globalThis.window.location;
globalThis.localStorage = { getItem(){ return null; }, setItem(){} };
globalThis.sessionStorage = { getItem(){ return null; }, setItem(){} };
Object.defineProperty(globalThis, 'navigator', { value: {}, configurable: true });
globalThis.fetch = async (url) => {
  const body = { brief: { lead: '今天有 3 件事', generated_at: '2026-11-29T10:00:00', headline: 'h', items: [] }, services: [], now: [], meta: { cached: false } };
  return { ok: true, status: 200, headers: { get(){ return ''; } }, json: async () => body };
};
const deck = await import(process.env.DECK_JS);
const d = await deck.bootstrap();
console.log(JSON.stringify({ lead: document.getElementById('lead').textContent, now: d.now.length }));
"""
    env = dict(os.environ, DECK_JS=str(JS / "deck.js"))
    out = subprocess.run(
        [node, "--input-type=module", "-e", stub],
        capture_output=True, text=True, timeout=60, env=env,
    )
    assert out.returncode == 0, out.stderr or out.stdout
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["lead"] == "今天有 3 件事", f"标题没被写进 #lead，实际是 {data['lead']!r}"
    assert data["now"] == 0


# ── 首页提问：只由 Deck 回答、对话区固定高度（decisions/0094） ───────────


def test_home_ask_has_no_agent_picker_or_signature():
    """首页不再有「问谁」选择器，也不在答案上标 agent 名字。"""
    html = _page()
    js = _js("ask.js")
    css = CSS.read_text(encoding="utf-8")
    assert 'id="askTarget"' not in html
    assert "askTarget" not in js
    assert "/api/agents/chat" not in js
    assert 'engine: "deck"' in js
    assert "content:'deck'" not in css
    assert "content:'Deck'" not in css


def test_home_chat_is_fixed_scrollable_frame_with_two_sizes():
    """对话区是固定高度、内部滚动的框，展开档在框内覆盖而不是把下方顶走。"""
    html = _page()
    css = CSS.read_text(encoding="utf-8")
    js = _js("ask.js")
    assert 'id="chatdock"' in html
    assert 'data-action="ask:toggle-size"' in html
    assert re.search(r"\.chatdock\{[^}]*height:var\(--chat-h\)", css)
    assert re.search(r"\.chat\{[^}]*overflow-y:auto", css)
    assert ".chatpanel{position:absolute" in css
    assert ".chatdock.expanded .chatpanel{" in css
    assert "height:calc(var(--chat-h) * 2)" in css
    assert "function nearBottom" in js
    assert "scrollChatToBottom" in js


# ── 账号中心（admin.html）也要有静态 DOM 护栏（评审 P2-5/U10） ─────────────
#
# 之前这三类检查只扫 index.html；admin.html 在 12 月新增了整个账号中心，
# 重复 id 或内联事件用 esc 拼 JS 串都不会被现有护栏发现。

ADMIN = WEB / "admin.html"


def _admin() -> str:
    return ADMIN.read_text(encoding="utf-8")


def test_admin_no_duplicate_ids():
    dup = {k: v for k, v in Counter(_markup_ids(_admin())).items() if v > 1}
    assert not dup, f"账号中心 id 撞了：{dup}"


def test_admin_inline_events_use_jsq_not_esc():
    """账号中心的内联事件参数位不许用 esc()（decisions/0055）。"""
    html = _admin()
    bad = []
    for m in re.finditer(r'onclick="([^>]*)', html):
        if "esc(" in m.group(1):
            bad.append(html[:m.start()].count("\n") + 1)
    assert not bad, f"账号中心内联事件仍用 esc() 拼 JS 串：行 {bad}"
    assert "const jsq" in html


def test_admin_account_center_has_mobile_and_open_entry_points():
    html = _admin()
    assert 'name="viewport"' in html
    assert "必需服务账号" in html
    assert "paintBindsFor(" in html
    assert "openAppFor(" in html
    assert "max-width:920px" in html
