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


# ── 一句话加容器（0046 勘误）───────────────────────────────────────

def test_add_stack_intent():
    from seven_deck import ask as m

    assert m.parse_intent("帮我加一个 memos 容器")["kind"] == "add_stack"
    assert m.parse_intent("新建一个栈 uptime-kuma")["kind"] == "add_stack"
    assert m.parse_intent("现在跑着哪些容器")["kind"] == "stacks"
    assert m.parse_intent("打开 Kimi")["kind"] == "open"


def test_add_stack_flow_with_pasted_compose(stack_root):
    from seven_deck import ask as m

    out = asyncio.run(m.ask_rules(
        "加一个容器，叫 demo-web：\nservices:\n  web:\n    image: nginx:alpine\n"
    ))
    assert out["ok"] and out["pending"]
    assert "demo-web" in out["reply"]
    # 预览阶段绝不落盘
    assert not (stack_root / "demo-web").exists()

    # 真确认：走工具应用分支，落盘 + 重名拒绝仍生效
    pending = m._take_pending(out["pending"])
    step = pending["steps"][0]
    assert step["tool"] == "add_stack"
    done = asyncio.run(m._apply_step(step["tool"], step["args"], {}, "seven", "test", 1))
    assert done["ok"] and (stack_root / "demo-web" / "compose.yaml").exists()


def test_add_stack_flow_needs_name(caplog):
    from seven_deck import ask as m

    out = asyncio.run(m.ask_rules("加一个容器\nservices:\n  a:\n    image: b\n"))
    assert out["ok"] and not out["pending"] and "栈名" in out["reply"]


def test_add_stack_llm_draft(monkeypatch, stack_root):
    from seven_deck import ask as m

    monkeypatch.setattr(m, "llm_enabled", lambda: True)

    async def fake_chat(messages, tools=None, timeout=90.0):
        return {"choices": [{"message": {"content":
            '```json\n{"name":"memos","compose":"services:\\n  memos:\\n    image: neosmemo/memos:stable\\n    ports:\\n      - \\"${PORT:-5230}:5230\\"\\n"}\n```'
        }}]}

    monkeypatch.setattr(m, "llm_chat", fake_chat)
    out = asyncio.run(m.ask_rules("帮我加一个 memos 容器"))
    assert out["ok"] and out["pending"]
    assert "memos" in out["reply"] and "Dockge" in out["reply"]
    step = m._take_pending(out["pending"])["steps"][0]
    assert step["args"]["name"] == "memos" and "neosmemo/memos" in step["args"]["compose"]
    assert not (stack_root / "memos").exists()


def test_add_stack_llm_off(monkeypatch):
    from seven_deck import ask as m

    monkeypatch.setattr(m, "llm_enabled", lambda: False)
    out = asyncio.run(m.ask_rules("加一个容器 homeserver"))
    assert out["ok"] and not out["pending"] and "没接 LLM" in out["reply"]


def test_add_stack_confirm_end_to_end(stack_root):
    """确认链全走一遍：预览 → confirm() → 落盘 → 再确认一次报「已存在」。"""
    from seven_deck import ask as m

    out = asyncio.run(m.ask_rules(
        "加一个容器叫 deck-e2e：\nservices:\n  web:\n    image: nginx:alpine\n"))
    done = asyncio.run(m.confirm(out["pending"], user_name="seven"))
    assert done["ok"] and "改好了" in done["reply"]
    assert (stack_root / "deck-e2e" / "compose.yaml").exists()

    again = asyncio.run(m.ask_rules(
        "加一个容器叫 deck-e2e：\nservices:\n  web:\n    image: nginx:alpine\n"))
    dup = asyncio.run(m.confirm(again["pending"], user_name="seven"))
    assert not dup["ok"] and "已存在" in dup["reply"]


def test_list_stacks_accepts_compose_yml_variant(stack_root):
    from seven_deck import stacks

    (stack_root / "legacy-yml").mkdir()
    (stack_root / "legacy-yml" / "compose.yml").write_text(
        "services:\n  x:\n    image: busybox\n", encoding="utf-8")
    rows = {s["name"]: s for s in stacks.list_stacks()["stacks"]}
    assert "legacy-yml" in rows  # NAS 上有栈用 compose.yml，不能漏
    assert rows["legacy-yml"]["services"][0]["image"] == "busybox"
