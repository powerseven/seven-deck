"""个人书架前端与可见性护栏（decisions/0097）。"""

from __future__ import annotations

from pathlib import Path

from seven_deck import users

WEB = Path(__file__).resolve().parents[1] / "web"


def _page() -> str:
    return (WEB / "index.html").read_text(encoding="utf-8")


def _js() -> str:
    return (WEB / "js" / "bookshelf.js").read_text(encoding="utf-8")


def test_shelf_is_independent_home_module():
    html = _page()
    now_block = html[html.index('id="mod-now"') : html.index('id="svcblock"')]
    assert 'id="mod-shelf"' in now_block
    # 独立块：不嵌在「正在进行的」里面
    assert html.index('id="mod-now"') < html.index('id="mod-shelf"') < html.index('id="svcblock"')
    for el_id in ("shelfbody", "shelfQ", "shelfResults", "shelfAllBody", "recProgress", "recNote"):
        assert f'id="{el_id}"' in html, el_id


def test_shelf_actions_are_wired_and_handoff_is_used():
    js = _js()
    for action in (
        "shelf:add",
        "shelf:all",
        "shelf:open",
        "shelf:pick",
        "shelf:remove",
        "shelf:record",
        "shelf:save-record",
        "shelf:delete-record",
    ):
        assert f'"{action}"' in js, action
    assert 'api("/api/handoff/reader"' in js
    assert "/reader/read/" in js


def test_shelf_notes_are_escaped_and_confirm_before_remove():
    js = _js()
    assert "${esc(rec.note)}" in js
    assert "confirmDialog" in js
    assert "innerHTML = note" not in js
    # 同步占窗 + preventDefault 的顺序：先阻止默认导航，再开窗
    assert js.index("ev.preventDefault()") < js.index('window.open("about:blank"')


def test_shelf_gone_uses_palette_and_empty_progress_is_rejected():
    """低风险体验项：状态色用现有变量；进度框清空后不能静默写成 0（P3-3）。"""
    css = (WEB / "css" / "index.css").read_text(encoding="utf-8")
    assert ".shelf-gone{color:var(--bad)" in css
    assert "#c4342f" not in css

    js = _js()
    assert 'progEl.value.trim() !== ""' in js
    assert "Number(progEl ? progEl.value : 0)" not in js


def test_bookshelf_default_visibility_and_modules_rev():
    assert "bookshelf" in users.MODULES
    assert "bookshelf" in users.DEFAULT_MODULES

    old = {"role": "member", "visibility": {"modules": ["now"], "services": None, "ext": None}}
    assert "bookshelf" in users.visibility_of(old)["modules"]

    closed = {
        "role": "member",
        "visibility": {
            "modules": ["now"],
            "services": None,
            "ext": None,
            "modules_rev": users.MODULES_REV,
        },
    }
    assert "bookshelf" not in users.visibility_of(closed)["modules"]


def test_visibility_of_public_view_is_idempotent():
    """public_view 已归一的 visibility 再次 visibility_of 不得补回 bookshelf（P1-1）。"""
    old = {"role": "member", "visibility": {"modules": ["now"], "services": None, "ext": None}}
    first = users.public_view(old)
    assert "bookshelf" in first["visibility"]["modules"]
    assert "bookshelf" in users.visibility_of(first)["modules"], "旧用户补一次就应保留"

    closed = {
        "role": "member",
        "visibility": {
            "modules": ["now"],
            "services": None,
            "ext": None,
            "modules_rev": users.MODULES_REV,
        },
    }
    view = users.public_view(closed)
    assert "bookshelf" not in view["visibility"]["modules"]
    assert "bookshelf" not in users.visibility_of(view)["modules"], "二次归一化不能回流"

    defaulted = users.visibility_of({"role": "member"})
    assert "bookshelf" in defaulted["modules"]
    assert users.visibility_of({"visibility": defaulted})["modules"] == defaulted["modules"]


def _client_for(user: dict):
    from fastapi.testclient import TestClient

    from seven_deck.main import create_app

    c = TestClient(create_app(mcp_token=""))
    c.headers.update(
        {
            "Cookie": f"deck_session={users.make_session(user['id'], users.session_epoch(user))}",
            "Origin": "http://testserver",
        }
    )
    return c


def test_user_can_turn_off_bookshelf_and_deck_stops_returning_it():
    """PUT /api/me/modules 关掉书架后，settings 与 deck 都必须同步消失（AC-17）。"""
    alice = users.add_user("vis-user", "pass123456", role="member")
    c = _client_for(alice)
    r = c.put("/api/me/modules", json={"modules": ["now", "services"]})
    assert r.status_code == 200, r.text
    assert "bookshelf" not in r.json()["user"]["visibility"]["modules"]

    settings = c.get("/api/me/settings").json()["visibility"]
    assert "bookshelf" not in settings["modules"], settings

    deck = c.get("/api/deck?force=1").json()["visibility"]
    assert "bookshelf" not in deck["modules"], deck


def test_admin_can_turn_off_member_bookshelf():
    admin = users.add_user("vis-admin", "pass123456", role="admin")
    member = users.add_user("vis-member", "pass123456", role="member")
    ca = _client_for(admin)
    r = ca.put(
        f"/api/admin/users/{member['id']}/visibility",
        json={"visibility": {"modules": ["now"], "services": None, "ext": None}},
    )
    assert r.status_code == 200, r.text
    assert "bookshelf" not in r.json()["user"]["visibility"]["modules"]

    cm = _client_for(member)
    assert "bookshelf" not in cm.get("/api/deck?force=1").json()["visibility"]["modules"]
    self_rows = cm.get("/api/admin/users").json()["users"]
    assert self_rows and "bookshelf" not in self_rows[0]["visibility"]["modules"]


def test_apply_modules_removes_bookshelf_dom():
    """浏览器模块开关：visibility 不含 bookshelf 时 DOM 节点必须被删除（P1-1/P3）。"""
    import json
    import os
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node")
    script = r"""
const removed = [];
const nodes = {
  "mod-shelf": { id: "mod-shelf", parentNode: { removeChild(el){ removed.push(el.id); } } },
};
globalThis.document = {
  getElementById(id){ return nodes[id] || null; },
  querySelector(){ return null; },
  querySelectorAll(){ return []; },
};
const deck = await import(process.env.DECK_JS);
deck.applyModules(["now", "services"]);
console.log(JSON.stringify({ removed }));
process.exit(0);
"""
    out = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "DECK_JS": str(WEB / "js" / "deck.js")},
    )
    assert out.returncode == 0, out.stderr or out.stdout
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert "mod-shelf" in data["removed"], data


def test_shelf_all_cards_use_public_card_styles():
    """「查看全部」弹层不在 .nowbar 里，卡片必须由 .shelf-card 公共选择器命中（P2-1）。"""
    css = (WEB / "css" / "index.css").read_text(encoding="utf-8")
    for selector in (
        ".shelf-card{display:flex",
        ".shelf-card .nc-a{",
        ".shelf-card .nc-a img{",
        ".shelf-card .nc-b{",
        ".shelf-card .nc-b .t{",
        ".shelf-card:hover .nc-b .t{",
    ):
        assert selector in css, selector
    assert ".nowbar .nc," in css and ".nowbar .nc-a," in css
    # 标题链接是独立类，主模块与弹层都命中。
    assert ".shelf-t{display:block" in css
    assert ".nowbar .shelf-t{" not in css
    # 375px 弹层单列规则保留。
    assert "#shelfAllBody{grid-template-columns:minmax(0,1fr)}" in css


def test_external_reader_window_severs_opener_before_navigation():
    """同步占窗后立即断 opener，再跳 handoff URL（P3-5）。"""
    js = _js()
    open_at = js.index('window.open("about:blank"')
    opener_at = js.index("win.opener = null")
    navigate_at = js.index("win.location.replace")
    assert open_at < opener_at < navigate_at
    assert "try { win.opener = null; } catch" in js


def test_admin_hints_use_palette_variable():
    """账号中心 hints/状态/删除按钮统一 var(--bad)，不硬编码旧红（P3-3）。"""
    admin = (WEB / "admin.html").read_text(encoding="utf-8")
    assert "#c4342f" not in admin
    assert "color:var(--bad)" in admin
    assert "var(--bad)" in admin
