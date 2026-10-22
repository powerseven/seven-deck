from __future__ import annotations

import pytest

from seven_deck import users, vault


@pytest.fixture(autouse=True)
def isolated_users(tmp_path, monkeypatch):
    """每个测试用独立的账号库、会话密钥、凭据库，互不打扰真实数据。

    vault 的读写全在调用时取 `_VAULT_FILE`/`_KEY_FILE` 模块属性，patch 两个
    文件属性即可整体隔离；懒生成的密钥也会落在 tmp_path。
    """
    monkeypatch.setattr(users, "_USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(users, "_SESSION_FILE", tmp_path / "session.key")
    monkeypatch.setattr(vault, "_VAULT_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(vault, "_KEY_FILE", tmp_path / "vault.key")
    yield
