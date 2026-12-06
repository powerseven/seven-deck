"""三套身份 × 全部 /api 路由的错误信封（A10/R5）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from seven_deck import users
from seven_deck.main import create_app

from route_utils import fill_path

MANIFEST = json.loads(
    (Path(__file__).parent / "fixtures" / "route_manifest.json").read_text(encoding="utf-8")
)
WRITE = {"POST", "PUT", "PATCH"}
EXEMPT = {"/api/health/sso", "/api/dl-auth"}


@pytest.fixture()
def identities():
    admin = users.add_user("env-admin", "pass123456", role="admin")
    member = users.add_user("env-member", "pass123456", role="member")
    return {
        "anon": "",
        "member": users.make_session(member["id"], users.session_epoch(member)),
        "admin": users.make_session(admin["id"], users.session_epoch(admin)),
    }


def test_every_4xx_api_response_is_envelope(identities):
    app = create_app(mcp_token="")
    failures = []
    for label, cookie in identities.items():
        for row in MANIFEST["deck"]:
            method, path = row["method"], row["path"]
            if not path.startswith("/api") or path in EXEMPT:
                continue
            client = TestClient(app, raise_server_exceptions=False)
            client.cookies.clear()
            headers = {"Origin": "http://testserver"}
            if cookie:
                headers["Cookie"] = f"deck_session={cookie}"
            kwargs = {"json": {}} if method in WRITE else {}
            resp = client.request(method, fill_path(path), headers=headers, follow_redirects=False, **kwargs)
            if resp.status_code < 400 or not resp.content:
                continue
            if not resp.headers.get("content-type", "").startswith("application/json"):
                continue
            body = resp.json()
            ok = (
                isinstance(body, dict)
                and set(body) == {"ok", "error", "request_id"}
                and set(body["error"]) == {"code", "message"}
                and body["request_id"] == resp.headers.get("x-request-id")
            )
            if not ok:
                failures.append(f"{label} {method} {path}: {body}")
    assert not failures, "\n".join(failures[:40])
