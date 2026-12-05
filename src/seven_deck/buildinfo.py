"""构建身份（decisions/0086）。

只从环境变量或本地 `.git` 取，取不到就是 null。“不知道”必须能被接口看见，
不能用当前时间、版本号或镜像 tag 冒充 commit / built_at / image_digest。
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Mapping

from .config import ROOT

_COMMIT_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class BuildInfo:
    commit: str | None = None
    built_at: str | None = None
    image_digest: str | None = None
    identity_source: dict[str, str] = field(
        default_factory=lambda: {
            "commit": "unknown",
            "built_at": "unknown",
            "image_digest": "unknown",
        }
    )

    @property
    def commit_short(self) -> str | None:
        return self.commit[:7] if self.commit else None

    def to_dict(self) -> dict:
        return {
            "commit": self.commit,
            "commit_short": self.commit_short,
            "built_at": self.built_at,
            "image_digest": self.image_digest,
            "identity_source": dict(self.identity_source),
        }


def _env(environ: Mapping[str, str], name: str) -> str:
    return str(environ.get(name) or "").strip()


def _parse_commit(raw: str) -> str | None:
    if not _COMMIT_RE.fullmatch(raw):
        return None
    return raw.lower()


def _parse_built_at(raw: str) -> str | None:
    try:
        value = raw.replace("Z", "+00:00")
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.isoformat(timespec="seconds")


def _parse_digest(raw: str) -> str | None:
    if not _DIGEST_RE.fullmatch(raw):
        return None
    return raw.lower()


def _git_commit(root: Path) -> str | None:
    # 某些 CI/沙箱会注入 GIT_CONFIG_COUNT 等命令行 config；缺失 key 时 git 直接
    # 拒绝所有命令。读一个仓库 HEAD 不该依赖这些注入，清掉再跑。
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("GIT_CONFIG_")
    }
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=1.0,
            check=False,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return _parse_commit((completed.stdout or "").strip())


def resolve_build_info(
    environ: Mapping[str, str] | None = None,
    root: Path | None = None,
    allow_git: bool = True,
) -> BuildInfo:
    env = os.environ if environ is None else environ
    repo = Path(root) if root is not None else ROOT
    sources = {"commit": "unknown", "built_at": "unknown", "image_digest": "unknown"}

    commit_raw = _env(env, "DECK_GIT_COMMIT")
    if commit_raw:
        commit = _parse_commit(commit_raw)
        sources["commit"] = "env" if commit else "invalid"
    elif allow_git and (repo / ".git").exists():
        commit = _git_commit(repo)
        sources["commit"] = "git" if commit else "unknown"
    else:
        commit = None

    built_raw = _env(env, "DECK_BUILT_AT")
    if built_raw:
        built_at = _parse_built_at(built_raw)
        sources["built_at"] = "env" if built_at else "invalid"
    else:
        built_at = None

    digest_raw = _env(env, "DECK_IMAGE_DIGEST")
    if digest_raw:
        image_digest = _parse_digest(digest_raw)
        sources["image_digest"] = "env" if image_digest else "invalid"
    else:
        image_digest = None

    return BuildInfo(
        commit=commit,
        built_at=built_at,
        image_digest=image_digest,
        identity_source=sources,
    )


def format_build_identity(build: BuildInfo) -> str:
    """一行启动日志；只含构建身份，不含任何环境变量全量或凭据。"""
    sources = ",".join(f"{k}={v}" for k, v in build.identity_source.items())
    return (
        "build identity: "
        f"commit={build.commit} built_at={build.built_at} "
        f"image_digest={build.image_digest} source={sources}"
    )


#: 导入时解析一次。请求处理不再跑 git / 读 Docker socket。
BUILD = resolve_build_info()
