"""运行时路由枚举工具（兼容 FastAPI 的 lazy `_IncludedRouter`）。"""

from __future__ import annotations

import re

from fastapi.routing import APIRoute, APIWebSocketRoute
from starlette.routing import Mount


def walk(routes):
    for route in routes:
        if isinstance(route, (APIRoute, APIWebSocketRoute, Mount)):
            yield route
        original = getattr(route, "original_router", None)
        if original is not None:
            yield from walk(original.routes)
            continue
        inner = getattr(route, "routes", None)
        if inner:
            yield from walk(inner)


def routes_of(app):
    return list(walk(app.routes))


def api_routes(app):
    return [r for r in routes_of(app) if isinstance(r, APIRoute)]


def websocket_routes(app):
    return [r for r in routes_of(app) if isinstance(r, APIWebSocketRoute)]


def mounts(app):
    return [r for r in routes_of(app) if isinstance(r, Mount)]


_PLACEHOLDERS = {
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


def fill_path(path: str) -> str:
    return re.sub(
        r"\{([^}]+)\}",
        lambda m: _PLACEHOLDERS.get(m.group(1), "x"),
        path,
    )
