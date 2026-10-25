"""0046：Dockge 工具（list_stacks / add_stack）——读扫目录、写只新建。"""

import asyncio
import os

import pytest


@pytest.fixture()
def stack_root(monkeypatch, tmp_path):
    (tmp_path / "emby").mkdir()
    (tmp_path / "emby" / "compose.yaml").write_text(
        "services:\n  emby:\n    image: emby/embyserver:latest\n    ports:\n      - '8096:8096'\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(os, "getenv", lambda k, d=None: tmp_path if k == "DOCKGE_STACKS_DIR" else os.environ.get(k, d))
    return tmp_path


def test_list_stacks_parses_compose(stack_root):
    from seven_deck import stacks

    out = stacks.list_stacks()
    assert out["ok"] and out["count"] >= 1
    row = next(s for s in out["stacks"] if s["name"] == "emby")
    assert row["services"][0]["image"].startswith("emby/")
    assert row["services"][0]["ports"] == ["8096:8096"]


def test_add_stack_writes_only_new(stack_root):
    from seven_deck import stacks

    ok = stacks.add_stack("demo-app", "services:\n  whoami:\n    image: traefik/whoami\n")
    assert ok["ok"]
    assert (stack_root / "demo-app" / "compose.yaml").read_text(encoding="utf-8").startswith("services:")

    dup = stacks.add_stack("demo-app", "services: {x: {image: y}}")
    assert not dup["ok"] and "已存在" in dup["error"]

    bad = stacks.add_stack("有中文", "services: {x: {image: y}}")
    assert not bad["ok"]

    empty = stacks.add_stack("really-good-name", "version: '3'\n")
    assert not empty["ok"] and "services" in empty["error"]


def test_tool_preview_then_apply(stack_root, monkeypatch):
    from seven_deck import mcp_tools

    compose = "services:\n  web:\n    image: nginx:alpine\n"
    preview = asyncio.run(mcp_tools.tool_add_stack("web-test", compose, apply=False))
    assert preview["ok"] and preview["preview"] and not (stack_root / "web-test").exists()

    done = asyncio.run(mcp_tools.tool_add_stack("web-test", compose, apply=True, actor="seven"))
    assert done["ok"]
    assert (stack_root / "web-test" / "compose.yaml").exists()

    listed = asyncio.run(mcp_tools.tool_list_stacks())
    assert any(s["name"] == "web-test" for s in listed["stacks"])


def test_intent_and_rule_reply(stack_root):
    from seven_deck import ask as m

    assert m.parse_intent("现在跑着哪些容器")["kind"] == "stacks"
    out = asyncio.run(m.ask_rules("看一下有哪些栈"))
    assert out["ok"] and "emby" in out["reply"]


def test_run_tool_add_stack_previews(stack_root):
    from seven_deck import ask as m

    out, token = asyncio.run(
        m._run_tool(None, "add_stack", {"name": "queue-test", "compose": "services: {a: {image: b}}"}, None, "s")
    )
    assert out.get("preview") and token
    assert not (stack_root / "queue-test").exists()
