"""账号、会话与凭据服务（decisions/0085/0087）。

API 只经过这里访问 users/vault/book_session；这里负责双 Cookie 的域、
生命周期与登录后的会话代数。测试 monkeypatch 旧模块时仍生效，因为每次
调用都走当前模块属性/显式委托，而不是 import 时拷贝函数对象。
"""

from __future__ import annotations

import logging

from .. import book_session as _book
from .. import users as _users
from .. import vault as _vault
from ..core.config import settings
from ..core.security import _header_safe
from ..repository import users as _user_repo
from . import net

log = logging.getLogger(__name__)

COOKIE_NAME = _users.COOKIE_NAME
SSO_COOKIE = _users.SSO_COOKIE
SAVED_COOKIE = _users.SAVED_COOKIE
SESSION_TTL = _users.SESSION_TTL
MODULES = _users.MODULES
SERVICES = _vault.SERVICES
VaultError = _vault.VaultError


def __getattr__(name: str):
    if hasattr(_users, name):
        return getattr(_users, name)
    if hasattr(_vault, name):
        return getattr(_vault, name)
    if hasattr(_book, name):
        return getattr(_book, name)
    raise AttributeError(name)


def issue_session_cookies(resp, request, session: str, sso: str = "") -> None:
    """按 host 下发两枚 Cookie：deck_session host-only，deck_sso 父域短命只读。"""
    domain = net.sso_cookie_domain(request)
    secure = net.is_https(request.scope)
    if domain:
        resp.delete_cookie(
            COOKIE_NAME, path="/", domain=domain,
            httponly=True, secure=secure, samesite="lax",
        )
    if settings.cookie_split:
        if net.is_deck_host(request):
            resp.set_cookie(
                COOKIE_NAME, session, max_age=SESSION_TTL,
                httponly=True, secure=secure, samesite="lax", path="/",
            )
        if sso and domain:
            resp.set_cookie(
                SSO_COOKIE, sso, max_age=settings.sso_ttl, domain=domain,
                httponly=True, secure=secure, samesite="lax", path="/",
            )
    else:
        resp.set_cookie(
            COOKIE_NAME, session, max_age=SESSION_TTL, domain=domain,
            httponly=True, secure=secure, samesite="lax", path="/",
        )


def writable_cookie(scope) -> bool:
    """CSRF 用：当前请求是否带可写的 host-only v2 deck_session。"""
    from starlette.requests import Request

    cookies = Request(scope).cookies
    claims = _users.read_session_claims(cookies.get(COOKIE_NAME, ""))
    if claims and not claims.legacy and claims.aud == "session":
        user = _users.find_user_by_id(claims.uid)
        if user and claims.epoch == _users.session_epoch(user):
            return True
    if scope.get("path") == "/api/switch" and _users.parse_saved(
        cookies.get(SAVED_COOKIE, "")
    ):
        return True
    return False


async def bind_user(
    uid: str, svc: str, username: str, password: str, *, source: str = "self"
) -> None:
    """把某个用户的某应用账号绑进 vault：先真登一次拿 token，再落库。

    `svc` 先解析成底层绑定 key（`reader`/`krea` → `calibre`，decisions/0091）；
    失败不落库、不覆盖旧凭据。成功后写 `remote_id = token_user_id`（仅
    Emby/ABS 这类读进度也走同一身份的服务），并把验证时间记下来。
    """
    from .. import sso as sso_apps
    from ..adapters.emby import get_server_id as emby_server_id
    from . import catalog as catalog_svc

    binding_key = catalog_svc.resolve(svc)
    spec = sso_apps.get(binding_key)
    if spec is None or not spec.auth:
        raise ValueError("这个应用暂时不能在这里绑定")
    info = await sso_apps.resolve(spec.auth)(settings, username, password)
    _vault.set_credential(
        uid, binding_key, username, password,
        token=info["token"],
        token_user_id=info.get("user_id", ""),
        server_id=info.get("server_id", ""),
        refresh=info.get("refresh", ""),
        extra=info.get("extra", ""),
        source=source,
        verify_state="ok",
        last_verified_at=_vault.now_iso(),
    )
    user_id = str(info.get("user_id") or "")
    if binding_key in ("emby", "abs") and user_id:
        _user_repo.set_binding_identity(uid, binding_key, user_id)
    if binding_key == "emby" and not info.get("server_id"):
        try:
            sid = await emby_server_id(settings)
            if sid:
                _vault.update_token(uid, "emby", info["token"], user_id, sid)
        except Exception as exc:  # noqa: BLE001 - 取不到 server id 不影响绑定本身
            log.warning("emby server id lookup failed: %s", type(exc).__name__)


def _binding_row(uid: str, spec, row: dict | None) -> dict:
    """把一行绑定的内部形状整理成账号中心契约（不含凭据/内网地址）。"""
    from . import catalog as catalog_svc

    is_configured = catalog_svc.configured(spec)
    status, status_label = catalog_svc.status_of(row, spec, is_configured)
    needs_repair = bool(
        catalog_svc.mismatch_of(row)
        or str((row or {}).get("verify_state") or "") == "mismatch"
    )
    identity = catalog_svc.identity_of(row)
    shared = bool(identity and _user_repo.count_shared_identity(spec.binding_key, identity) > 1)
    return {
        "key": spec.key,
        "label": spec.label,
        "binding_key": spec.binding_key,
        "bound": catalog_svc.bound_of(row),
        "username": str((row or {}).get("username") or ""),
        "remote_user_id": str(
            (row or {}).get("remote_id") or (row or {}).get("token_user_id") or ""
        ),
        "capability": spec.capability,
        "required": spec.required,
        "configured": is_configured,
        "status": status,
        "status_label": status_label,
        "last_verified_at": str((row or {}).get("last_verified_at") or ""),
        "last_used_at": str((row or {}).get("last_used_at") or ""),
        "shared": shared,
        "source": str((row or {}).get("source") or ("legacy" if row else "")),
        "needs_repair": needs_repair,
        "default_then": spec.default_then,
        # 账号中心只下发显式公网 origin；没有就为空，页面禁用「打开」。
        "public_url": catalog_svc.public_url(spec),
        "related": catalog_svc.related(spec),
        "hints": catalog_svc.reader_config_hints() if spec.key == "reader" else [],
        "valid": catalog_svc.valid_of(status),
    }


def bindings_snapshot(uid: str) -> list[dict]:
    """列出账号中心的绑定行（不测活，只读库 + 配置）。

    先按 catalog 输出 5 个必需行（`reader` 行读 `calibre` 凭据），再追加其余
    应用；不出现 `calibre` 与 `reader` 两行指向同一凭据的重复展示。
    """
    from . import catalog as catalog_svc

    creds = _user_repo.credentials_of(uid)
    out = []
    seen: set[str] = set()
    for spec in catalog_svc.REQUIRED:
        row = creds.get(spec.binding_key)
        out.append(_binding_row(uid, spec, row))
        seen.add(spec.binding_key)
    for spec in catalog_svc.all_specs()[len(catalog_svc.REQUIRED):]:
        if spec.binding_key in seen:
            continue
        out.append(_binding_row(uid, spec, creds.get(spec.binding_key)))
    return out


def binding_of(user: dict) -> dict[str, str]:
    return _users.binding_of(user)


def set_role(uid: str, role: str):
    return _user_repo.set_role(uid, role)


def set_password_hash(uid: str, password_hash: str):
    return _user_repo.set_password_hash(uid, password_hash)


def session_claims(cookie: str):
    return _users.read_session_claims(cookie)


def safe_header(name: str) -> str:
    return _header_safe(name)


# 兼容旧调用名（router 已改用 accounts.*）。
issue_session_cookies = issue_session_cookies


def bind_error(exc: Exception) -> tuple[int, dict]:
    """把绑定上游异常翻译成旧 API 的 (status, body)。"""
    from ..adapters.base import AuthError, WriteError

    if isinstance(exc, ValueError):
        return 400, {"ok": False, "error": "bad_request", "hint": str(exc)}
    if isinstance(exc, AuthError):
        return 401, {"ok": False, "error": "auth_failed", "hint": str(exc)}
    hint = str(exc) if isinstance(exc, WriteError) else f"应用暂时联系不上：{exc}"
    return 502, {"ok": False, "error": "upstream_failed", "hint": hint}
