from __future__ import annotations

import ipaddress
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[3]

#: 域名标签：字母/数字开头结尾，中间可有连字符。IDNA 归一后再校验。
_HOST_RE = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"
)


def origin_of(raw: str) -> str:
    """绝对 http(s) URL → 规范 origin；任何可疑输入返回空串。

    契约（decisions/0096）：只返回 `scheme://host[:port]`，路径/查询/fragment
    一律丢弃。以下输入*不*做“修一下继续用”，直接判空：

    - 相对路径、非 http(s) 协议；
    - 带 userinfo（`https://user:pass@host`）——避免把凭据下发到账号中心/
      handoff URL，也避免票据 Host 变成 user；
    - host 为空、非法端口（`abc`/`0`/`>65535`/多冒号）、含空格/控制字符；
    - 不是合法 IP 也不是合法域名标签的 host。

    FQDN 末尾点与大小写按 DNS 等价处理；IPv6 重建方括号。任何异常都返回
    空串，不向上抛。
    """
    value = (raw or "").strip()
    if not value:
        return ""
    # urlsplit() 会静默删除 URL 内的 \t/\r/\n；这会把一个不可见字符后的
    # 另一段 host 拼进来（`book.example\t.evil.com`），所以先显式拒绝 C0/DEL。
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https"):
            return ""
        if not parsed.netloc:
            return ""
        # 拒绝 userinfo：不剥离后继续用，否则“看着能用”但票据/Host 是 user。
        if parsed.username is not None or parsed.password is not None:
            return ""
        host = (parsed.hostname or "").strip().lower()
        if not host:
            return ""
        port = parsed.port  # 非法端口在这里抛 ValueError
        if port is not None and not (1 <= port <= 65535):
            return ""
    except ValueError:
        return ""

    host = host.rstrip(".")
    if not host:
        return ""
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return ""
        if len(host) > 253 or not _HOST_RE.fullmatch(host):
            return ""
        netloc = host
    else:
        netloc = f"[{addr}]" if addr.version == 6 else str(addr)
    if port is not None:
        netloc = f"{netloc}:{port}"
    return f"{parsed.scheme}://{netloc}"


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
        # 默认**校验证书**。自签内网才显式 DECK_INSECURE=1，启动时会打 WARNING；
        # 公网必须保持 0（decisions/0085，P0 安全边界整改）。
        self.insecure = _flag("DECK_INSECURE", False)
        # Cookie 拆分总开关：1 = deck_session host-only + deck_sso 父域只读；
        # 0 = 回滚到旧的父域 deck_session（仍是 v2 token，写接口仍只认 aud=session）。
        self.cookie_split = _flag("DECK_COOKIE_SPLIT", True)
        # deck_sso 的寿命夹在 5–15 分钟，避免把只读凭据又做成 30 天。
        self.sso_ttl = max(300, min(900, int(os.getenv("DECK_SSO_TTL", "900") or 900)))
        # 下载目录的过期清理：<=0 表示停用（运维回滚口），默认 7 天。
        _dl_raw = os.getenv("DECK_DL_TTL_DAYS", "").strip()
        self.dl_ttl_days = int(_dl_raw) if _dl_raw else 7
        self.dl_dir = os.getenv("DECK_DL_DIR", "").strip()
        # 本页自己的公网地址。除了拼绝对链接，还用来判断「这条请求是不是
        # 穿过 Lucky 的 TLS 进来的」（decisions/0056）——Lucky 不往上传达
        # 不到这一点的任何头。
        self.deck_public = _url("DECK_PUBLIC_URL")

        self.emby_url = _url("EMBY_URL")
        self.emby_public_raw = _url("EMBY_PUBLIC_URL")
        self.emby_public = self.emby_public_raw or self.emby_url
        self.emby_key = os.getenv("EMBY_API_KEY", "")
        self.emby_user = os.getenv("EMBY_USER_ID", "")

        self.abs_url = _url("ABS_URL")
        self.abs_public_raw = _url("ABS_PUBLIC_URL")
        self.abs_public = self.abs_public_raw or self.abs_url
        self.abs_key = os.getenv("ABS_API_KEY", "")
        self.abs_user = os.getenv("ABS_USER_ID", "")
        # 页面内播放器写进度用的密钥：必须属于「继续卡读的那个人」（0039）
        self.abs_root_key = os.getenv("ABS_ROOT_API_KEY", "")

        self.qb_url = _url("QB_URL")
        self.qb_public_raw = _url("QB_PUBLIC_URL")
        self.qb_public = self.qb_public_raw or self.qb_url
        self.qb_user = os.getenv("QB_USERNAME", "")
        self.qb_pass = os.getenv("QB_PASSWORD", "")

        # MoviePilot（免登录用，decisions/0016）
        self.mp_url = _url("MP_URL")
        self.mp_public_raw = _url("MP_PUBLIC_URL")
        self.mp_public = self.mp_public_raw or self.mp_url
        # 可选：填了这两个就给管理员播种
        self.mp_user = os.getenv("MP_USER", "")
        self.mp_pass = os.getenv("MP_PASSWORD", "")

        # 看书 / Krea（decisions/0092）：仓库里只有 reader/七小书，Krea 暂按
        # 同一个系统的别名处理。KREA_* 优先，READER_* 兜底；两套地址不会同时生效。
        self.reader_url = _url("KREA_URL") or _url("READER_URL")
        self.reader_public_raw = _url("KREA_PUBLIC_URL") or _url("READER_PUBLIC_URL")
        # 局域网可用：未配置公网时回退内网（0005/0082）。账号中心只用 raw 值。
        self.reader_public = self.reader_public_raw or self.reader_url
        # ting / pod 与 ABS 同域：公网地址可由 ABS_PUBLIC_URL 派生，避免再配一遍。
        abs_public_raw = self.abs_public_raw
        self.ting_url = _url("TING_URL")
        self.ting_public_raw = _url("TING_PUBLIC_URL") or (
            abs_public_raw + "/ting" if abs_public_raw else ""
        )
        self.ting_public = self.ting_public_raw
        self.pod_url = _url("POD_URL")
        self.pod_public_raw = _url("POD_PUBLIC_URL") or (
            abs_public_raw + "/pod" if abs_public_raw else ""
        )
        self.pod_public = self.pod_public_raw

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
        self.cw_url = _url("CW_URL")  # 兼容旧部署；优先于 CALIBRE_URL
        self.calibre_public_raw = _url("CALIBRE_PUBLIC_URL")
        # 深链的旧兼容回退：未配 PUBLIC 时回退内网，CW_URL 优先（P2-2）。
        self.calibre_public = self.calibre_public_raw or self.cw_url or self.calibre_url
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

    @property
    def verify_tls(self) -> bool:
        return not self.insecure

    @property
    def effective_calibre_url(self) -> str:
        """Calibre-Web 取数地址：`CW_URL` 兼容旧部署，优先于 `CALIBRE_URL`。

        账号中心、适配器与 book_session 必须用同一条解析，否则「只配 CW_URL」
        的部署会出现页面显示未配置、绑定却又能走通的分裂（评审 P2-2）。
        """
        return (self.cw_url or self.calibre_url or "").rstrip("/")

    @property
    def effective_book_public_raw(self) -> str:
        """看书公网 origin 的显式值：`READER/KREA_PUBLIC_URL` 与 `CALIBRE_PUBLIC_URL` 共用。

        两个键指向同一个 book 域（reader 在 `/reader/`，Calibre-Web 在根路径）。
        只配其中一个时，账号中心与 handoff 必须得到同一个 origin，不能一边有
        「打开」而另一边 400 `not_configured`（评审 P2-3）。
        """
        return self.reader_public_raw or self.calibre_public_raw

    @property
    def book_public_origin(self) -> str:
        """显式公网 origin（归一后）；空串表示没配，绝不下发内网地址。

        书架封面 / 阅读链接只认显式公网值。没有就留空，避免「页面能打开、
        handoff 却 400」的分裂；前端据此禁用跳转。
        """
        return origin_of(self.effective_book_public_raw)

    @property
    def book_link_origin(self) -> str:
        """生成书链接用的 origin：显式公网优先，没有退回内网 reader（局域网可用）。

        只给「正在进行的」这类页面内拼链的旧场景用；新书架 API 用
        `book_public_origin`，没有显式公网就不生成绝对链接。
        """
        return origin_of(
            self.effective_book_public_raw or self.reader_public or self.reader_url
        )


settings = Settings()
