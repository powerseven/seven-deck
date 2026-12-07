# -*- coding: utf-8 -*-
"""前端交互回归（decisions/0086 返工）：空音乐列表、默认动作、写回顺序、健康点。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "web" / "js"


def _node(script: str, **env: str) -> dict:
    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node")
    out = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "JS_DIR": str(JS), **env},
    )
    assert out.returncode == 0, out.stderr or out.stdout
    return json.loads(out.stdout.strip().splitlines()[-1])


_DOM_STUB = r"""
const nodes = {};
function node(id) {
  return {
    id, hidden: false, value: 0, textContent: '', innerHTML: '', dataset: {}, style: {},
    classList: { _on: false, add(){ this._on = true; }, remove(){ this._on = false; },
      toggle(){}, contains(){ return this._on; } },
    addEventListener(){}, appendChild(){}, removeChild(){}, remove(){},
    querySelector(){ return null; }, querySelectorAll(){ return []; },
    closest(){ return null; }, focus(){}, setAttribute(){}, getAttribute(){ return null; },
    hasAttribute(){ return false; }, scrollIntoView(){},
  };
}
globalThis.document = {
  getElementById(id){ return nodes[id] || (nodes[id] = node(id)); },
  querySelector(){ return null; },
  querySelectorAll(){ return []; },
  addEventListener(){}, createElement(t){ return node(t); },
  documentElement: { dataset: {} },
  body: { style: {}, classList: { add(){}, remove(){} } },
};
globalThis.localStorage = { getItem(){ return null; }, setItem(){} };
globalThis.sessionStorage = { getItem(){ return null; }, setItem(){} };
"""

_RESP = r"""
function ok(body, status = 200) {
  return { ok: status >= 200 && status < 300, status,
    headers: { get(k){ return String(k).toLowerCase() === 'content-type' ? 'application/json' : (k === 'X-Request-Id' ? 'rid-1234567890' : ''); } },
    json: async () => body };
}
"""


@pytest.mark.parametrize("mode, expected", [
    ("empty", "没有在听的音乐"),
    ("500", "重试"),
    ("throw", "重试"),
])
def test_music_tab_empty_or_failed_does_not_loop(mode, expected):
    """P0：空列表/非 2xx/网络异常都只能请求一次，nowTick 不得自动重试。"""
    script = _DOM_STUB + _RESP + r"""
let musicCalls = 0;
let errors = 0;
const realError = console.error;
console.error = () => { errors += 1; };
const mode = process.env.MODE;
globalThis.fetch = async (url) => {
  const u = String(url);
  if (!u.includes('/api/music')) throw new Error('unexpected fetch ' + u);
  musicCalls += 1;
  if (mode === 'throw') throw new Error('network down');
  return ok({ items: [] }, mode === '500' ? 500 : 200);
};
const now = await import('file://' + process.env.JS_DIR + '/now.js');
now.actions['now:tab']({ dataset: { tab: 'music' } });
await new Promise((r) => setTimeout(r, 40));
const afterFirst = musicCalls;
for (let i = 0; i < 5; i += 1) now.nowTick();
await new Promise((r) => setTimeout(r, 20));
console.log(JSON.stringify({
  afterFirst, afterTicks: musicCalls, errors,
  html: document.getElementById('nowbar').innerHTML,
}));
process.exit(0);
"""
    data = _node(script, MODE=mode)
    assert data["afterFirst"] == 1, data
    assert data["afterTicks"] == 1, data
    assert data["errors"] <= 1, data
    assert expected in data["html"], data


def test_music_entry_default_action_is_blocked_synchronously():
    """P1：<a href="/music"> 的默认导航必须在 click 监听器同步阶段被阻止。"""
    script = _DOM_STUB + _RESP + r"""
const handlers = {};
document.addEventListener = (t, fn) => { (handlers[t] = handlers[t] || []).push(fn); };
let musicCalls = 0;
const out = { opened: [], assigned: [], musicOn: false };
globalThis.location = {
  origin: 'https://deck.test', pathname: '/', search: '', hash: '',
  assign(u){ out.assigned.push(u); },
};
globalThis.window = {
  location: globalThis.location,
  open(u, t){ out.opened.push([u, t]); },
};
globalThis.fetch = async (url) => {
  const u = String(url);
  if (u.includes('/api/music')) { musicCalls += 1; return ok({ items: [] }); }
  if (u.includes('/api/sso-apps')) { await new Promise((r) => setTimeout(r, 50)); return ok({ apps: [] }); }
  return ok({});
};
const services = await import('file://' + process.env.JS_DIR + '/services.js');
services.mount();
const a = {
  href: 'https://deck.test/music', dataset: {},
  hasAttribute(){ return false; },
  getAttribute(n){ return n === 'href' ? '/music' : (n === 'target' ? '' : null); },
  closest(sel){ return sel === 'a[href]' ? this : null; },
};
const ev = { defaultPrevented: false, button: 0, metaKey: false, ctrlKey: false,
  shiftKey: false, altKey: false, target: a, preventDefault(){ this.defaultPrevented = true; } };
const ret = handlers.click[0](ev);
out.preventedSync = ev.defaultPrevented;
out.isAsyncListener = !!(ret && typeof ret.then === 'function');
await new Promise((r) => setTimeout(r, 120));
out.musicCalls = musicCalls;
out.musicOn = document.getElementById('musicview').classList.contains('on');
console.log(JSON.stringify(out));
process.exit(0);
"""
    data = _node(script)
    assert data["preventedSync"] is True, data
    assert data["isAsyncListener"] is False, data
    assert data["musicOn"] is True, data
    assert data["assigned"] == [], data
    assert data["musicCalls"] == 1, data


def test_app_card_default_action_is_blocked_synchronously():
    """P1：应用卡首次点击也不能等 /api/sso-apps 回来才 preventDefault。"""
    script = _DOM_STUB + _RESP + r"""
const handlers = {};
document.addEventListener = (t, fn) => { (handlers[t] = handlers[t] || []).push(fn); };
const out = { opened: [], assigned: [] };
globalThis.location = {
  origin: 'https://deck.test', pathname: '/', search: '', hash: '',
  assign(u){ out.assigned.push(u); },
};
globalThis.window = {
  location: globalThis.location,
  open(u, t){ out.opened.push([u, t]); },
};
let ssoCalls = 0;
globalThis.fetch = async (url) => {
  const u = String(url);
  if (u.includes('/api/sso-apps')) { ssoCalls += 1; await new Promise((r) => setTimeout(r, 50)); return ok({ apps: [{ key: 'emby', host: 'emby' }] }); }
  return ok({});
};
const services = await import('file://' + process.env.JS_DIR + '/services.js');
services.mount();
const a = {
  href: 'https://emby.tinyseven.cc:7777/web/index.html', dataset: { svc: 'emby' },
  hasAttribute(){ return false; },
  getAttribute(n){ return n === 'href' ? '/web/index.html' : (n === 'data-svc' ? 'emby' : (n === 'target' ? '_blank' : null)); },
  closest(sel){ return sel === 'a[href]' ? this : null; },
};
const ev = { defaultPrevented: false, button: 0, metaKey: false, ctrlKey: false,
  shiftKey: false, altKey: false, target: a, preventDefault(){ this.defaultPrevented = true; } };
const ret = handlers.click[0](ev);
out.preventedSync = ev.defaultPrevented;
out.isAsyncListener = !!(ret && typeof ret.then === 'function');
await new Promise((r) => setTimeout(r, 150));
out.ssoCalls = ssoCalls;
console.log(JSON.stringify(out));
process.exit(0);
"""
    data = _node(script)
    assert data["preventedSync"] is True, data
    assert data["isAsyncListener"] is False, data
    assert data["ssoCalls"] == 1, data
    assert data["opened"] == [["https://emby.tinyseven.cc:7777/web/index.html", "_blank"]], data


def test_refresh_health_does_not_reset_to_unprobed():
    """P2：重新抓取后要重新探测健康点，不能永久停在“未探测”。"""
    script = _DOM_STUB + _RESP + r"""
let healthCalls = 0;
globalThis.location = { origin: 'https://deck.test', pathname: '/', search: '', hash: '' };
globalThis.window = { location: globalThis.location, open(){}, addEventListener(){} };
globalThis.fetch = async (url) => {
  if (String(url).includes('/api/health/services')) { healthCalls += 1; return ok({ up: { a: true, b: false } }); }
  return ok({});
};
const services = await import('file://' + process.env.JS_DIR + '/services.js');
const health = document.getElementById('health');
health.textContent = '26 / 29 在线';
services.applyDeck([]);
const preserved = !/未探测/.test(health.textContent + health.innerHTML);
await services.refreshHealth([]);
console.log(JSON.stringify({ preserved, healthCalls, html: health.innerHTML }));
process.exit(0);
"""
    data = _node(script)
    assert data["preserved"] is True, data
    assert data["healthCalls"] == 1, data
    assert "1 / 2 在线" in data["html"], data


def test_pause_writes_land_before_now_refresh():
    """P2：暂停时先等 progress/position 写完，再触发 /api/now?force=1。"""
    script = _DOM_STUB + _RESP + r"""
const events = [];
class FakeAudio {
  constructor(){ this._l = {}; this.paused = true; this.currentTime = 0; this.duration = 100; this.currentSrc = ''; }
  addEventListener(t, fn){ (this._l[t] = this._l[t] || []).push(fn); }
  load(){} removeAttribute(){} play(){ return Promise.resolve(); } pause(){ this.paused = true; }
}
globalThis.Audio = FakeAudio;
globalThis.location = { origin: 'https://deck.test', pathname: '/', search: '', hash: '' };
globalThis.window = { location: globalThis.location, addEventListener(){}, open(){} };
const sleep = (n) => new Promise((r) => setTimeout(r, n));
globalThis.fetch = async (url) => {
  const u = String(url);
  if (u.includes('/progress')) { await sleep(25); events.push('progress'); return ok({ ok: true }); }
  if (u.includes('/api/player/position')) { await sleep(25); events.push('position'); return ok({ ok: true }); }
  if (u.includes('/lyrics')) return ok({ lines: [] });
  return ok({ ok: true, tracks: [{ index: 1, dur: 100, arr: 0 }], total: 100, current_sec: 0, can_sync: true });
};
const session = await import('file://' + process.env.JS_DIR + '/player-session.js');
const player = await import('file://' + process.env.JS_DIR + '/player.js');
const state = await import('file://' + process.env.JS_DIR + '/player-state.js');
session.setOnSaved(() => events.push('saved'));
player.mount();
const audio = state.getAudio();
Object.assign(state.PB, {
  sync: true, src: 'abs', ref: 'r1', ep: '', total: 100,
  queue: [{ src: 'abs', ref: 'r1', title: 't', sub: '' }], qi: 0, ti: 0,
  tracks: [{ index: 1, dur: 100, arr: 0 }],
});
await audio._l.pause[0]();
console.log(JSON.stringify({ order: events }));
process.exit(0);
"""
    data = _node(script)
    order = data["order"]
    assert order.index("progress") < order.index("saved"), order
    assert order.index("position") < order.index("saved"), order


def test_home_chat_follows_bottom_only_when_near_bottom_and_keeps_latest_on_resize():
    """首页对话：在底部才跟随新消息；向上翻历史不抢滚动；展开/收起回到底部。"""
    script = r"""
const nodes = {};
function bare(id) {
  return {
    id, hidden: false, value: 0, textContent: '', innerHTML: '', dataset: {}, style: {},
    classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
    addEventListener(){}, appendChild(){}, remove(){}, setAttribute(){},
    querySelector(){ return null; }, querySelectorAll(){ return []; },
  };
}
const chat = {
  hidden: true, children: [], scrollTop: 0, clientHeight: 200, scrollHeight: 200,
  appendChild(el){ this.children.push(el); this.scrollHeight += 60; },
  get firstChild(){ return this.children[0]; },
};
const dock = { hidden: true, expanded: false };
dock.classList = {
  toggle(cls, on){
    dock.expanded = arguments.length > 1 ? !!on : !dock.expanded;
    return dock.expanded;
  },
  contains(){ return dock.expanded; },
  add(){ dock.expanded = true; },
  remove(){ dock.expanded = false; },
};
const toggle = { textContent: '展开', title: '', setAttribute(){} };
const askInput = { value: '', addEventListener(){} };
globalThis.document = {
  getElementById(id){
    if (id === 'chat') return chat;
    if (id === 'chatdock') return dock;
    if (id === 'chatToggle') return toggle;
    if (id === 'ask') return askInput;
    return nodes[id] || (nodes[id] = bare(id));
  },
  createElement(tag){ return bare(tag); },
  addEventListener(){}, querySelector(){ return null; }, querySelectorAll(){ return []; },
  documentElement: { dataset: {} },
  body: { style: {}, classList: { add(){}, remove(){} } },
};
globalThis.localStorage = { getItem(){ return null; }, setItem(){} };
globalThis.sessionStorage = { getItem(){ return null; }, setItem(){} };
let asked = null;
globalThis.fetch = async (url, init) => {
  asked = { url: String(url), body: init.body ? JSON.parse(init.body) : null };
  return { ok: true, status: 200,
    headers: { get(k){ return String(k).toLowerCase() === 'content-type' ? 'application/json' : ''; } },
    json: async () => ({ ok: true, reply: '答' }) };
};
const ask = await import('file://' + process.env.JS_DIR + '/ask.js');
const out = {};

ask.addMsg('一', 'me');
out.atBottom = chat.scrollTop >= chat.scrollHeight - chat.clientHeight;
out.dockShown = dock.hidden === false;

chat.scrollHeight = 600; chat.scrollTop = 100;
ask.addMsg('二', 'me');
out.keptScroll = chat.scrollTop;

chat.scrollTop = 450;
ask.addMsg('三', 'me');
out.followedNearBottom = chat.scrollTop >= chat.scrollHeight - chat.clientHeight;

chat.scrollTop = 0;
ask.actions['ask:toggle-size'](toggle);
out.expanded = dock.expanded;
out.toggleText = toggle.textContent;
out.toggleAtBottom = chat.scrollTop >= chat.scrollHeight - chat.clientHeight;

ask.actions['ask:toggle-size'](toggle);
out.collapsed = dock.expanded === false;
out.backText = toggle.textContent;

await ask.doAsk('现在什么状态');
out.url = asked && asked.url;
out.engine = asked && asked.body && asked.body.engine;
console.log(JSON.stringify(out));
process.exit(0);
"""
    data = _node(script)
    assert data["atBottom"] is True, data
    assert data["dockShown"] is True, data
    assert data["keptScroll"] == 100, data
    assert data["followedNearBottom"] is True, data
    assert data["expanded"] is True, data
    assert data["toggleText"] == "收起", data
    assert data["toggleAtBottom"] is True, data
    assert data["collapsed"] is True, data
    assert data["backText"] == "展开", data
    assert data["url"] == "/api/ask", data
    assert data["engine"] == "deck", data


def test_music_anchor_hash_navigation_is_prevented():
    """P2：音乐条目 <a href="#"> 点击时不能改 hash / 回顶部。"""
    script = _DOM_STUB + _RESP + r"""
class FakeAudio {
  constructor(){ this._l = {}; this.paused = true; this.currentTime = 0; this.duration = 100; this.currentSrc = ''; }
  addEventListener(t, fn){ (this._l[t] = this._l[t] || []).push(fn); }
  load(){} removeAttribute(){} play(){ return Promise.resolve(); } pause(){ this.paused = true; }
}
globalThis.Audio = FakeAudio;
globalThis.location = { origin: 'https://deck.test', pathname: '/', search: '', hash: '', assign(){} };
globalThis.window = { location: globalThis.location, addEventListener(){}, open(){} };
globalThis.fetch = async () => { await new Promise((r) => setTimeout(r, 20)); return ok({ lines: [], tracks: [{ index: 1, dur: 100, arr: 0 }], total: 100, current_sec: 0, can_sync: true }); };
const player = await import('file://' + process.env.JS_DIR + '/player.js');
const ev = { prevented: false, preventDefault(){ this.prevented = true; } };
player.actions['player:play-music']({ dataset: { ref: 'm1', title: '歌', sub: '' } }, ev);
console.log(JSON.stringify({ prevented: ev.prevented }));
process.exit(0);
"""
    data = _node(script)
    assert data["prevented"] is True, data
