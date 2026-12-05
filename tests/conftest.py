from __future__ import annotations

import pytest

from seven_deck import db, users, vault


@pytest.fixture(autouse=True)
def isolated_users(tmp_path, monkeypatch):
    """每个测试用独立的账号库、会话密钥、凭据库，互不打扰真实数据。

    `db.db_path()` 优先读 `DECK_DB_PATH`，所以两个环境变量都要覆盖：只设
    `DECK_DATA_DIR` 时，CI/.env 继承来的 `DECK_DB_PATH` 会让测试直接迁移/写
    真实状态库（评审 P1-1）。同时在每个用例前后清掉 `db._ready` 路径缓存，
    避免不同 tmp_path 之间复用「已就绪」状态。
    """
    db.reset_cache()
    # 通知、提醒、对话记忆、写日志都落在 DECK_DATA_DIR，单测一律用临时目录
    monkeypatch.setenv("DECK_DATA_DIR", str(tmp_path))
    # 状态库也必须落在同一个 tmp_path，不能让 DECK_DB_PATH 从外部继承。
    monkeypatch.setenv("DECK_DB_PATH", str(tmp_path / "deck.db"))
    monkeypatch.setattr(users, "_USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(users, "_SESSION_FILE", tmp_path / "session.key")
    monkeypatch.setattr(users, "_TOKENS_FILE", tmp_path / "tokens.json")
    monkeypatch.setattr(vault, "_VAULT_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(vault, "_KEY_FILE", tmp_path / "vault.key")
    yield
    db.reset_cache()


@pytest.fixture(autouse=True)
def no_real_adapters(monkeypatch):
    """单测不打真网。

    其余适配器没配置时会立刻 `down()`（不发请求），但 NBA 有服务清单里的兜底
    地址（decisions/0028），在开发机上会真的去连 192.168.31.231——所以这里
    统一把它钉成离线。要测解析逻辑就走纯函数（tests/test_nba.py）。
    """
    from seven_deck.adapters.nba import NbaAdapter
    from seven_deck.models import AdapterResult

    async def _offline(self):
        return AdapterResult(name="nba", ok=False, error="unit tests: no network")

    monkeypatch.setattr(NbaAdapter, "run", _offline)
    yield


@pytest.fixture(autouse=True)
def no_real_services(monkeypatch):
    """单测不打真网：清空各服务的取数地址，适配器会立刻 down()。

    开发机上仓库根目录有 `.env`（会被加载），不清的话 `/api/deck` 会真的
    去连 NAS，一次 8 秒，还依赖网络。
    """
    from seven_deck import config

    # 指向一个必定连不上的端口：请求会立刻失败而不是等 8 秒，
    # 同时这些字段仍然「已配置」，不影响 search/sso 那些只关心配置形状的测试。
    for name in (
        "emby_url", "emby_public",
        "abs_url", "abs_public",
        "calibre_url", "calibre_public",
        "qb_url", "nba_url",
    ):
        monkeypatch.setattr(config.settings, name, "http://127.0.0.1:9")
    yield

