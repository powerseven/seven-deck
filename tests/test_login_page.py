"""登录页的前端可用性回归（decisions/0085）。

B-1：同一个内联脚本里重复 `const NEXT` 会让整段 JS 语法错误，
`submitForm` 未定义，真实用户点「登录」不发请求。这里用 Node 做语法检查
（镜像没有 node 时跳过），并钉住首次管理员的 10 位密码提示。
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from seven_deck.config import ROOT


def _login_html() -> str:
    return (ROOT / "web/login.html").read_text(encoding="utf-8")


def _inline_scripts(html: str) -> list[str]:
    return re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, re.S)


def test_login_page_has_single_next_and_admin_password_hint():
    html = _login_html()
    assert html.count("const NEXT =") == 1
    assert "管理员密码至少 10 位" in html
    assert "密码至少 4 位" not in html


def test_login_page_inline_js_parses(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不在镜像里，跳过 JS 语法检查")
    scripts = _inline_scripts(_login_html())
    assert scripts, "登录页没有内联脚本"
    for i, js in enumerate(scripts):
        target = tmp_path / f"login-{i}.js"
        target.write_text(js, encoding="utf-8")
        proc = subprocess.run(
            [node, "--check", str(target)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert proc.returncode == 0, proc.stderr
