"""新分层不允许 `except Exception: pass`，也不允许宽泛且无日志的吞异常。"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src" / "seven_deck"


def _is_broad(node: ast.ExceptHandler) -> bool:
    return node.type is None or (
        isinstance(node.type, ast.Name) and node.type.id in {"Exception", "BaseException"}
    )


def _logs_or_raises(nodes: list[ast.stmt]) -> bool:
    for node in nodes:
        if isinstance(node, ast.Raise):
            return True
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call):
                continue
            func = inner.func
            if isinstance(func, ast.Attribute) and func.attr in {
                "warning", "info", "error", "exception", "debug", "critical",
            }:
                return True
            if isinstance(func, ast.Name) and func.id == "print":
                return True
    return False


def _handlers(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and _is_broad(node):
            if len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                yield node.lineno, "silent"
            elif not _logs_or_raises(node.body):
                yield node.lineno, "unlogged"


def test_new_layers_have_no_silent_or_unlogged_broad_exception():
    hits = []
    for sub in ("core", "api", "services"):
        for path in sorted((SRC / sub).glob("*.py")):
            for line, kind in _handlers(path):
                hits.append(f"{path.relative_to(SRC)}:{line}:{kind}")
    assert not hits, hits
