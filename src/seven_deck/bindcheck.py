"""绑定有效性检测（decisions/0091）。

旧实现写死内网 IP 与端口、在 async 路由里串行跑同步 `urllib`，
最多 14 项 × 6s。现在改为：

- 按 `sso.APPS` 的 `check_*` 真实验证（没有 `check` 的应用视为验不了，不探端口）；
- `asyncio.gather` 并发 + 单项 4s 超时，不阻塞事件循环；
- 结果写回 `bindings.verify_state` / `last_verified_at`，状态由服务端算；
- 401/认证失败 → `auth_failed`，超时/网络 → `unreachable`；
- 返回旧布尔兼容字段（`valid`）时由 catalog 的状态机统一派生。
"""

from __future__ import annotations

import asyncio
import logging

from .services import catalog as catalog_svc
from . import sso, vault
from .adapters.base import AuthError
from .core.config import settings
from .repository import users as user_repo

log = logging.getLogger(__name__)

TIMEOUT = 4.0

_OK = "ok"
_AUTH_FAILED = "auth_failed"
_UNREACHABLE = "unreachable"


def _display(svc: str) -> str:
    try:
        return catalog_svc.display_key(catalog_svc.resolve(svc))
    except ValueError:
        return svc


async def _check(uid: str, key: str, timeout: float) -> str:
    spec = sso.get(key)
    if spec is None:
        return _UNREACHABLE
    display = catalog_svc.spec_for_binding(key)
    row = user_repo.credential(uid, key)
    if display is None or not catalog_svc.configured(display):
        return "unconfigured"
    if not catalog_svc.bound_of(row):
        return "unbound"

    check = sso.resolve(spec.check)
    if check is not None:
        try:
            ok = await asyncio.wait_for(
                sso.call_check(
                    check, settings, _token(uid, key), str(row.get("token_user_id") or "")
                ),
                timeout,
            )
        except asyncio.TimeoutError:
            _record(uid, key, _UNREACHABLE)
            return _UNREACHABLE
        except AuthError:
            ok = False
        except Exception as exc:  # noqa: BLE001 - 网络/解析失败都归「连不上」
            log.warning("binding check failed (%s): %s", key, type(exc).__name__)
            _record(uid, key, _UNREACHABLE)
            return _UNREACHABLE
        if ok:
            _record(uid, key, _OK)
            return _OK

    # 验不过：有密码就静默重登一次（与 vault.ensure_token 同一策略）。
    cred = vault.get_credential(uid, key) or {}
    if not cred.get("password"):
        _record(uid, key, _AUTH_FAILED)
        return _AUTH_FAILED
    auth = sso.resolve(spec.auth)
    if auth is None:
        _record(uid, key, _AUTH_FAILED)
        return _AUTH_FAILED
    try:
        info = await asyncio.wait_for(
            auth(settings, str(cred.get("username") or ""), str(cred.get("password") or "")),
            timeout,
        )
    except AuthError:
        _record(uid, key, _AUTH_FAILED)
        return _AUTH_FAILED
    except asyncio.TimeoutError:
        _record(uid, key, _UNREACHABLE)
        return _UNREACHABLE
    except Exception as exc:  # noqa: BLE001
        log.warning("binding relogin failed (%s): %s", key, type(exc).__name__)
        _record(uid, key, _UNREACHABLE)
        return _UNREACHABLE
    vault.update_token(
        uid, key, str(info.get("token") or ""), str(info.get("user_id") or ""),
        str(info.get("server_id") or ""), str(info.get("refresh") or ""),
    )
    if key in ("emby", "abs") and info.get("user_id"):
        user_repo.set_binding_identity(uid, key, str(info["user_id"]))
    _record(uid, key, _OK)
    _audit_repair(uid, key, "bindcheck_relogin")
    return _OK


def _token(uid: str, key: str) -> str:
    cred = vault.get_credential(uid, key) or {}
    return str(cred.get("token") or "")


def _audit_repair(uid: str, key: str, action: str, *, ok: bool = True) -> None:
    """自动重登/修复必须留痕（U13，评审 P2-4）。

    只写服务、动作、结果与成员名；不写密码、token 或密文。
    """
    try:
        from .services import audit as audit_svc

        user = user_repo.get(uid) or {}
        audit_svc.record(
            "binding.repair",
            {
                "service": key,
                "display": catalog_svc.display_key(key),
                "trigger": "bindcheck",
                "action": action,
            },
            {"ok": bool(ok)},
            user=str(user.get("name") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - 审计失败不能影响绑定结果
        log.warning("binding repair audit failed (%s): %s", key, type(exc).__name__)


def _record(uid: str, key: str, state: str) -> None:
    """写回验证状态；写失败只记日志，不影响本次返回（0091）。"""
    try:
        user_repo.set_binding_verification(uid, key, state=state, verified_at=vault.now_iso())
    except Exception as exc:  # noqa: BLE001
        log.warning("binding verify write failed (%s): %s", key, type(exc).__name__)


async def verify_many(
    uid: str, keys: list[str] | None = None, timeout: float = TIMEOUT
) -> dict[str, str]:
    """并发验证；返回 {展示 key: state}。不传 keys = 验证全部绑定项。"""
    if keys:
        targets: list[str] = []
        for svc in keys:
            try:
                key = catalog_svc.resolve(svc)
            except ValueError:
                continue
            if key not in targets:
                targets.append(key)
    else:
        targets = [spec.binding_key for spec in catalog_svc.all_specs()]

    results = await asyncio.gather(
        *(_check(uid, key, timeout) for key in targets), return_exceptions=True
    )
    out: dict[str, str] = {}
    for key, item in zip(targets, results):
        state = _UNREACHABLE if isinstance(item, Exception) else str(item)
        out[catalog_svc.display_key(key)] = state
    return out


async def verify_one(uid: str, svc: str, timeout: float = TIMEOUT) -> str:
    """单项验证，返回底层 state（调用方按展示 key 组装响应）。"""
    key = catalog_svc.resolve(svc)
    return await _check(uid, key, timeout)
