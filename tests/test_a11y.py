# -*- coding: utf-8 -*-
"""首页的可访问名与键盘焦点（decisions/0083）。

单文件前端没有浏览器测试，这几条只能用静态扫描守。三个**假绿**陷阱必须显式处理，
否则「加了一堆 aria-label」看着全绿、实际该有名字的控件还是没名字：

1. 只扫静态标签 → 漏掉 JS 模板里生成的 5 个控件（`bu-*` / `bp-*` / `b-*` / `p-*`）；
2. 把 `type="hidden"` 也算成需要名字 → 给它加 `aria-label` 毫无意义；
3. 一个控件都没扫到也绿 → 断言控件数 ≥ 20。

另外焦点样式那两条：只加 `:focus-visible` 但不清 `outline:none`，是**假绿**——
被盖掉的规则等于没有。
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
PAGE = WEB / "index.html"
JS = WEB / "js"
CSS = WEB / "css" / "index.css"

#: 有名字（或已显式豁免）的控件数下限，防「一个都没扫到」也绿。
#: 现状 = 14 个静态（含 1 个 hidden 豁免、1 个隐式 label）+ 3 个模板
#: （`b-emby-*` / `b-abs-*` / `p-*`）= 17。原计划的 `bu-*`/`bp-*` 随
#: 应用绑定弹层 `#bov` 一起下线（其宿主节点 11-05 就删了，属死代码，见 0083）；
#: 首页删掉 `#askTarget` 后静态控件再少 1 个（0094）。
MIN_NAMED_CONTROLS = 17

#: 隐藏域不需要可访问名（屏幕阅读器根本见不到它）
EXEMPT_TYPES = {"hidden"}

VOID = {
    "meta", "link", "input", "img", "br", "hr", "source", "area", "base",
    "col", "embed", "param", "track", "wbr",
}


class _Controls(HTMLParser):
    """把每个控件连同它的祖先标签一起收集（用来判断有没有隐式 label）。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, int]] = []
        self.rows: list[dict] = []

    def handle_starttag(self, tag, attrs):
        d = dict(attrs)
        if tag in ("input", "textarea", "select"):
            self.rows.append(
                {
                    "tag": tag,
                    "id": d.get("id") or "",
                    "type": (d.get("type") or "").lower(),
                    "aria": (d.get("aria-label") or "").strip(),
                    "labelled": d.get("aria-labelledby") is not None,
                    "in_label": any(t == "label" for t, _ in self.stack),
                    "line": self.getpos()[0],
                }
            )
            if tag == "input":
                return
        if tag in VOID:
            return
        self.stack.append((tag, self.getpos()[0]))

    def handle_endtag(self, tag):
        if tag in VOID or tag == "input":
            return
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()


def _page() -> str:
    return PAGE.read_text(encoding="utf-8")


def _js_sources() -> str:
    return "\n".join(f.read_text(encoding="utf-8") for f in sorted(JS.glob("*.js")))


def _css() -> str:
    return CSS.read_text(encoding="utf-8")


def _static_controls() -> list[dict]:
    p = _Controls()
    p.feed(_page())
    return p.rows


def _template_controls(html: str) -> list[dict]:
    """JS 模板串里生成的控件（页面渲染时才进 DOM）。

    只认「模板串里带 id 与 aria-label」这一形状——这正是修复的写法：
    `id="bu-${esc(a.key)}" … aria-label="…"`。
    """
    out = []
    for m in re.finditer(r"<(input|select|textarea)\b([^>]*)>", html):
        attrs = m.group(2)
        if "${" not in attrs:
            continue
        if "aria-label=" not in attrs:
            continue
        out.append({"tag": m.group(1), "attrs": attrs})
    return out


def _needs_name(row: dict) -> bool:
    if row["type"] in EXEMPT_TYPES:
        return False
    if row["in_label"] or row["labelled"]:
        return False  # 隐式 <label> 或 aria-labelledby 已覆盖
    return True


def test_every_form_control_has_an_accessible_name():
    """首页每个 input/textarea/select 都得有名字（label 或 aria-label）。"""
    rows = _static_controls()
    unnamed = [r for r in rows if _needs_name(r) and not r["aria"]]
    assert not unnamed, (
        "这些控件没有可访问名（屏幕阅读器只会念「编辑框」）："
        f"{[(r['tag'], r['id'], r['line']) for r in unnamed]}"
    )


def test_control_count_is_high_enough_to_be_meaningful():
    """控件数下限：防「一个都没扫到」也绿。

    14 个静态控件 + 3 个模板控件（`b-emby-*` / `b-abs-*` / `p-*`）。
    绑定弹层的 `bu-*` / `bp-*` 已随 `#bov` 下线；首页 `#askTarget` 已删
    （0094），不再是页面上的控件。
    """
    static = _static_controls()
    named_static = [r for r in static if not _needs_name(r) or r["aria"]]
    templates = _template_controls(_js_sources())
    assert len(named_static) + len(templates) >= MIN_NAMED_CONTROLS, (
        f"只扫到 {len(named_static)} 静态 + {len(templates)} 模板个有名字的控件，"
        f"低于 {MIN_NAMED_CONTROLS}——校验器本身可能失效了"
    )


def test_dynamic_controls_carry_their_name_at_the_generation_site():
    """动态控件必须在**生成点**带 aria-label，不能指望运行时再补。"""
    html = _js_sources()
    for cid in ("b-emby-${esc(u.id)}", "b-abs-${esc(u.id)}", "p-${esc(u.id)}"):
        idx = html.find(f'id="{cid}"')
        assert idx != -1, f"找不到动态控件 {cid}"
        # 同一个标签内（到 '>' 为止）必须有 aria-label
        tag_end = html.find(">", idx)
        assert "aria-label=" in html[idx:tag_end], f"{cid} 缺 aria-label"


def test_hidden_and_implicitly_labelled_controls_are_exempt():
    """豁免要**显式**存在，否则校验器会为了变绿给隐藏域加无意义标签。"""
    rows = {r["id"]: r for r in _static_controls()}
    assert rows["bmId"]["type"] == "hidden"
    assert not _needs_name(rows["bmId"]), "隐藏域应豁免"
    assert rows["pubPublic"]["in_label"], "公开复选框必须由隐式 <label> 覆盖"


def test_focus_visible_exists_and_covers_interactive_elements():
    html = _css()
    assert html.count("focus-visible") >= 1
    m = re.search(r"[^{}]*:focus-visible[^{}]*\{", html)
    assert m, "找不到 :focus-visible 规则"
    selector = m.group(0)
    for tag in ("a", "button", "input", "select", "textarea"):
        assert re.search(rf"\b{tag}\b", selector), f":focus-visible 没覆盖 {tag}"


def test_no_rule_that_swallows_the_focus_ring():
    """`outline:none` / `outline:0` 会把 :focus-visible 盖掉——加了等于没加。"""
    css = _css()
    sources = _page() + "\n" + _js_sources()
    assert "outline:none" not in css, "还有 outline:none：键盘焦点仍然不可见（假绿）"
    assert "outline: none" not in css
    assert re.search(r"outline\s*:\s*0(?![.\d])", css) is None, "别用 outline:0 绕过"
    # 行内样式里也不许再出现 outline 声明（它们权重最高，会盖掉样式表）
    inline = re.findall(r'style="([^"]*)"', sources)
    bad = [s for s in inline if re.search(r"outline\s*:", s)]
    assert not bad, f"行内样式里还有 outline 声明：{bad[:3]}"
