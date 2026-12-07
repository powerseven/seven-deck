"""从基线 checkout 生成路由安全网清单（CI 只读，不自动改写）。

用法（在基线 worktree 根目录、PYTHONPATH 指向该 worktree 的 src）：

    PYTHONPATH=$PWD/src uv run python tests/tools/gen_route_manifest.py \
        --out tests/fixtures/route_manifest.json

清单记录 112 条 deck 路由在 anon / member / admin 三套身份下的状态码与
200 JSON 响应关键字段；`generated_from` 取当前 checkout 的 git commit，
不硬编码版本号。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

WRITE = {"POST", "PUT", "PATCH"}
PLACEHOLDERS = {
    "rest:path": "x",
    "source": "emby",
    "ref": "missing",
    "index": "0",
    "book_id": "book-1",
    "svc": "calibre",
    "slug": "smoke-page",
    "lid": "missing",
    "uid": "smoke-user",
    "bid": "missing",
    "tid": "missing",
    "token_id": "missing",
    "trashed": "missing",
    "album_id": "missing",
    "artist_id": "missing",
    "name": "missing",
    "other": "smoke-user",
}


def _git_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _fill(path: str) -> str:
    return re.sub(r"\{([^}]+)\}", lambda m: PLACEHOLDERS.get(m.group(1), "x"), path)


def _keys(value: object) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    for key, item in value.items():
        if isinstance(item, dict):
            out[key] = sorted(item)[:40]
        elif isinstance(item, list) and item and isinstance(item[0], dict):
            out[key] = sorted(item[0])[:60]
        else:
            out[key] = None
    return out


def _walk(routes):
    from fastapi.routing import APIRoute
    from starlette.routing import Mount

    for route in routes:
        if isinstance(route, (APIRoute, Mount)):
            yield route
        original = getattr(route, "original_router", None)
        if original is not None:
            yield from _walk(original.routes)
            continue
        inner = getattr(route, "routes", None)
        if inner:
            yield from _walk(inner)


def generate() -> dict:
    tmp = tempfile.mkdtemp(prefix="deck-manifest-")
    os.environ["DECK_DATA_DIR"] = tmp
    os.environ["DECK_DB_PATH"] = os.path.join(tmp, "deck.db")
    os.environ["WATCH_OFF"] = "1"
    os.environ["DECK_DL_TTL_DAYS"] = "0"
    os.environ["MCP_TOKEN"] = ""
    os.environ["DECK_INSECURE"] = "0"
    os.environ["DECK_COOKIE_SPLIT"] = "1"

    from fastapi.routing import APIRoute
    from fastapi.testclient import TestClient
    from seven_deck import db, users
    from seven_deck.config import settings

    db.reset_cache()
    db.initialize()
    # 书架/选书需要一张可读的 metadata.db；用测试 fixture 生成，不连生产库。
    import importlib.util

    fixture_path = Path(__file__).resolve().parents[1] / "fixtures" / "make_calibre_metadata.py"
    spec = importlib.util.spec_from_file_location("_calibre_meta_fixture", fixture_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    metadata_db = module.build_metadata_db(Path(tmp) / "calibre" / "metadata.db")
    admin = users.add_user("smoke-admin", "pass123456", role="admin")
    member = users.add_user("smoke-member", "pass123456", role="member")
    for name in (
        "emby_url", "emby_public", "abs_url", "abs_public", "calibre_url",
        "calibre_public", "reader_url", "ting_url", "pod_url",
        "qb_url", "nba_url", "mp_url", "mp_public",
        "hermes_url", "hermes_gateway_url", "octop_url", "llm_base_url",
        "pdf_url", "lucky_url", "dsm_url", "dockge_url", "weknora_url",
    ):
        if hasattr(settings, name):
            setattr(settings, name, "http://127.0.0.1:9")
    settings.calibre_metadata_db = str(metadata_db)
    settings.mcp_token = ""
    settings.cookie_split = True
    settings.sso_ttl = 900
    settings.insecure = False

    # 清单只冻结 deck 自己的路由形状，不依赖局域网里服务是否在线。
    # 不 patch 的话 /api/health/services 会真的去探 services.yaml 的地址，
    # 生成结果随环境漂移（2026-12-07 评审 P3-2 复跑时命中过真实内网）。
    from seven_deck.services import health as health_svc

    health_svc.health_targets = lambda: {}

    from seven_deck.main import create_app

    app = create_app(mcp_token="")
    cookies = {
        "anon": "",
        "member": users.make_session(member["id"], users.session_epoch(member)),
        "admin": users.make_session(admin["id"], users.session_epoch(admin)),
    }
    deck = []
    for route in _walk(app.routes):
        if not isinstance(route, APIRoute) or route.path.startswith("/audiobookshelf"):
            continue
        if route.path == "/openapi.json":
            continue
        for method in sorted(route.methods or set()):
            if method in {"HEAD", "OPTIONS"}:
                continue
            row = {"method": method, "path": route.path, "status": {}, "keys": {}}
            for label, cookie in cookies.items():
                client = TestClient(app, raise_server_exceptions=False)
                client.cookies.clear()
                headers = {"Origin": "http://testserver"}
                if cookie:
                    headers["Cookie"] = f"deck_session={cookie}"
                kwargs = {"json": {}} if method in WRITE else {}
                resp = client.request(
                    method, _fill(route.path), headers=headers,
                    follow_redirects=False, **kwargs,
                )
                row["status"][label] = resp.status_code
                if resp.status_code == 200 and resp.headers.get(
                    "content-type", ""
                ).startswith("application/json"):
                    try:
                        row["keys"][label] = _keys(resp.json())
                    except ValueError:
                        row["keys"][label] = {}
            deck.append(row)

    # ABS 是反代适配（proxy.mount），不是 FastAPI APIRoute；同样冻结三套身份
    # 的状态码。上游指向死端口时登录态应为 502（deck 自己的 401 在转发前）。
    abs_rows = []
    for path in ("/audiobookshelf", "/audiobookshelf/{rest:path}"):
        methods = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
        row = {"path": path, "methods": methods, "status": {}, "keys": {}}
        for label, cookie in cookies.items():
            row["status"][label] = {}
            row["keys"][label] = {}
            for method in methods:
                client = TestClient(app, raise_server_exceptions=False)
                client.cookies.clear()
                headers = {"Origin": "http://testserver"}
                if cookie:
                    headers["Cookie"] = f"deck_session={cookie}"
                kwargs = {"json": {}} if method in WRITE else {}
                resp = client.request(
                    method, _fill(path), headers=headers,
                    follow_redirects=False, **kwargs,
                )
                row["status"][label][method] = resp.status_code
                if resp.status_code == 200 and resp.headers.get(
                    "content-type", ""
                ).startswith("application/json"):
                    try:
                        row["keys"][label][method] = _keys(resp.json())
                    except ValueError:
                        pass
        abs_rows.append(row)

    return {
        "generated_from": _git_commit(),
        "identities": ["anon", "member", "admin"],
        "excluded": ["/openapi.json"],
        "deck": deck,
        "abs": abs_rows,
        "websockets": ["/audiobookshelf/socket.io/{rest:path}", "/socket.io/{rest:path}"],
        "mounts": ["/"],
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()
    data = generate()
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


if __name__ == "__main__":
    main()
