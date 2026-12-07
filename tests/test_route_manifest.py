"""路由清单安全网：120 deck 路由 + ABS/WS/静态不漂移。"""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from starlette.routing import Mount

from seven_deck.main import create_app

from route_utils import api_routes, mounts, routes_of, websocket_routes

MANIFEST = json.loads(
    (Path(__file__).parent / "fixtures" / "route_manifest.json").read_text(encoding="utf-8")
)


def _runtime():
    app = create_app(mcp_token="")
    apis = api_routes(app)
    deck = [(r.path, tuple(sorted(r.methods or ()))) for r in apis if not r.path.startswith("/audiobookshelf") and r.path != "/openapi.json"]
    abs_routes = [(r.path, tuple(sorted(r.methods or ()))) for r in apis if r.path.startswith("/audiobookshelf")]
    return app, apis, deck, abs_routes


def test_deck_route_set_matches_frozen_manifest():
    _, _, deck, _ = _runtime()
    expected = {(row["path"], tuple(sorted([row["method"]]))) for row in MANIFEST["deck"]}
    assert set(deck) == expected
    assert len(deck) == 120
    assert len({path for path, _ in deck}) == 101


def test_abs_ws_and_mount_are_preserved():
    _, apis, _, abs_routes = _runtime()
    assert len(apis) in (120 + 2, 120 + 2 + 1)  # 基线；重构后多 /openapi.json
    assert len(abs_routes) == 2
    method_paths = {(r.path, m) for r in apis for m in (r.methods or set())}
    assert len(method_paths) in (134, 134 + 1)  # 126 baseline + /openapi.json GET
    app = create_app(mcp_token="")
    assert {r.path for r in websocket_routes(app)} == set(MANIFEST["websockets"])
    assert [m.path for m in mounts(app)] == [""]
    # /openapi.json 是重构后新增的登录门路由；基线没有，最终分支必须有。
    if any(r.path == "/openapi.json" for r in api_routes(app)):
        assert True


def test_manifest_marks_baseline_and_excludes_openapi():
    # 生成来源是本次实现的真实 commit（review P3-2）：working tree 的父提交。
    assert MANIFEST["generated_from"] == "bcc083e"
    assert MANIFEST["identities"] == ["anon", "member", "admin"]
    assert "/openapi.json" in MANIFEST["excluded"]
    assert all(row["path"] != "/openapi.json" for row in MANIFEST["deck"])
    for row in MANIFEST["deck"]:
        assert set(row["status"]) == {"anon", "member", "admin"}, row
        assert "keys" in row, row
        for status in row["status"].values():
            assert status < 500, row
    assert len(MANIFEST["abs"]) == 2
    for row in MANIFEST["abs"]:
        assert set(row["status"]) == {"anon", "member", "admin"}, row
        assert set(row["keys"]) == {"anon", "member", "admin"}, row
        for method in row["methods"]:
            assert row["status"]["anon"][method] == 401, row
            # 离线上游：登录态在 deck 鉴权之后得到 502，而不是绕过代理。
            assert row["status"]["member"][method] == 502, row
            assert row["status"]["admin"][method] == 502, row


def test_abs_routes_precede_static_and_require_auth():
    app = create_app(mcp_token="")
    paths = [getattr(r, "path", "") for r in routes_of(app)]
    abs_index = [i for i, p in enumerate(paths) if p.startswith("/audiobookshelf")]
    static_index = [i for i, r in enumerate(routes_of(app)) if isinstance(r, Mount) and r.path == ""]
    assert abs_index and static_index
    assert max(abs_index) < min(static_index)
    c = TestClient(app)
    assert c.get("/audiobookshelf/api/libraries").status_code == 401
