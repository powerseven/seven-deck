"""架构约束：main < 200 行、依赖单向、router 可独立挂载（AST 级检查）。"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from seven_deck.api import admin, auth, bookshelf, deck, health, media, music, pages, sso
from seven_deck.main import create_app

SRC = Path(__file__).resolve().parents[1] / "src" / "seven_deck"
ROUTERS = [health, auth, admin, deck, media, bookshelf, music, sso, pages]
LEGACY = {
    "users", "vault", "bookmarks", "annotations", "pages", "player", "plays",
    "inprogress", "watcher", "db", "audit", "netutil", "summaries", "family",
    "bindcheck", "publish_tokens", "registry", "probe", "favorites",
    "music_playlists", "sso", "ask", "book_session", "login_limit", "mcp_tools",
    "proxy", "websec", "models", "snapshot", "resumes",
}
CORE_ALLOWED = {"config", "security", "errors", "db", "logging"}


def _imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level:
            yield node.lineno, (node.module or ""), node.names
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name, []


def test_main_is_assembly_only():
    text = (SRC / "main.py").read_text(encoding="utf-8")
    assert len(text.splitlines()) < 200
    assert not re.search(r"@app\.(get|post|put|patch|delete|websocket)", text)
    tree = ast.parse(text)
    create = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "create_app")
    nested = [n for n in create.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]
    assert [n.name for n in nested] == ["lifespan"]


def test_every_router_mounts_standalone_and_serves():
    for module in ROUTERS:
        app = FastAPI()
        app.include_router(module.router)
        assert module.router.routes
        c = TestClient(app, raise_server_exceptions=False)
        for route in module.router.routes:
            path = re.sub(r"\{[^}]+\}", "missing", route.path)
            for method in sorted(route.methods or {"GET"}):
                if method in {"HEAD", "OPTIONS"}:
                    continue
                kwargs = {"json": {}} if method in {"POST", "PUT", "PATCH"} else {}
                r = c.request(method, path, follow_redirects=False, **kwargs)
                assert r.status_code < 500, (
                    module.__name__, method, path, r.status_code, r.text[:500]
                )


def test_api_only_depends_on_lower_layers():
    for path in (SRC / "api").glob("*.py"):
        for line, module, _names in _imports(path):
            if not module:
                continue
            root = module.split(".")[0]
            if root in LEGACY | {"main", "repository", "adapters"}:
                raise AssertionError(f"{path.name}:{line} imports upper/lower {module}")


def test_services_do_not_import_main_or_api():
    for path in (SRC / "services").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "from .. import main" not in text, path
        assert "from ..main" not in text, path
        assert "from .. import api" not in text, path
        assert "from ..api" not in text, path


def test_core_does_not_import_upper_layers():
    for path in (SRC / "core").glob("*.py"):
        for line, module, _names in _imports(path):
            root = module.split(".")[0]
            if path.name == "db.py" and module == "db":
                continue  # #9 数据层唯一实现；core/db 只 re-export
            if root in LEGACY - {"db"}:
                raise AssertionError(f"core/{path.name}:{line} imports upper {module}")


def test_no_wildcard_service_facade():
    for path in (SRC / "api").glob("*.py"):
        for line, module, names in _imports(path):
            if module and module.startswith("services"):
                assert not any(alias.name == "*" for alias in names), (path.name, line)
    assert not (SRC / "services" / "runtime.py").exists()


def test_api_has_no_legacy_module_calls():
    forbidden = {
        "users", "vault", "bm", "anns", "state_db", "user_repo",
        "EmbyAdapter", "AbsAdapter", "netutil", "book_session", "runtime",
    }
    for path in (SRC / "api").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        assert not (forbidden & names), (path.name, sorted(forbidden & names))


def test_main_builds_app():
    app = create_app(mcp_token="")
    assert app.title == "七小站"
