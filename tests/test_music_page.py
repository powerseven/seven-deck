"""音乐页接口的回归测试（decisions/0077）。

重点不是覆盖业务细节，而是**拦住那一类「路由里用了变量却没定义」的错**：
0077 把 `user` 传进适配器时漏了三处赋值，线上表现是首页「音乐库连不上」，
单测却能全绿。这里把每个路由都打一遍，任何 NameError/签名错误都会 500。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from seven_deck import users, vault
from seven_deck.adapters import emby
from seven_deck.config import settings
from seven_deck.main import create_app

EMBY_UID = "emby-user-1"


@pytest.fixture()
def client(monkeypatch):
    users.add_user("melody", "pass123456")
    c = TestClient(create_app(mcp_token=""))
    c.__enter__()
    r = c.post("/api/login", json={"name": "melody", "password": "pass123456"})
    assert r.status_code == 200
    yield c
    c.__exit__(None, None, None)


def _fake_adapter(monkeypatch, expected_uid: str = EMBY_UID):
    async def albums(limit=120, start=0, sort="SortName", user_id=""):
        assert user_id == expected_uid, "必须按登录人的 Emby 身份取数"
        return [{"ref": "a1", "title": "专辑", "sub": "艺人", "year": 2000, "image": "", "count": 1}]

    async def artists(limit=120, user_id=""):
        assert user_id == expected_uid
        return [{"ref": "ar1", "title": "艺人", "sub": "艺人", "image": ""}]

    async def album(album_id, user_id=""):
        assert user_id == expected_uid
        return {"ref": album_id, "title": "专辑", "sub": "艺人", "image": "", "tracks": [], "count": 0}

    async def artist_albums(artist_id, limit=120, user_id=""):
        assert user_id == expected_uid
        return []

    async def search(q, limit=12, user_id=""):
        assert user_id == expected_uid
        return []

    async def recent(user_id="", limit=50):
        assert user_id == expected_uid
        return []

    async def user_info(user_id=""):
        return {"id": expected_uid, "name": "melody", "image": ""}

    for name, fn in {
        "music_albums": albums,
        "music_artists": artists,
        "music_album": album,
        "music_artist_albums": artist_albums,
        "music_search": search,
        "music_recent": recent,
        "music_user": user_info,
    }.items():
        monkeypatch.setattr(emby, name, fn)


def _bind(monkeypatch):
    monkeypatch.setattr(
        vault,
        "get_credential",
        lambda uid, svc: {"token_user_id": EMBY_UID} if svc == "emby" else None,
    )


def test_every_music_route_works_when_bound(client, monkeypatch):
    _bind(monkeypatch)
    _fake_adapter(monkeypatch)

    for path in [
        "/api/music/albums",
        "/api/music/artists",
        "/api/music/albums/a1",
        "/api/music/artists/ar1/albums",
        "/api/music/search?q=x",
        "/api/music/playlists",
        "/api/music/favorites",
        "/api/music/recent",
        "/api/music/context",
    ]:
        r = client.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code} {r.text[:200]}"


def test_unbound_user_is_blocked_when_no_family_library(client, monkeypatch):
    """没绑且没有家庭默认库 → 数据接口 403，页面显示绑定表单（P1-1）。"""
    monkeypatch.setattr(vault, "get_credential", lambda uid, svc: None)
    monkeypatch.setattr(settings, "emby_user", "", raising=False)
    _fake_adapter(monkeypatch)

    r = client.get("/api/music/albums")
    assert r.status_code == 403
    assert r.json()["error"]["code"] == "emby_not_bound"

    # context 例外：页面要靠它判断「没绑」并显示登录表单
    r = client.get("/api/music/context")
    assert r.status_code == 200
    body = r.json()
    assert body["bound"] is False
    assert body["default_used"] is False
    assert body["configured"] is False


def test_unbound_user_reads_family_default_library_when_configured(client, monkeypatch):
    """家庭默认库要真正贯通门禁与数据面，而不是只改 footer（P1-1）。"""
    monkeypatch.setattr(vault, "get_credential", lambda uid, svc: None)
    monkeypatch.setattr(settings, "emby_user", "family-default", raising=False)
    monkeypatch.setattr(settings, "emby_url", "http://emby.internal", raising=False)
    monkeypatch.setattr(settings, "emby_key", "key", raising=False)
    _fake_adapter(monkeypatch, expected_uid="family-default")

    for path in [
        "/api/music/albums",
        "/api/music/artists",
        "/api/music/albums/a1",
        "/api/music/artists/ar1/albums",
        "/api/music/search?q=x",
        "/api/music/recent",
    ]:
        r = client.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code} {r.text[:200]}"

    body = client.get("/api/music/context").json()
    assert body["bound"] is False
    assert body["default_used"] is True
    assert body["configured"] is True
    assert body["emby"]["id"] == "family-default"


def test_emby_outage_degrades_without_500(client, monkeypatch):
    """Emby 不可达时音乐接口只降级本块，绝不 500，也不把页面推回绑定门（MU4）。"""
    _bind(monkeypatch)
    monkeypatch.setattr(settings, "emby_url", "http://emby.invalid", raising=False)
    monkeypatch.setattr(settings, "emby_key", "key", raising=False)

    async def boom(*args, **kwargs):
        raise httpx.ConnectError("emby down")

    for name in (
        "music_albums", "music_artists", "music_album", "music_artist_albums",
        "music_search", "music_recent", "music_user",
    ):
        monkeypatch.setattr(emby, name, boom)

    for path, key in (
        ("/api/music/albums", "items"),
        ("/api/music/artists", "items"),
        ("/api/music/albums/a1", "album"),
        ("/api/music/artists/ar1/albums", "items"),
        ("/api/music/search?q=x", "items"),
        ("/api/music/recent", "items"),
    ):
        r = client.get(path)
        assert r.status_code == 200, f"{path} -> {r.status_code} {r.text[:200]}"
        body = r.json()
        assert body["ok"] is False, (path, body)
        assert body.get("retry") is True, (path, body)
        assert "ConnectError" in body["error"], (path, body)
        assert body.get(key) in ([], {}), (path, body)

    ctx = client.get("/api/music/context")
    assert ctx.status_code == 200
    body = ctx.json()
    assert body["ok"] is True
    assert body["bound"] is True and body["configured"] is True
    assert body["emby"] is None
    assert body["retry"] is True and "ConnectError" in body["error"]

    # 音乐库故障不能拖垮门户其它块。
    assert client.get("/api/deck").status_code == 200


def test_music_boot_keeps_gate_and_family_library_in_sync():
    """页面启动分支：家庭默认库可进；未配置/未绑定必须显示 gate，不能空库（P1-1）。"""
    node = shutil.which("node")
    if not node:  # pragma: no cover
        pytest.skip("没有 node")

    page = Path(__file__).resolve().parent.parent / "web" / "music.html"
    script = r"""
const fs = require('fs');
const page = fs.readFileSync(process.env.MUSIC_PAGE, 'utf8');
const scenarios = JSON.parse(process.env.MUSIC_SCENARIOS);
const AsyncFunction = Object.getPrototypeOf(async function(){}).constructor;

const lc = page.match(/async function loadContext\(\)\{[\s\S]*?\n\}/)[0];
const lcBody = lc.slice(lc.indexOf('{') + 1, lc.lastIndexOf('\n}'));
const bs = page.match(/async function boot\(\)\{[\s\S]*?\n\}/)[0];
const bootBody = bs.slice(bs.indexOf('{') + 1, bs.lastIndexOf('\n}'));

async function run(scenario) {
  const els = {
    foot: { textContent: '' },
    gErr: { textContent: '' },
    libErrMsg: { textContent: '' },
    gate: { classList: { toggle(on) { ctx.gate = !!on; } } },
    libErr: { classList: {
      add() { ctx.libErr = true; },
      remove() { ctx.libErr = false; },
    } },
  };
  const ctx = { gate: false, libErr: false, home: 0, playlists: 0, favorites: 0 };
  globalThis.$ = (id) => els[id];
  globalThis.api = async () => {
    if (scenario === null) throw new Error('network down');
    return scenario;
  };
  globalThis.showGate = (on) => { ctx.gate = !!on; };
  globalThis.showLibError = (msg) => {
    ctx.libErr = true; ctx.gate = false; els.libErrMsg.textContent = msg || '';
  };
  globalThis.hideLibError = () => { ctx.libErr = false; };
  globalThis.loadPlaylists = async () => { ctx.playlists += 1; };
  globalThis.loadFavSet = async () => { ctx.favorites += 1; };
  globalThis.loadHome = async () => { ctx.home += 1; };
  globalThis.loadContext = new AsyncFunction(lcBody);
  const boot = new AsyncFunction(bootBody);
  await boot();
  return {
    gate: ctx.gate,
    libErr: ctx.libErr,
    home: ctx.home,
    playlists: ctx.playlists,
    favorites: ctx.favorites,
    foot: els.foot.textContent,
    error: els.gErr.textContent,
    libError: els.libErrMsg.textContent,
  };
}

(async () => {
  const out = [];
  for (const scenario of scenarios) out.push(await run(scenario));
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""
    scenarios = [
        {"ok": True, "bound": False, "default_used": True, "configured": True},
        {"ok": True, "bound": False, "default_used": True, "configured": False},
        {"ok": True, "bound": False, "default_used": False, "configured": True},
        {"ok": True, "bound": True, "default_used": False, "configured": True,
         "emby": {"name": "Melody"}},
        {"ok": False, "error": "取不到音乐库：ConnectError", "retry": True,
         "bound": True, "configured": True, "default_used": False},
        {"ok": True, "error": "取不到音乐库：ConnectError", "retry": True,
         "bound": True, "configured": True, "default_used": False},
        None,
    ]
    out = subprocess.run(
        [node, "-e", script],
        capture_output=True, text=True, timeout=60,
        env={**os.environ, "MUSIC_PAGE": str(page),
             "MUSIC_SCENARIOS": json.dumps(scenarios)},
    )
    assert out.returncode == 0, out.stderr or out.stdout
    data = json.loads(out.stdout.strip().splitlines()[-1])
    assert data[0]["gate"] is False and data[0]["home"] == 1, data[0]
    assert data[0]["foot"] == "家庭默认库（未绑定 Emby）", data[0]
    assert data[1]["gate"] is True and data[1]["home"] == 0, data[1]
    assert "配置" in data[1]["error"], data[1]
    assert data[2]["gate"] is True and data[2]["home"] == 0, data[2]
    assert data[3]["gate"] is False and data[3]["home"] == 1, data[3]
    assert data[3]["foot"] == "Emby · Melody", data[3]
    # 上游 500 / context error / 网络断：显示「音乐库连不上」+ 重试，不是 gate。
    for row in data[4:]:
        assert row["gate"] is False and row["libErr"] is True, row
        assert row["home"] == 0 and "连不上" in row["foot"], row
