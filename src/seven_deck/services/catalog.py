"""统一账号的能力目录与状态机（decisions/0091/0092/0093）。

这里是「账号中心要显示哪些行、每行绑到哪个底层服务、打开落到哪、能力是什么」
的唯一来源。纯数据 + 解析，不访问网络、不写库。

设计要点（与 design.md §5 对齐）：

- `reader` 是**展示别名**：仓库里只有 reader/七小书，Krea 暂按同一个系统处理，
  绑定仍写 `calibre` 凭据，账号中心不出现 `calibre` / `reader` 两行。
- `capability` 是声明值：Emby 固定 `handoff_only`（0079 已放弃 Web 免登），
  ABS / 看书 / qB / MoviePilot 为 `full`。页面文案必须与它一致。
- `configured` 只看地址配置，不探网；账号中心默认列表因此不会卡在网络上。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from .. import sso as _sso
from ..core.config import origin_of, settings
from ..registry import service_url
from . import sso as sso_svc
from .net import looks_internal


@dataclass(frozen=True)
class ServiceSpec:
    key: str
    label: str
    binding_key: str
    capability: str
    default_then: str
    required: bool = True


#: 账号中心首屏的 5 个必需服务（顺序即页面顺序）。
REQUIRED: tuple[ServiceSpec, ...] = (
    ServiceSpec("emby", "Emby", "emby", "handoff_only", "/web/index.html"),
    ServiceSpec("abs", "ABS", "abs", "full", "/"),
    ServiceSpec("reader", "看书（Krea）", "calibre", "full", "/reader/"),
    ServiceSpec("qbittorrent", "qBittorrent", "qbittorrent", "full", "/"),
    ServiceSpec("moviepilot", "MoviePilot", "moviepilot", "full", "/#/dashboard"),
)

REQUIRED_BY_KEY: dict[str, ServiceSpec] = {s.key: s for s in REQUIRED}
REQUIRED_BINDING_KEYS: frozenset[str] = frozenset(s.binding_key for s in REQUIRED)

#: 展示别名 → 底层绑定 key。`krea` 与 `reader` 指向同一个书库系统。
ALIASES: dict[str, str] = {"reader": "calibre", "krea": "calibre"}


def resolve(svc: str) -> str:
    """请求里的服务名 → 底层 `bindings.service`。

    未知服务抛 ValueError（API 统一翻译成 400），不做猜测。
    """
    key = (svc or "").strip().lower()
    if key in ALIASES:
        return ALIASES[key]
    if key in REQUIRED_BY_KEY:
        return REQUIRED_BY_KEY[key].binding_key
    if key in _sso.BY_KEY:
        return key
    raise ValueError(f"不认识的服务：{svc}")


def display_key(binding_key: str) -> str:
    """底层 key → 账号中心展示 key（`calibre` 显示成 `reader`）。"""
    for spec in REQUIRED:
        if spec.binding_key == binding_key:
            return spec.key
    return binding_key


def spec_for_binding(binding_key: str) -> ServiceSpec | None:
    """按底层绑定 key 找展示 spec（calibre → reader）。"""
    for spec in REQUIRED:
        if spec.binding_key == binding_key:
            return spec
    app = _sso.get(binding_key)
    if app is None:
        return None
    return ServiceSpec(
        app.key,
        app.label,
        app.key,
        getattr(app, "capability", "full") or "full",
        app.default_then,
        required=False,
    )


def default_then(svc: str) -> str:
    """别名服务用展示层的默认落点，避免 reader/krea 落到 calibre 的根路径。

    `krea` 是 `reader` 的另一个展示别名（decisions/0092），必须在查 SSO 表
    之前先映射到底层 `calibre`，再找回 `reader` 展示行；否则 `/api/handoff/krea`
    会落到 `/`（评审 P2-1）。
    """
    key = (svc or "").strip().lower()
    canonical = ALIASES.get(key, key)
    spec = REQUIRED_BY_KEY.get(canonical)
    if spec is None:
        for item in REQUIRED:
            if item.binding_key == canonical:
                spec = item
                break
    if spec is not None:
        return spec.default_then
    app = _sso.get(key) or _sso.get(canonical)
    return app.default_then if app else "/"


def _origin(url: str) -> str:
    """只留 scheme + host + port；应用路径统一由 default_then 拼。"""
    return origin_of(url)


def configured(spec: ServiceSpec) -> bool:
    """地址是否配齐。不探测、不回显地址。"""
    if spec.key == "emby":
        return bool(settings.emby_url)
    if spec.key == "abs":
        return bool(settings.abs_url)
    if spec.key == "reader":
        # 看书 = reader 前端 + 底层 Calibre 会话；两者任一缺失都不能代登。
        return bool(settings.reader_url and settings.effective_calibre_url)
    if spec.key == "qbittorrent":
        return bool(settings.qb_url)
    if spec.key == "moviepilot":
        return bool(settings.mp_url)
    return bool(sso_svc.public_url(_sso.get(spec.binding_key))) or bool(
        sso_svc.internal_url(_sso.get(spec.binding_key))
    )


def public_url(spec: ServiceSpec) -> str:
    """账号中心下发的公网 origin，按「显式 → 卡片 → 空」解析。

    1. 显式 `*_PUBLIC_URL`（原始值，绝不回退 `*_URL` 的内网值）；
    2. 未配置时回退 `services.yaml` 的卡片 `url` 的 origin（0082 只放展示地址）；
    3. 仍为空/是局域网地址 → 空串，页面禁用「打开」。

    例外：`reader` 只认显式公网 origin。没有显式值时返回空串，不能回退
    services.yaml 的展示地址——否则账号中心有「打开」而 handoff 返回
    `not_configured`，两个入口行为分裂（评审 P2-2、design §5.3）。

    只看 raw 值：`Settings` 里 `*_public` 的「未配置回退内网」兼容语义不能
    带进账号中心响应，否则会把 `192.168.x` 下发给浏览器（评审 P1-3）。
    """
    raw = {
        "emby": settings.emby_public_raw,
        "abs": settings.abs_public_raw,
        "reader": settings.effective_book_public_raw,
        "qbittorrent": settings.qb_public_raw,
        "moviepilot": settings.mp_public_raw,
    }.get(spec.key)
    if raw:
        origin = _origin(raw)
        # 运维误把内网地址填进 *_PUBLIC_URL 时也不能下发给浏览器（评审 P3-1）。
        return "" if looks_internal(origin) else origin
    if spec.key == "reader":
        # 看书只认显式公网 origin（READER/KREA/CALIBRE_PUBLIC_URL）。
        # 没配时不回退 services.yaml 的展示地址：否则账号中心显示「打开」，
        # handoff 却因拿不到票据落地域返回 not_configured，用户最终落到
        # Reader 登录页（评审 P2-2；design §5.3）。
        return ""
    if spec.key in {"emby", "abs", "qbittorrent", "moviepilot"}:
        origin = _origin(service_url(spec.key))
        return "" if looks_internal(origin) else origin
    return _origin(sso_svc.public_url(_sso.get(spec.binding_key)))


def _has_path(raw: str) -> bool:
    """地址是否带了应用路径/查询/fragment（只做形状判断，不回显值）。"""
    try:
        parts = urlsplit((raw or "").strip())
    except ValueError:
        return False
    return bool(
        (parts.path and parts.path != "/")
        or parts.query
        or parts.fragment
    )


def reader_config_hints() -> list[str]:
    """看书配置的变量名级提示（decisions/0096）。

    只返回「缺哪个变量 / 哪个地址形状不对」，绝不返回 URL 值、账号、密码或
    cookie。账号中心与启动日志共用同一份提示，避免两处各说各话。
    """
    hints: list[str] = []
    if not settings.reader_url:
        hints.append("缺 READER_URL（或 KREA_URL）：服务端读不到阅读器。")
    elif _has_path(settings.reader_url):
        hints.append(
            "READER_URL / KREA_URL 带了路径：只写内网根地址（scheme://host:port），"
            "路径由代码拼。"
        )
    if not settings.effective_calibre_url:
        hints.append("缺 CALIBRE_URL（或 CW_URL）：看书需要 Calibre-Web 会话。")
    elif _has_path(settings.effective_calibre_url):
        hints.append(
            "CALIBRE_URL / CW_URL 带了路径：只写 Calibre-Web 根地址（scheme://host:port）。"
        )
    public_raw = settings.effective_book_public_raw
    if not public_raw:
        hints.append(
            "缺 READER_PUBLIC_URL（或 KREA_PUBLIC_URL / CALIBRE_PUBLIC_URL）："
            "账号中心不会提供「打开」，handoff 会返回 not_configured。"
        )
    else:
        if _has_path(public_raw):
            hints.append(
                "READER_PUBLIC_URL / KREA_PUBLIC_URL / CALIBRE_PUBLIC_URL 带了路径："
                "只写 scheme://host:port，路径由代码拼。"
            )
        origin = origin_of(public_raw)
        if not origin:
            hints.append(
                "READER_PUBLIC_URL / KREA_PUBLIC_URL / CALIBRE_PUBLIC_URL 地址形状不对："
                "不要带账号密码，端口须为 1–65535，只写 scheme://host:port。"
            )
        elif looks_internal(origin):
            hints.append(
                "看书公网地址指向内网/CGNAT：外网打不开，handoff 会被拒绝。"
            )
    return hints


def related(spec: ServiceSpec) -> list[dict[str, str]]:
    """账号行上的关联入口（不新增映射行）。未配置就返回空列表，页面自动禁用。"""
    if spec.key == "abs":
        # ting/pod 公网地址可能带 /ting、/pod 路径，必须保留完整前缀；
        # 未配置（也没有从 ABS_PUBLIC_URL 派生出来）就不给入口，页面自动禁用。
        out = []
        for label, url in (("听课", settings.ting_public), ("播客", settings.pod_public)):
            if url and not looks_internal(url):
                out.append({"label": label, "url": url.rstrip("/") + "/"})
        return out
    if spec.key == "emby":
        return [{"label": "音乐", "url": "/music"}]
    return []


def bound_of(row: dict[str, Any] | None) -> bool:
    if not row:
        return False
    return bool(row.get("username") or row.get("secret_enc") or row.get("token_user_id"))


def mismatch_of(row: dict[str, Any] | None) -> bool:
    """读写身份不一致：remote_id 与 token_user_id 都非空且不相等。"""
    if not row:
        return False
    remote = str(row.get("remote_id") or "")
    token_user = str(row.get("token_user_id") or "")
    return bool(remote and token_user and remote != token_user)


def status_of(
    row: dict[str, Any] | None,
    spec: ServiceSpec,
    is_configured: bool,
) -> tuple[str, str]:
    """(status, status_label)。页面只渲染，不自己推断。"""
    if not is_configured:
        return "unconfigured", "未配置"
    if not bound_of(row):
        return "unbound", "未绑定"
    if spec.capability == "unsupported":
        return "unsupported", "仅跳转"
    if mismatch_of(row):
        # remote_id 与 token_user_id 不一致：不猜哪个对，标红让用户重绑。
        return "stale", "映射冲突，需重绑"
    verify = str((row or {}).get("verify_state") or "")
    if verify in ("auth_failed", "mismatch"):
        if verify == "mismatch":
            return "stale", "映射冲突，需重绑"
        return "stale", "需重绑"
    if verify == "unreachable":
        return "service_offline", "服务离线，稍后再试"
    return "bound", "已绑定"


def valid_of(status: str) -> bool | None:
    """兼容旧字段 `valid`：True/False/None。"""
    if status == "bound":
        return True
    if status == "stale":
        return False
    return None


def identity_of(row: dict[str, Any] | None) -> str:
    if not row:
        return ""
    return str(
        row.get("remote_id") or row.get("token_user_id") or row.get("username") or ""
    )


def all_specs() -> list[ServiceSpec]:
    """必需 5 行 + 其余 SSO 应用（排除被别名覆盖的 calibre）。"""
    out = list(REQUIRED)
    for app in _sso.APPS:
        if app.key in REQUIRED_BINDING_KEYS:
            continue
        out.append(
            ServiceSpec(
                app.key,
                app.label,
                app.key,
                getattr(app, "capability", "full") or "full",
                app.default_then,
                required=False,
            )
        )
    return out
