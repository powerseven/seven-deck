# -*- coding: utf-8 -*-
"""统一 api()（decisions/0086）：credentials、401、错误 toast、request id。"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
API = ROOT / "web" / "js" / "api.js"


def test_api_contract_by_node():
    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node")

    script = r"""
const calls = [];
const toast = {
  _text: '', className: '', dataset: {}, title: '',
  set textContent(v){ this._text = v; }, get textContent(){ return this._text; },
  classList: { add(){}, remove(){}, contains(){ return false; } },
  appendChild(child){ (this.children = this.children || []).push(child); },
  addEventListener(){},
};
const toastEls = { toast };
globalThis.document = {
  getElementById(id){ return toastEls[id] || null; },
  createElement(){ return { textContent: '', title: '', dataset: {}, addEventListener(){} }; },
};
let redirects = 0;
const loc = { pathname: '/', search: '', hash: '', _href: '' };
Object.defineProperty(loc, 'href', { get(){ return this._href; }, set(v){ redirects++; this._href = v; } });
globalThis.location = loc;
let response = null;
globalThis.fetch = async (url, init) => { calls.push({ url, init }); return response; };
const { api, ApiError } = await import(process.env.API_JS);

function resp(status, body, headers = {}) {
  return { ok: status >= 200 && status < 300, status,
    headers: { get(k){ return headers[k] ?? headers[k.toLowerCase()] ?? null; } },
    json: async () => body };
}

const out = {};
// JSON body + credentials/cache
response = resp(200, { ok: true });
await api('/api/x', { method: 'POST', body: { a: 1 } });
out.creds = calls[0].init.credentials;
out.cache = calls[0].init.cache;
out.ctype = calls[0].init.headers['Content-Type'];
out.jsonBody = calls[0].init.body;
// FormData 原样发送，不加强制 JSON 头
const fd = new FormData();
response = resp(200, { ok: true });
await api('/api/fd', { method: 'POST', body: fd });
out.fdIsForm = calls[1].init.body instanceof FormData;
out.fdNoJson = !calls[1].init.headers['Content-Type'];
// raw 返回 Response
response = resp(200, { ok: true });
out.raw = (await api('/api/raw', { raw: true })).status;
// 非 2xx：一次 toast，带 request id 短码与完整 data-request-id
response = resp(500, { error: 'boom', hint: '坏了' }, { 'X-Request-Id': 'req-abcdef123456' });
let err = null;
try { await api('/api/fail'); } catch (e) { err = e; }
out.errStatus = err && err.status;
out.requestId = err && err.requestId;
out.toastText = toast._text;
out.toastRid = (toast.children && toast.children[0] && toast.children[0].textContent) || '';
out.dataRid = toast.dataset.requestId;
// 无 request id 不抛解析异常
toast._text = ''; toast.children = [];
response = resp(502, { error: 'x' });
try { await api('/api/noid'); } catch (e) { err = e; }
out.noId = err && err.requestId;
// 401：只跳一次、不弹 toast
toast._text = ''; toast.children = [];
response = resp(401, { error: 'unauthorized' });
let e1 = null, e2 = null;
try { await api('/api/a'); } catch (e) { e1 = e; }
try { await api('/api/b'); } catch (e) { e2 = e; }
out.redirects = redirects;
out.href = loc._href;
out.unauth = e1 && e1.status;
out.toastAfter401 = toast._text;
console.log(JSON.stringify(out));
"""
    out = subprocess.run(
        [node, "--experimental-default-type=module", "-e", script],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "API_JS": str(API)},
    )
    assert out.returncode == 0, out.stderr or out.stdout
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data["creds"] == "same-origin"
    assert data["cache"] == "no-store"
    assert data["ctype"] == "application/json"
    assert json.loads(data["jsonBody"]) == {"a": 1}
    assert data["fdIsForm"] is True and data["fdNoJson"] is True
    assert data["raw"] == 200
    assert data["errStatus"] == 500
    assert data["requestId"] == "req-abcdef123456"
    assert "坏了" in data["toastText"]
    assert data["toastRid"] == "req-abcd"
    assert data["dataRid"] == "req-abcdef123456"
    assert data["noId"] == ""
    assert data["redirects"] == 1
    assert data["href"].startswith("/login?next=")
    assert data["unauth"] == 401
    assert data["toastAfter401"] == ""
