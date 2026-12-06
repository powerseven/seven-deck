# -*- coding: utf-8 -*-
"""团队动态（门户聚合）：更新时间、空态兜底、权限不放大。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app


def _client(role: str = "admin") -> tuple[TestClient, dict]:
    user = users.add_user(f"team-{role}", "pass123456", role=role)
    c = TestClient(create_app(mcp_token=""))
    c.__enter__()
    h = {"Cookie": f"deck_session={users.make_session(user['id'], users.session_epoch(user))}"}
    return c, h


def test_team_feed_parses_files_and_exposes_updated_at(tmp_path, monkeypatch):
    monkeypatch.setenv("DECK_TEAM_DIR", str(tmp_path))
    (tmp_path / "current.md").write_text(
        "# 当前\n\n## 在做\n| 成员 | 事情 |\n| --- | --- |\n| 阿七 | 统一账号 |\n\n"
        "## 待办\n- [ ] 写测试\n- [x] 读代码\n\n## 阻塞\n- 无\n",
        encoding="utf-8",
    )
    (tmp_path / "decisions.md").write_text(
        "## 2026-12-01 统一账号\n说明\n## 2026-12-02 音乐\n说明\n",
        encoding="utf-8",
    )
    c, h = _client("admin")
    try:
        body = c.get("/api/team-feed", headers=h).json()
        assert body["ok"] is True
        assert body["updated_at"]
        assert body["current"]["doing"] == "阿七 · 统一账号"
        assert body["current"]["todo"] == ["写测试", "读代码"]
        assert body["current"]["blocked"] == ""
        assert [x["title"] for x in body["decisions"]] == ["音乐", "统一账号"]
    finally:
        c.__exit__(None, None, None)


def test_team_feed_missing_files_is_empty_not_500(tmp_path, monkeypatch):
    monkeypatch.setenv("DECK_TEAM_DIR", str(tmp_path / "missing"))
    c, h = _client("admin")
    try:
        r = c.get("/api/team-feed", headers=h)
        assert r.status_code == 200
        body = r.json()
        assert body["decisions"] == []
        assert body["current"]["doing"] == ""
        assert body["updated_at"] == ""
    finally:
        c.__exit__(None, None, None)


def test_team_feed_is_admin_only(tmp_path, monkeypatch):
    monkeypatch.setenv("DECK_TEAM_DIR", str(tmp_path))
    admin, _ = _client("admin")  # 先建管理员，第二个人才是普通成员
    admin.__exit__(None, None, None)
    c, h = _client("member")
    try:
        assert c.get("/api/team-feed", headers=h).status_code == 403
    finally:
        c.__exit__(None, None, None)
