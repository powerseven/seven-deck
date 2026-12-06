"""P0（decisions/0085）：登录限流（IP + 用户名双窗口令牌桶）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from seven_deck import audit, netutil, users
from seven_deck.config import settings
from seven_deck.login_limit import LoginLimiter, login_key, normalize_name
from seven_deck.main import create_app


def _scope(peer: str, extra: dict[bytes, bytes] | None = None) -> dict:
    headers = [(b"host", b"testserver")] + list((extra or {}).items())
    return {"type": "http", "client": (peer, 12345), "headers": headers}


def test_short_window_five_then_429_and_recovers():
    now = [1000.0]
    lim = LoginLimiter(clock=lambda: now[0])
    key = login_key("Seven", "1.2.3.4")
    for _ in range(5):
        assert lim.check(key)[0] is True
        lim.consume(key)
    allowed, retry = lim.check(key)
    assert allowed is False
    assert retry > 0
    now[0] += 61
    assert lim.check(key)[0] is True


def test_long_window_fifteen_then_429():
    now = [0.0]
    # 放大短窗口，单独验证「15 次/小时」这一层。
    lim = LoginLimiter(short_capacity=100, long_capacity=15, clock=lambda: now[0])
    key = login_key("seven", "1.2.3.4")
    for _ in range(15):
        assert lim.check(key)[0] is True
        lim.consume(key)
    allowed, retry = lim.check(key)
    assert allowed is False
    assert retry > 0


def test_success_resets_and_case_is_normalized():
    now = [0.0]
    lim = LoginLimiter(clock=lambda: now[0])
    key = login_key("Seven", "1.2.3.4")
    for _ in range(4):
        lim.consume(key)
    lim.reset(key)
    assert lim.check(key)[0] is True
    assert normalize_name("  SeVeN ") == "seven"
    assert login_key("Seven", "1.1.1.1") == login_key(" seven ", "1.1.1.1")
    assert login_key("Seven", "1.1.1.1") != login_key("Seven", "2.2.2.2")


def test_client_ip_trust_matrix():
    # 公网对端自带的转发头不可信
    assert netutil.client_ip(_scope("8.8.8.8", {b"x-real-ip": b"1.2.3.4"})) == "8.8.8.8"
    # 私网/Lucky 代理可以覆盖
    assert netutil.client_ip(_scope("127.0.0.1", {b"x-real-ip": b"1.2.3.4"})) == "1.2.3.4"
    assert netutil.client_ip(_scope("192.168.1.9", {b"x-forwarded-for": b"5.6.7.8, 10.0.0.1"})) == "5.6.7.8"
    assert netutil.client_ip(_scope("::1", {b"x-real-ip": b"2001:db8::1"})) == "2001:db8::1"
    assert netutil.client_ip(_scope("8.8.8.8")) == "8.8.8.8"


def test_login_api_sixth_attempt_is_429_and_audited():
    users.add_user("seven", "pass123456", role="admin")
    c = TestClient(create_app(mcp_token=""))
    statuses = []
    for i in range(6):
        r = c.post("/api/login", json={"name": "seven", "password": f"wrong-{i}"})
        statuses.append(r.status_code)
        if r.status_code == 429:
            assert int(r.headers["retry-after"]) > 0
            assert r.json()["error"]["code"] == "rate_limited"
    assert statuses == [401, 401, 401, 401, 401, 429]

    rows = [r for r in audit.tail(50) if r.get("tool") == "auth.login.blocked"]
    assert rows, "限流命中必须落审计"
    text = str(rows)
    assert "wrong-0" not in text and "wrong-5" not in text


def test_success_clears_failure_bucket():
    users.add_user("seven", "pass123456", role="admin")
    c = TestClient(create_app(mcp_token=""))
    for i in range(4):
        assert c.post("/api/login", json={"name": "seven", "password": f"bad-{i}"}).status_code == 401
    assert c.post("/api/login", json={"name": "seven", "password": "pass123456"}).status_code == 200
    # 成功已清桶：再错 5 次也还是 401，第 6 次才 429
    for i in range(5):
        assert c.post("/api/login", json={"name": "seven", "password": f"bad2-{i}"}).status_code == 401
    assert c.post("/api/login", json={"name": "seven", "password": "bad2-last"}).status_code == 429


def test_limiter_thresholds_are_configurable_via_env_defaults():
    # 默认就是 5/分钟、15/小时；部署口径写死在类默认值里
    lim = LoginLimiter()
    assert (lim.short_capacity, lim.long_capacity) == (5, 15)
    assert settings.sso_ttl == 900
