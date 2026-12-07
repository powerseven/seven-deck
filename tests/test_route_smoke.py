"""三套身份 × 全部路由的冒烟安全网（decisions/0087）。

manifest 来自基线（生成时固定）：每条 method+path 冻结 anon/member/admin 的
状态码与 200 JSON 顶层关键字段。行为漂移必须在这里失败，而不是只保证
「没有 500」。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.config import settings
from seven_deck.main import create_app

from route_utils import fill_path

MANIFEST = json.loads(
    (Path(__file__).parent / "fixtures" / "route_manifest.json").read_text(encoding="utf-8")
)
IDENTITIES = ("anon", "member", "admin")
WRITE = {"POST", "PUT", "PATCH"}


def _login_cookie(user: dict) -> str:
    return users.make_session(user["id"], users.session_epoch(user))


@pytest.fixture()
def identities():
    admin = users.add_user("smoke-admin", "pass123456", role="admin")
    member = users.add_user("smoke-member", "pass123456", role="member")
    return {
        "anon": "",
        "member": _login_cookie(member),
        "admin": _login_cookie(admin),
    }


def _offline(monkeypatch):
    """与基线生成器一致：所有上游指向死端口，避免网络差异影响状态码。"""
    for name in (
        "emby_url", "emby_public", "abs_url", "abs_public", "calibre_url",
        "calibre_public", "qb_url", "nba_url", "mp_url", "mp_public",
        "hermes_url", "hermes_gateway_url", "octop_url", "llm_base_url",
        "pdf_url", "lucky_url", "dsm_url", "dockge_url", "weknora_url",
    ):
        if hasattr(settings, name):
            monkeypatch.setattr(settings, name, "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "mcp_token", "")
    monkeypatch.setattr(settings, "watch_off", True)
    monkeypatch.setattr(settings, "dl_ttl_days", 0)


def test_route_matrix_matches_baseline(identities, calibre_metadata, monkeypatch):
    _offline(monkeypatch)
    app = create_app(mcp_token="")
    failures: list[str] = []
    for label in IDENTITIES:
        cookie = identities[label]
        for row in MANIFEST["deck"]:
            method, path = row["method"], row["path"]
            client = TestClient(app, raise_server_exceptions=False)
            client.cookies.clear()
            headers = {"Origin": "http://testserver"}
            if cookie:
                headers["Cookie"] = f"deck_session={cookie}"
            kwargs = {"json": {}} if method in WRITE else {}
            resp = client.request(
                method, fill_path(path), headers=headers, follow_redirects=False, **kwargs
            )
            expected = row["status"][label]
            if resp.status_code != expected:
                failures.append(
                    f"{label} {method} {path}: {resp.status_code} != {expected} {resp.text[:200]}"
                )
                continue
            expected_keys = row["keys"].get(label) or {}
            if resp.status_code == 200 and expected_keys:
                body = resp.json()
                assert isinstance(body, dict), (label, method, path, body)
                missing = set(expected_keys) - set(body)
                if missing:
                    failures.append(
                        f"{label} {method} {path}: 缺关键字段 {sorted(missing)}"
                    )
            if resp.status_code >= 500:
                failures.append(f"{label} {method} {path}: 5xx {resp.status_code}")

    # ABS 是反代适配（proxy.mount），不是 APIRoute；同样逐方法 × 身份比对。
    # 上游离线时登录态应稳定为 502，这是 manifest 从基线冻结的协议结果，
    # 不是本次重构新增的 5xx；匿名态仍必须是 deck 自己的 401。
    for row in MANIFEST["abs"]:
        path = row["path"]
        for label in IDENTITIES:
            cookie = identities[label]
            for method in row["methods"]:
                client = TestClient(app, raise_server_exceptions=False)
                client.cookies.clear()
                headers = {"Origin": "http://testserver"}
                if cookie:
                    headers["Cookie"] = f"deck_session={cookie}"
                kwargs = {"json": {}} if method in WRITE else {}
                resp = client.request(
                    method, fill_path(path), headers=headers,
                    follow_redirects=False, **kwargs,
                )
                expected = row["status"][label][method]
                if resp.status_code != expected:
                    failures.append(
                        f"{label} {method} {path} (ABS): {resp.status_code} != {expected} "
                        f"{resp.text[:200]}"
                    )
                    continue
                expected_keys = row["keys"][label].get(method) or {}
                if resp.status_code == 200 and expected_keys:
                    body = resp.json()
                    assert isinstance(body, dict), (label, method, path, body)
                    missing = set(expected_keys) - set(body)
                    if missing:
                        failures.append(
                            f"{label} {method} {path} (ABS): 缺关键字段 {sorted(missing)}"
                        )
    assert not failures, "\n".join(failures[:40])
