from __future__ import annotations

import pytest

from seven_deck import annotations, bookmarks, summaries, users, vault


@pytest.fixture(autouse=True)
def isolated_users(tmp_path, monkeypatch):
    """每个测试用独立的账号库、会话密钥、凭据库，互不打扰真实数据。

    vault 的读写全在调用时取 `_VAULT_FILE`/`_KEY_FILE` 模块属性，patch 两个
    文件属性即可整体隔离；懒生成的密钥也会落在 tmp_path。
    """
    # 通知、提醒、对话记忆、写日志都落在 DECK_DATA_DIR，单测一律用临时目录
    monkeypatch.setenv("DECK_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(users, "_USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(users, "_SESSION_FILE", tmp_path / "session.key")
    monkeypatch.setattr(users, "_TOKENS_FILE", tmp_path / "tokens.json")
    monkeypatch.setattr(vault, "_VAULT_FILE", tmp_path / "vault.json")
    monkeypatch.setattr(vault, "_KEY_FILE", tmp_path / "vault.key")
    # 这几个模块在 import 时就把 data_dir() 固化成了模块级路径；不 patch 会写仓库 .data。
    monkeypatch.setattr(bookmarks, "_FILE", tmp_path / "bookmarks.json")
    monkeypatch.setattr(annotations, "_FILE", tmp_path / "annotations.json")
    monkeypatch.setattr(summaries, "_FILE", tmp_path / "summaries.json")
    yield


@pytest.fixture(autouse=True)
def default_csrf_origin(monkeypatch):
    """P0（decisions/0084）：Cookie + 非安全方法缺 Origin 时 fail-closed。

    现有用例大量是「已登录 client 直接 POST」。给 TestClient 统一带上同源
    Origin，等价于浏览器行为；要测缺失头的用例显式删掉这个默认头。
    不把生产逻辑改成「测试 Host 放行」。
    """
    from fastapi.testclient import TestClient

    original = TestClient.__init__

    def _init(self, *args, **kwargs):
        original(self, *args, **kwargs)
        if "origin" not in self.headers:
            self.headers["origin"] = "http://testserver"

    monkeypatch.setattr(TestClient, "__init__", _init)
    yield


@pytest.fixture(autouse=True)
def reset_login_limiter():
    """登录限流是进程内单例；每个测试清空，避免用例之间串桶。"""
    from seven_deck.login_limit import limiter

    limiter.clear()
    yield
    limiter.clear()


@pytest.fixture(autouse=True)
def secure_defaults(monkeypatch):
    """测试默认口径：校验证书、Cookie 拆分开启、清理目录不指向仓库。"""
    from seven_deck.config import settings

    monkeypatch.setattr(settings, "insecure", False)
    monkeypatch.setattr(settings, "cookie_split", True)
    monkeypatch.setattr(settings, "sso_ttl", 900)
    monkeypatch.setattr(settings, "dl_ttl_days", 7)
    monkeypatch.setattr(settings, "dl_dir", "")
    yield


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

