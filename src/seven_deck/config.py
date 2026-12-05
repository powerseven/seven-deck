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


#: 阈值/枚举解析失败的告警。启动时由 main 统一输出，绝不让配置解析失败挡住启动。
CONFIG_WARNINGS: list[str] = []


def _int_env(name: str, default: int, lo: int | None = None, hi: int | None = None) -> int:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        CONFIG_WARNINGS.append(f"{name}={raw!r} 不是整数，回退 {default}")
        return default
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        CONFIG_WARNINGS.append(f"{name}={value} 超出范围，回退 {default}")
        return default
    return value


def _csv_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    values = tuple(dict.fromkeys(part.strip() for part in raw.split(",") if part.strip()))
    return values or default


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
        # 本页自己的公网地址。除了拼绝对链接，还用来判断「这条请求是不是
        # 穿过 Lucky 的 TLS 进来的」（decisions/0056）——Lucky 不往上传达
        # 不到这一点的任何头。
        self.deck_public = _url("DECK_PUBLIC_URL")

        self.emby_url = _url("EMBY_URL")
        self.emby_public = _url("EMBY_PUBLIC_URL") or self.emby_url
        self.emby_key = os.getenv("EMBY_API_KEY", "")
        self.emby_user = os.getenv("EMBY_USER_ID", "")

        self.abs_url = _url("ABS_URL")
        self.abs_public = _url("ABS_PUBLIC_URL") or self.abs_url
        self.abs_key = os.getenv("ABS_API_KEY", "")
        self.abs_user = os.getenv("ABS_USER_ID", "")
        # 页面内播放器写进度用的密钥：必须属于「继续卡读的那个人」（0039）
        self.abs_root_key = os.getenv("ABS_ROOT_API_KEY", "")

        self.qb_url = _url("QB_URL")
        self.qb_user = os.getenv("QB_USERNAME", "")
        self.qb_pass = os.getenv("QB_PASSWORD", "")

        # MoviePilot（免登录用，decisions/0016）
        self.mp_url = _url("MP_URL")
        self.mp_public = _url("MP_PUBLIC_URL") or self.mp_url
        # 可选：填了这两个就给管理员播种
        self.mp_user = os.getenv("MP_USER", "")
        self.mp_pass = os.getenv("MP_PASSWORD", "")

        # 一站式登录用到的其余应用（decisions/0017）
        self.pdf_url = _url("PDF_URL")               # Stirling PDF
        self.lucky_url = _url("LUCKY_URL")           # Lucky 自己
        self.dsm_url = _url("DSM_URL")               # DSM 系应用（File Station 等）
        self.dockge_url = _url("DOCKGE_URL")         # Dockge（登录走 socket.io）
        self.octop_url = _url("OCTOP_URL")           # Octop
        self.weknora_url = _url("WEKNORA_URL")       # WeKnora（登录名是邮箱）
        self.hermes_url = _url("HERMES_URL")         # Hermes
        # Hermes 网关的 bot 对话（decisions/0023）：网页直接调网关的 OpenAI 兼容
        # 服务，不走 webui 登录态。密钥是网关的 API_SERVER_KEY，全权，只在服务端。
        self.hermes_gateway_url = _url("HERMES_GATEWAY_URL")
        self.hermes_api_key = os.getenv("HERMES_API_KEY", "")
        # 多 bot（decisions/0024）：`profile=显示名` 逗号分隔；旧的两个单值仍兼容
        self.hermes_agents = os.getenv("HERMES_AGENTS", "")
        self.hermes_agent = os.getenv("HERMES_AGENT", "")
        self.hermes_agent_label = os.getenv("HERMES_AGENT_LABEL", "")
        # Octop 专家对话（decisions/0036）：只读账号 + 它自己名下的专家
        self.octop_url = _url("OCTOP_URL")
        self.octop_user = os.getenv("OCTOP_USER", "")
        self.octop_password = os.getenv("OCTOP_PASSWORD", "")

        # 开放问题交给哪个 agent（decisions/0037）：`octop:<id>` 或 Hermes profile；
        # 空 = 用 deck 自己的 LLM。规则层与写操作永远留在 deck。
        self.ask_agent = os.getenv("ASK_AGENT", "").strip()

        # 长期偏好归这个 bot 管（它自己有 memories/ USER.md，decisions/0034）
        self.default_agent = os.getenv("DEFAULT_AGENT", "").strip()
        # Phase 3 语义搜的钥匙（decisions/0020）：管理员在 WeKnora 后台建的长令牌，
        # 和 EMBY_API_KEY 同一模式。没配 = 语义搜自动退回字面搜。
        self.weknora_api_key = os.getenv("WEKNORA_API_KEY", "")

        self.calibre_metadata_db = os.getenv("CALIBRE_METADATA_DB", "/data/calibre/metadata.db")
        self.calibre_app_db = os.getenv("CALIBRE_APP_DB", "/data/calibre/app.db")
        # Calibre-Web 的网页端（免登录用，decisions/0014）：取数走内网，链接走公网
        self.calibre_url = _url("CALIBRE_URL")
        self.calibre_public = _url("CALIBRE_PUBLIC_URL") or self.calibre_url
        # 可选：有这两个就用它们给管理员播种（否则管理员自己绑一次）
        self.calibre_user = os.getenv("CALIBRE_USER", "")
        self.calibre_pass = os.getenv("CALIBRE_PASSWORD", "")

        # 空 = 不启用 MCP HTTP。绝不提供「未配置即公开」的默认值（decisions/0006）。
        self.mcp_token = os.getenv("MCP_TOKEN", "")

        # LLM（OpenAI 兼容接口）。没配 LLM_API_KEY 时，页面走规则路由（decisions/0010）。
        self.llm_base_url = os.getenv("LLM_BASE_URL", "").rstrip("/")
        self.llm_api_key = os.getenv("LLM_API_KEY", "")
        self.llm_model = os.getenv("LLM_MODEL", "deepseek/deepseek-v4.1-flash")
        self.llm_max_tokens = int(os.getenv("LLM_MAX_TOKENS", "800"))
        # OpenCode Go 网关强制要这个头（少了 400），别的接口不需要
        self.llm_session_id = os.getenv("LLM_SESSION_ID", "seven-deck")
        self.llm_user_agent = os.getenv("LLM_USER_AGENT", "seven-deck/0.2")
        # 凭证过期时自动换新的（可选：没有 refresh token 就退回规则路由）
        self.llm_refresh_token = os.getenv("LLM_REFRESH_TOKEN", "")
        self.llm_token_url = os.getenv("LLM_TOKEN_URL", "")
        self.llm_client_id = os.getenv(
            "LLM_CLIENT_ID", "https://opencode.ai/oauth/opencode/client.json"
        )

        # NBA 赛程（decisions/0028）：缺省从服务清单的 nba 条目取，单独配可覆盖
        self.nba_url = _url("NBA_URL")

        # 主动巡检（decisions/0026）：页面开着就有铃铛，不往站外推
        self.watch_off = _flag("WATCH_OFF")
        self.watch_interval = int(os.getenv("WATCH_INTERVAL", "300") or 300)
        self.watch_free_gb = int(os.getenv("WATCH_FREE_GB", "50") or 50)

        # ── 可观测性（0084/0085/0086）：所有阈值解析失败都回退默认值 ──
        self.log_level = (os.getenv("DECK_LOG_LEVEL") or "INFO").strip().upper()
        if self.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            CONFIG_WARNINGS.append(f"DECK_LOG_LEVEL={self.log_level!r} 非法，回退 INFO")
            self.log_level = "INFO"
        self.log_format = (os.getenv("DECK_LOG_FORMAT") or "json").strip().lower()
        if self.log_format not in {"json", "text"}:
            CONFIG_WARNINGS.append(f"DECK_LOG_FORMAT={self.log_format!r} 非法，回退 json")
            self.log_format = "json"

        self.ready_upstreams = _csv_env("READY_UPSTREAMS", ("abs",))
        # ready 是公开端点：短 TTL + 单飞，避免匿名请求反复 fsync/vault 读/上游探测。
        # 3 秒既能让“停 ABS 立即反映”，又不会把探测放大成每请求一次。
        self.ready_cache_seconds = _int_env("READY_CACHE_SECONDS", 3, 0, 60)
        # 单个本机检查的硬超时：挂载点卡死时 ready 不能让请求无限等待。
        self.ready_check_timeout_seconds = _int_env(
            "READY_CHECK_TIMEOUT_SECONDS", 2, 1, 30
        )
        self.disk_path = (os.getenv("DECK_DISK_PATH") or "").strip()
        self.disk_free_percent = _int_env("DECK_DISK_FREE_PERCENT", 10, 0, 100)
        self.snapshot_max_age_seconds = _int_env(
            "DECK_SNAPSHOT_MAX_AGE_SECONDS", 86400, 1
        )
        # 空值 = data_dir()/backup_status.json；相对路径相对 DECK_DATA_DIR；
        # 不要把 ".data/backup_status.json" 字面量填进来（会被解析成 .data/.data/...）。
        self.backup_status_file = (os.getenv("BACKUP_STATUS_FILE") or "").strip()
        self.backup_max_age_hours = _int_env("BACKUP_MAX_AGE_HOURS", 36, 1)
        self.watch_free_percent = _int_env("WATCH_FREE_PERCENT", 10, 0, 100)
        self.watch_disk_path = (os.getenv("WATCH_DISK_PATH") or "").strip()

    @property
    def verify_tls(self) -> bool:
        return not self.insecure


settings = Settings()
