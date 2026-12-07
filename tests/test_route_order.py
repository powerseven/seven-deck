"""路由顺序：静态永远最后，具体路径不能被通配吞掉（decisions/0087）。"""

from __future__ import annotations

from seven_deck.main import create_app

from route_utils import api_routes, mounts, routes_of

app = create_app(mcp_token="")
ROUTES = api_routes(app)
PATHS = [r.path for r in ROUTES]


def _idx(path: str) -> int:
    return PATHS.index(path)


def test_openapi_and_abs_before_static_mount():
    all_routes = routes_of(app)
    mount_idx = all_routes.index(mounts(app)[0])
    paths = [getattr(r, "path", None) for r in all_routes]
    assert paths.index("/openapi.json") < mount_idx
    assert paths.index("/audiobookshelf") < mount_idx


def test_pages_specific_routes_before_wildcard():
    assert _idx("/api/pages") < _idx("/api/pages/{slug}")
    assert _idx("/api/pages/{slug}") < _idx("/api/pages-trash")


def test_music_specific_before_wildcards():
    assert _idx("/api/music/albums") < _idx("/api/music/albums/{album_id}")
    assert _idx("/api/music/artists") < _idx("/api/music/artists/{artist_id}/albums")
    assert _idx("/api/music/playlists") < _idx("/api/music/playlists/{name}")


def test_player_specific_before_wildcards():
    assert _idx("/api/player/history") < _idx("/api/player/{source}/{ref}")
    assert _idx("/api/player/{source}/{ref}/lyrics") < _idx("/api/player/{source}/{ref}")
    assert _idx("/api/player/{source}/{ref}") < _idx("/api/player/{source}/{ref}/{index}")


def test_bookshelf_candidates_before_wildcard():
    assert _idx("/api/bookshelf") < _idx("/api/bookshelf/candidates")
    assert _idx("/api/bookshelf/candidates") < _idx("/api/bookshelf/{book_id}")


def test_bindings_check_before_service_wildcard():
    assert _idx("/api/me/bindings/check") < _idx("/api/me/bindings/{svc}")
