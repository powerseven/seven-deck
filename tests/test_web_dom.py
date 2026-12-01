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
    """令牌面板各用各的元素，且各自指向自己那套接口。

    上面两条是通用的；这一条把**这次的语义**钉住——万一以后有人为了
    "统一命名"又把两边改回同一个 id，通用护栏会红，但红得看不出为什么；
    这条会说清楚是令牌面板撞了。

    2026-11-29：个人令牌（`myTok*`）的页面面板已随 11-05 改版整体下线，
    `/api/tokens` 接口仍在（decisions/0030）。所以护栏改成
    「发布令牌面板必须在；个人令牌面板若重新上线，则不许与它交叉」，
    而不是把这条测试删掉——删掉就没人拦下一次撞名了。
    """
    html = _page()

    def body(fn: str) -> str:
        m = re.search(rf"(async )?function {fn}\(\)\{{(.*?)\n\}}", html, re.S)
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
    html = _page()
    assert "loadTokens(" not in html or "id=myTok" in html.replace("'", '"'), (
        "页面上还有 loadTokens 的调用点，却没有对应的面板节点"
    )
    routes = (PAGE.parent.parent / "src" / "seven_deck" / "main.py").read_text(encoding="utf-8")
    assert '@app.post("/api/tokens")' in routes
    assert '@app.get("/api/tokens")' in routes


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
    assert "openBm()" in html, "「+ 添加」入口没了"
    assert "bm-edit" in html and "bm-del" in html, "编辑/删除按钮的模板没了"
    # 活渲染器必须是那个维护 BM_LIST 的（openBm(id) 靠它按 id 找条目）
    body_start = html.index("async function paintExtBlock(")
    body = html[body_start:html.index("\nasync function loadSvcBlock()", body_start)]
    assert "BM_LIST = shown" in body
    assert "openBm('${jsq(b.id)}')" in body
    assert "ensureSummary(b)" in body


def test_publish_and_token_panels_have_entry_points():
    """弹层与函数都在，就必须有按钮能打开它们。

    以前 `openPub()` / `openTok()` 只有定义、零调用点：能力还在，用户点不到。
    """
    html = _page()
    for call in ('onclick="openPub()"', 'onclick="openTok()"'):
        assert call in html, f"没有入口：{call}"


def test_savepub_refreshes_with_the_live_renderer():
    """发布成功后要开新页、并让列表刷新。

    以前 `savePub()` 调 `renderPages()`，而它的壳 `#pages` 早删了 → 服务端已 201，
    前端在这里抛 TypeError，`window.open` 永远不执行。
    """
    html = _page()
    start = html.index("async function savePub()")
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
    html = _page()
    start = html.index("function landingOf(svc, u){")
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
    const start = src.indexOf('function landingOf(svc, u){');
    if (start < 0) { console.log('MISSING'); process.exit(2); }
    const end = src.indexOf('\\n/* 统一走票据', start);
    const fn = src.slice(start, end);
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
        [node, "-e", js, str(PAGE)],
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
    start = html.index('id="musicview"')
    node = html[start:html.index('</div>', html.index('id="mv-body"', start))]
    assert 'class="dw-h"' in node
    assert 'class="dw-b"' in node
    assert "dw-head" not in node and "dw-body" not in node
    assert ".drawer.open,.drawer.on{transform:none}" in html, "CSS 不认 openMusic() 加的类"
    assert 'box.classList.add("on")' in html


def test_render_completes_so_the_headline_is_not_marked_as_a_read_failure():
    """拿最小 DOM 桩跑页面自己的 `load()`+`render()`：标题必须真写进去。

    这条是 0083 里那个「读不到」的直接回归：`render()` 里凡是取到已删节点就在
    那里抛 TypeError，`load()` 的 catch 把 `#lead` 打成「读取失败：…」，
    其后的收藏、团队动态、我的页面、页脚时间全都不执行。

    静态断言证不了这件事（它只能证「字符串里没有那个 id」），所以用 Node 真跑。
    桩只声明页面里**真实存在**的 id，其余 `getElementById` 返回 null。
    """
    import json
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node，跳过 render() 的动态验证")

    stub = r"""
const fs = require('fs');
const page = fs.readFileSync(process.env.DECK_PAGE, 'utf8');
const ids = new Set([...page.matchAll(/\sid="([^"]+)"/g)].map(m => m[1]).filter(i => !i.includes('${')));

function el(id) {
  return {
    id, _html: '', _text: '', hidden: false, value: '', checked: false, dataset: {}, style: {},
    classList: { add(){}, remove(){}, toggle(){} },
    set innerHTML(v){ this._html = v; }, get innerHTML(){ return this._html; },
    set textContent(v){ this._text = v; }, get textContent(){ return this._text; },
    setAttribute(){}, getAttribute(){ return null; }, hasAttribute(){ return false; },
    addEventListener(){}, appendChild(){}, insertBefore(){}, removeChild(){},
    querySelector(){ return null; }, querySelectorAll(){ return []; },
    closest(){ return null; }, focus(){}, remove(){},
    get options(){ return []; }, set options(v){},
  };
}
const store = {};
global.document = {
  getElementById(id){ if (!ids.has(id)) return null; return store[id] || (store[id] = el(id)); },
  querySelector(sel){ const m = /^#([\w-]+)$/.exec(sel); return m ? this.getElementById(m[1]) : null; },
  querySelectorAll(){ return []; },
  addEventListener(){}, createElement(t){ return el(t); },
  documentElement: { dataset: {} }, body: { style: {}, classList:{add(){},remove(){}} },
  hidden: false,
};
global.window = { location: { href:'', hostname:'x', origin:'https://x' }, open(){}, addEventListener(){}, VIS:null };
global.location = global.window.location;
global.localStorage = { getItem(){ return null; }, setItem(){} };
global.sessionStorage = { getItem(){ return null; }, setItem(){} };
global.navigator = {};
global.Audio = function(){ return { addEventListener(){}, load(){}, play(){ return Promise.resolve(); }, pause(){}, removeAttribute(){}, currentSrc:'' }; };
global.fetch = async (url) => {
  const u = String(url);
  let body = {};
  if (u.includes('/api/deck')) body = { brief: { lead: '今天有 3 件事', generated_at: '2026-11-29T10:00:00', headline: 'h', items: [] }, services: [], now: [], meta: { cached: false } };
  else if (u.includes('/api/bookmarks')) body = { bookmarks: [] };
  else if (u.includes('/api/pages')) body = { pages: [] };
  else if (u.includes('/api/notifications')) body = { events: [], unread: 0, watching: true };
  else if (u.includes('/api/player')) body = { item: null, items: [] };
  else if (u.includes('/api/me')) body = { user: { name: 'kiwi', role: 'admin', vault: {} } };
  return { ok: true, status: 200, json: async () => body };
};

const scripts = [...page.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
let code = scripts.join('\n;\n');
// 去掉顶层副作用（真正的 init、定时器、元素级监听器），只留函数与常量定义
code = code.replace(/\(async function init\(\)\{[\s\S]*?\}\)\(\);/g, '');
code = code.replace(/\(document\.getElementById\('rb-[\s\S]*?\n\}\);/g, '');
code = code.replace(/^loadResume\(\);$/m, '').replace(/^loadHist\(\);$/m, '').replace(/^loadNow\(\);$/m, '');
code = code.replace(/setInterval\(loadNotifs, 60000\);/g, '').replace(/^loadNotifs\(\);$/m, '');
code = code.replace(/^(renderChips|armHealthFallback|paintHealth)\(\);/gm, '');
code = code.replace(/document\.getElementById\('ask(Send|Clear)'\)[\s\S]*?\n\}\);/g, '');
code = code.replace(/document\.getElementById\('ask'\)\.addEventListener[\s\S]*?\n\}\);/g, '');
code = code.replace(/document\.getElementById\('nowtabs'\)\.addEventListener[\s\S]*?\n\}\);/g, '');
code = code.replace(/document\.getElementById\('chips'\)\.addEventListener[\s\S]*?\n\}\);/g, '');
code = code.replace(/\(document\.getElementById\('rbs'\)\)\.onclick[\s\S]*?\n\};/g, '');
try { eval(code); } catch (e) { console.log(JSON.stringify({eval_fail: e.message})); process.exit(3); }

(async () => {
  const out = {};
  try {
    global.ME = { name: 'kiwi', role: 'admin', vault: {} };
    await load(false);
    out.lead = document.getElementById('lead').textContent;
    out.threw = null;
  } catch (e) {
    out.lead = document.getElementById('lead').textContent;
    out.threw = e && e.message;
  }
  console.log(JSON.stringify(out));
})();
"""
    import os

    env = dict(os.environ, DECK_PAGE=str(PAGE))
    out = subprocess.run([node, "-e", stub], capture_output=True, text=True, timeout=60, env=env)
    assert out.returncode == 0, out.stderr or out.stdout
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["threw"] is None, f"render() 抛了异常：{data['threw']}（{data['lead']}）"
    assert data["lead"] == "今天有 3 件事", (
        f"标题没被写进 #lead，实际是 {data['lead']!r}——render() 中途断了"
    )
