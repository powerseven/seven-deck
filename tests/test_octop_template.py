"""Octop 家庭百科模板：占位符、话术、无秘密（decisions/0098）。"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "spec" / "octop" / "family-wiki"
FILES = ("SOUL.md", "system-prompt.md", "expert.template.json", "README.md", "verify.md")

SECRET = re.compile(r"fmcp_[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{10,}\.")
INTERNAL_IP = re.compile(r"\b(?:10\.\d{1,3}|127\.0\.0\.1|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.")


def test_all_template_files_exist():
    for name in FILES:
        assert (ROOT / name).is_file(), name


def test_expert_template_is_owner_only_and_no_forbidden_skills():
    data = json.loads((ROOT / "expert.template.json").read_text(encoding="utf-8"))
    assert data["is_owner"] is True
    assert data["is_shared"] is False
    assert data["visibility"] == "owner"
    assert data["memory"]["enabled"] is True
    assert data["skills"] == []
    connectors = data["mcp_servers"]
    assert len(connectors) == 1
    assert connectors[0]["visibility"] == "owner"
    assert connectors[0]["transport"] == "streamable_http"
    assert connectors[0]["oauth"] is False
    assert connectors[0]["headers"]["Authorization"].startswith("Bearer {{")
    assert data["response_rules"]["mixed_question_sections"] == ["家里的", "你的"]


def test_placeholders_present_and_no_real_secret():
    joined = "\n".join((ROOT / n).read_text(encoding="utf-8") for n in FILES)
    for placeholder in (
        "{{MEMBER_NAME}}", "{{MEMBER_SLUG}}", "{{MODEL}}",
        "{{FAMILY_MCP_URL}}", "{{FAMILY_MCP_TOKEN}}", "{{FAMILY_MCP_SERVER_NAME}}",
    ):
        assert placeholder in joined, placeholder
    assert not SECRET.search(joined)
    assert not INTERNAL_IP.search(joined)
    for bad in ("password=", "MCP_TOKEN=", "sk-"):
        assert bad not in joined


def test_persona_and_answer_rules():
    soul = (ROOT / "SOUL.md").read_text(encoding="utf-8")
    prompt = (ROOT / "system-prompt.md").read_text(encoding="utf-8")
    assert "INFJ" in soul
    for word in ("温和", "不编造", "只能查当前账号", "不下载", "不删除", "不执行命令"):
        assert word in soul
    assert "家里的：" in prompt and "你的：" in prompt
    for code in ("not_found", "not_bound", "index_stale", "degraded"):
        assert code in prompt
    assert "禁止 terminal/shell" in prompt
    assert "先查再答" in prompt or "先查再答" in soul


def test_verify_script_covers_acceptance_points():
    text = (ROOT / "verify.md").read_text(encoding="utf-8")
    for key in ("M1", "M2", "M3", "M4", "M5", "M6", "M7", "M8", "M9", "M10",
                "M11", "M12", "M13", "M14"):
        assert key in text
    assert "未执行" in text
