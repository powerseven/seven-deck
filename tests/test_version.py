# -*- coding: utf-8 -*-
"""构建身份与 /api/version（decisions/0086）：取不到就 null，不编造。"""

from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

import seven_deck.main as main
from seven_deck.buildinfo import BuildInfo, format_build_identity, resolve_build_info

COMMIT = "05349a20a4441f0630d2bac3e177b0299c1483d5"
DIGEST = "sha256:" + "a" * 64


def test_env_injection_and_normalization(tmp_path):
    build = resolve_build_info(
        environ={
            "DECK_GIT_COMMIT": COMMIT.upper(),
            "DECK_BUILT_AT": "2026-12-05T14:50:00Z",
            "DECK_IMAGE_DIGEST": DIGEST,
        },
        root=tmp_path,
        allow_git=False,
    )
    assert build.commit == COMMIT
    assert build.commit_short == "05349a2"
    assert build.built_at == "2026-12-05T14:50:00+00:00"
    assert build.image_digest == DIGEST
    assert build.identity_source == {
        "commit": "env",
        "built_at": "env",
        "image_digest": "env",
    }


def test_invalid_values_are_null_and_marked_invalid(tmp_path):
    build = resolve_build_info(
        environ={
            "DECK_GIT_COMMIT": "not-a-commit",
            "DECK_BUILT_AT": "2026-12-05T14:50:00",  # 没时区
            "DECK_IMAGE_DIGEST": "ghcr.io/x/y:latest",  # tag 不是 digest
        },
        root=tmp_path,
        allow_git=False,
    )
    assert build.commit is None
    assert build.built_at is None
    assert build.image_digest is None
    assert build.identity_source == {
        "commit": "invalid",
        "built_at": "invalid",
        "image_digest": "invalid",
    }


def test_missing_everything_is_null_unknown(tmp_path):
    build = resolve_build_info(environ={}, root=tmp_path, allow_git=False)
    assert build.to_dict() == {
        "commit": None,
        "commit_short": None,
        "built_at": None,
        "image_digest": None,
        "identity_source": {
            "commit": "unknown",
            "built_at": "unknown",
            "image_digest": "unknown",
        },
    }


def test_git_fallback(monkeypatch, tmp_path):
    (tmp_path / ".git").mkdir()

    def fake_run(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            args=["git"], returncode=0, stdout=COMMIT + "\n", stderr=""
        )

    monkeypatch.setattr("seven_deck.buildinfo.subprocess.run", fake_run)
    build = resolve_build_info(environ={}, root=tmp_path, allow_git=True)
    assert build.commit == COMMIT
    assert build.identity_source["commit"] == "git"


def test_version_endpoint_keeps_old_fields_and_adds_identity(monkeypatch):
    build = BuildInfo(
        commit=COMMIT,
        built_at="2026-12-05T14:50:00+00:00",
        image_digest=DIGEST,
        identity_source={
            "commit": "env",
            "built_at": "env",
            "image_digest": "env",
        },
    )
    monkeypatch.setattr(main, "BUILD", build)
    client = TestClient(main.create_app())
    resp = client.get("/api/version")
    assert resp.status_code == 200
    data = resp.json()
    assert data["version"] == "0.3.0"
    assert data["commit"] == COMMIT
    assert data["commit_short"] == "05349a2"
    assert data["built_at"] == "2026-12-05T14:50:00+00:00"
    assert data["image_digest"] == DIGEST
    for key in ("hash", "built", "size", "uptime"):
        assert key in data
    assert data["identity_source"]["commit"] == "env"
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers.get("x-request-id")


def test_build_identity_log_has_no_secret():
    line = format_build_identity(
        BuildInfo(commit=None, built_at=None, image_digest=None)
    )
    assert "build identity:" in line
    assert "commit=None" in line
    assert "token" not in line.lower()
    assert "password" not in line.lower()
