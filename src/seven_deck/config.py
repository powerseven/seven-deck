from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_env(path: Path | None = None) -> None:
    """最小 .env 加载器。不引第三方依赖，已存在的环境变量优先。"""
    p = path or ROOT / ".env"
    if not p.exists():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _url(name: str) -> str:
    return os.getenv(name, "").rstrip("/")


class Settings:
    """两类地址必须分开，混用会出两种故障：

    - `*_URL`：**取数**用，部署在 NAS 上时一律指向内网（192.168.31.231:端口）。
      走公网域名会让流量出网再绕回（hairpin NAT），实测慢 30 倍且偶发超时。
    - `*_PUBLIC_URL`：**输出**用，写进直达链接和封面图。这些地址由浏览器加载，
      用户在外网时必须能打开，所以必须是公网域名。

    未配置 PUBLIC 时回退到内网值，保证局域网内仍可用。
    """

    def __init__(self) -> None:
        load_env()
        self.port = int(os.getenv("DECK_PORT", "9100"))
        self.cache_ttl = int(os.getenv("DECK_CACHE_TTL", "600"))
        self.insecure = _flag("DECK_INSECURE", True)

        self.emby_url = _url("EMBY_URL")
        self.emby_public = _url("EMBY_PUBLIC_URL") or self.emby_url
        self.emby_key = os.getenv("EMBY_API_KEY", "")
        self.emby_user = os.getenv("EMBY_USER_ID", "")

        self.abs_url = _url("ABS_URL")
        self.abs_public = _url("ABS_PUBLIC_URL") or self.abs_url
        self.abs_key = os.getenv("ABS_API_KEY", "")
        self.abs_user = os.getenv("ABS_USER_ID", "")

        self.qb_url = _url("QB_URL")
        self.qb_user = os.getenv("QB_USERNAME", "")
        self.qb_pass = os.getenv("QB_PASSWORD", "")

        self.calibre_metadata_db = os.getenv("CALIBRE_METADATA_DB", "/data/calibre/metadata.db")
        self.calibre_app_db = os.getenv("CALIBRE_APP_DB", "/data/calibre/app.db")

        # 空 = 不启用 MCP HTTP。绝不提供「未配置即公开」的默认值（decisions/0006）。
        self.mcp_token = os.getenv("MCP_TOKEN", "")

    @property
    def verify_tls(self) -> bool:
        return not self.insecure


settings = Settings()
