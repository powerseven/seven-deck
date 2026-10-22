from __future__ import annotations

import pytest

from seven_deck import users


@pytest.fixture(autouse=True)
def isolated_users(tmp_path, monkeypatch):
    """每个测试用独立的账号库与会话密钥，互不打扰真实数据。"""
    monkeypatch.setattr(users, "_USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(users, "_SESSION_FILE", tmp_path / "session.key")
    yield
