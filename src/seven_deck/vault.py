"""凭据保险柜（decisions/0012）。

家庭多用户（0011）只记了「在哪个应用是谁」——用户 id 绑定，够读进度。
但要「点卡片直接进应用、不见登录框」，deck 必须能替这个人拿到**该应用的账号令牌**：

- Emby / ABS 的 web 版都要把 AccessToken 存进各自站点的 localStorage，
  token 只能由「知道这个人应用密码的一方」换取（实测两家的管理员密钥都
  不能凭空给别的用户发 token：`/Users/{Id}/Authenticate` 401，`/users` 建的
  号 token 属于新号自己）。
- 于是每个成员在自己账号里**输入一次**应用的账号密码，deck 代登一次、
  把拿到的 token 存起来，之后 SSO 直达全靠它；密码也加密留一份，
  为了 token 失效（被改密/吊销）时静默重换，不再打扰人。

风险态度（0012 记录）：这推翻了 0011「不收应用密码」的立场，换来
「登录 deck 之后全家应用不再要密码」。凭据用 Fernet 对称加密落盘，
密钥 `.data/vault.key` 只存在于 NAS；密文只在 handoff 那一跳进入
一次性票据（30 秒、单次用）。这里不记任何审计外的日志。

密码哈希（deck 自己的账号）在 users.py；这里存的是「别人家的密码」。
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

from .audit import data_dir
from .config import settings

log = logging.getLogger(__name__)

_VAULT_FILE = data_dir() / "vault.json"
_KEY_FILE = data_dir() / "vault.key"

#: 支持免登录的应用清单——跟着 sso 表走（0017），加应用不用改这里
from .sso import APPS as _SSO_APPS

SERVICES = tuple(a.key for a in _SSO_APPS)


class VaultError(RuntimeError):
    """代登录失败（密码失效 / 应用挂了）。deck-go 的错误页与绑定界面共用。"""


def _harden(path) -> None:
    """落盘的密钥/密文只许本账号读：umask 别指望，写完直接收权限。"""
    try:
        os.chmod(path, 0o600)
    except OSError:  # noqa: BLE001 - 某些挂载点改不了就别挡道
        pass


def _fernet() -> Fernet:
    """对称加密密钥：第一次自动生成，落 `.data/vault.key`（不进 git）。"""
    if not _KEY_FILE.exists():
        _KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        _KEY_FILE.write_text(Fernet.generate_key().decode("ascii"), encoding="utf-8")
        _harden(_KEY_FILE)
    return Fernet(_KEY_FILE.read_text(encoding="utf-8").strip())


def _load() -> dict[str, Any]:
    if not _VAULT_FILE.exists():
        return {}
    try:
        raw = json.loads(_VAULT_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(data: dict[str, Any]) -> None:
    _VAULT_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _VAULT_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_VAULT_FILE)
    _harden(_VAULT_FILE)


def probe_key() -> dict[str, Any]:
    """只读检查 vault key 是否可用（ready 用）。**绝不自动生成 key。**

    - key 不存在且 vault 为空 → unknown（还没启用加密）；
    - key 不存在但有密文 → degraded；
    - key 非法 / 解密失败 → degraded；
    - 无密文 → 用该 key 做一次内存 encrypt→decrypt 往返；
    - 有密文 → 解密第一条并验证 JSON。
    """
    if _VAULT_FILE.exists():
        try:
            data = json.loads(_VAULT_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"status": "degraded", "detail": "invalid_vault_file"}
        if not isinstance(data, dict):
            return {"status": "degraded", "detail": "invalid_vault_file"}
    else:
        data = {}
    has_cipher = False
    first_secret = ""
    for rows in data.values():
        if not isinstance(rows, dict):
            continue
        for row in rows.values():
            if isinstance(row, dict) and row.get("secret_enc"):
                has_cipher = True
                first_secret = str(row["secret_enc"])
                break
        if has_cipher:
            break

    if not _KEY_FILE.exists():
        if has_cipher:
            return {"status": "degraded", "detail": "key_missing_with_ciphertext"}
        return {"status": "unknown", "detail": "key_missing_no_ciphertext"}

    try:
        key = _KEY_FILE.read_text(encoding="utf-8").strip()
        fernet = Fernet(key)
    except Exception:  # noqa: BLE001 - 损坏的 key 只需报告，不带出内容
        return {"status": "degraded", "detail": "invalid_key"}

    if has_cipher:
        try:
            plain = fernet.decrypt(first_secret.encode("ascii"))
            if not isinstance(json.loads(plain), dict):
                raise ValueError("not a json object")
        except Exception:  # noqa: BLE001
            return {"status": "degraded", "detail": "decrypt_failed"}
        return {"status": "ok", "detail": "decrypt_ok"}

    try:
        probe_bytes = b"seven-deck-vault-probe"
        if fernet.decrypt(fernet.encrypt(probe_bytes)) != probe_bytes:
            raise ValueError("roundtrip mismatch")
    except Exception:  # noqa: BLE001
        return {"status": "degraded", "detail": "roundtrip_failed"}
    return {"status": "ok", "detail": "roundtrip"}


def set_credential(
    uid: str,
    svc: str,
    username: str,
    password: str,
    token: str,
    token_user_id: str = "",
    server_id: str = "",
    refresh: str = "",
    extra: str = "",
) -> None:
    """存某个成员在某个应用的登录凭据（加密）。重复执行 = 覆盖为最新。

    `password` 可为空串：管理员的密钥类 token（EMBY_API_KEY / ABS_API_KEY）
    本来就是长期有效的本人令牌（实用事实：这枚 key 在自家 Emby 上就是
    tinyseven 身份），播进来直接能用，没有密码也不需要重登。

    `extra` 是可选的一包 JSON 文本（Kavita 这类要把整包用户对象写进浏览器
    的应用用；见 decisions/0063）。里面**不许含 token**——令牌永远走
    token/refresh 字段现取现写，避免两处不同步。
    """
    if svc not in SERVICES:
        raise ValueError(f"不认识的应用：{svc}")
    _remember_secrets({"password": password, "token": token, "refresh": refresh})
    blob = _fernet().encrypt(
        json.dumps(
            {"password": password, "token": token, "refresh": refresh, "extra": extra},
            ensure_ascii=False,
        ).encode("utf-8")
    ).decode("ascii")
    data = _load()
    row = data.setdefault(uid, {})
    row[svc] = {
        "username": username,
        "secret_enc": blob,
        "token_user_id": token_user_id,
        "server_id": server_id,
        "updated": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
    }
    _save(data)


def _remember_secrets(values: dict[str, Any]) -> None:
    """把解密出来的凭据登记到日志脱敏器（只存内存，不打印）。"""
    from .observability import register_secret

    for key in ("password", "token", "refresh"):
        register_secret(values.get(key) if isinstance(values.get(key), str) else "")


def get_credential(uid: str, svc: str) -> dict[str, Any] | None:
    """解密取回。没存过 → None；坏密钥/坏密文 → None（绑过的要重新绑）。"""
    row = (_load().get(uid) or {}).get(svc)
    if not row or not row.get("secret_enc"):
        return None
    try:
        secret = json.loads(_fernet().decrypt(row["secret_enc"].encode("ascii")))
    except (InvalidToken, ValueError, json.JSONDecodeError):
        return None
    out = {
        "username": row.get("username") or "",
        "password": secret.get("password") or "",
        "token": secret.get("token") or "",
        "refresh": secret.get("refresh") or "",
        "extra": secret.get("extra") or "",
        "token_user_id": row.get("token_user_id") or "",
        "server_id": row.get("server_id") or "",
    }
    # 凭据可能在异常消息里被意外带出；取用时旁路登记，由统一脱敏器兜底。
    _remember_secrets(out)
    return out


def username_of(uid: str, svc: str) -> str:
    """只回应用账号名（展示用），不碰密文。"""
    row = (_load().get(uid) or {}).get(svc)
    return (row or {}).get("username") or ""


def has(uid: str, svc: str) -> bool:
    return bool((_load().get(uid) or {}).get(svc))


def clear(uid: str, svc: str) -> bool:
    data = _load()
    row = data.get(uid) or {}
    if svc not in row:
        return False
    del row[svc]
    if not row:
        data.pop(uid, None)
    _save(data)
    return True


def update_token(
    uid: str,
    svc: str,
    token: str,
    token_user_id: str = "",
    server_id: str = "",
    refresh: str = "",
) -> None:
    """只换 token 不动密码（ensure_token 静默重登之后调用）。

    `refresh` 是可选的刷新令牌（WeKnora 这类给了刷新令牌的应用存一份，
    注入时一起写进浏览器，避免短命 access_token 到期就掉登录）。
    """
    data = _load()
    row = (data.get(uid) or {}).get(svc)
    if not row or not row.get("secret_enc"):
        return
    try:
        secret = json.loads(_fernet().decrypt(row["secret_enc"].encode("ascii")))
    except (InvalidToken, ValueError):
        return
    secret["token"] = token
    if refresh:
        secret["refresh"] = refresh
    _remember_secrets({"token": token, "refresh": refresh})
    row["secret_enc"] = _fernet().encrypt(json.dumps(secret, ensure_ascii=False).encode("utf-8")).decode("ascii")
    row["token_user_id"] = token_user_id or row.get("token_user_id") or ""
    row["server_id"] = server_id or row.get("server_id") or ""
    row["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
    _save(data)


def find_user_by_svc_username(svc: str, username: str) -> str | None:
    """反查：这个应用上的这个账号，绑在哪位 deck 成员身上。

    免登录用（2026-11-01）：CW 那侧登录态确认了「我是 book 上的 tinyseven」，
    回到 deck 就得知道「那是 deck 的谁」——靠绑定表反查，比按用户名猜准得多。
    """
    want = (username or "").strip().lower()
    if not want:
        return None
    for uid, rows in (_load() or {}).items():
        row = (rows or {}).get(svc) or {}
        if (row.get("username") or "").strip().lower() == want:
            return uid
    return None


def status(uid: str) -> dict[str, Any]:
    """给本人看的状态：绑定了哪些应用的哪些账号名（不含密码/token）。"""
    rows = _load().get(uid) or {}
    return {svc: ({"username": rows[svc].get("username") or ""} if svc in rows else None) for svc in SERVICES}


# ── token 保鲜：不行就静默重登 ────────────────────────────────────────

def seed_from_env() -> list[str]:
    """把 `.env` 里管理员的长期密钥播进凭据库（decisions/0012）。

    EMBY_API_KEY / ABS_API_KEY 本来就是 tinyseven 本人的长期令牌，读进度一直
    在用。把它们播到**管理员** deck 账号名下，管理员的免登录开箱即用；
    家人之间不受影响（各绑各的）。只播没绑过的应用，重复执行无害：
    管理员在应用里有没有这个号无所谓——token 本身就是身份。
    Calibre-Web 没有长期密钥，只能拿账号密码现登一次（0014）：配了
    `CALIBRE_USER` / `CALIBRE_PASSWORD` 才播；没配就等本人绑一次。
    返回播过的应用列表。
    """
    from . import users as users_mod

    seeded: list[str] = []
    emby_token = settings.emby_key
    abs_token = settings.abs_key
    if not (emby_token or abs_token):
        return seeded
    for user in users_mod._load()["users"]:
        if user.get("role") != "admin":
            continue
        uid = user.get("id") or ""
        if not uid:
            continue
        rows = _load().get(uid) or {}
        if emby_token and "emby" not in rows:
            set_credential(
                uid, "emby",
                username=SEED_NAME,
                password="",
                token=emby_token,
                token_user_id=settings.emby_user,
                server_id="",
            )
            seeded.append("emby")
        if abs_token and "abs" not in rows:
            set_credential(uid, "abs", username=SEED_NAME, password="", token=abs_token)
            seeded.append("abs")
    return seeded


async def seed_calibre() -> list[str]:
    """Calibre-Web 没有长期令牌，只能拿 `.env` 里的账号密码现登一次（0014）。

    没配 `CALIBRE_USER` / `CALIBRE_PASSWORD` 就什么都不做——本人绑一次也一样，
    只是多点一下。返回播过的应用列表。
    """
    return await _seed_with_password("calibre", settings.calibre_user, settings.calibre_pass)


async def seed_moviepilot() -> list[str]:
    """MoviePilot 同样要现登一次（0016）。"""
    return await _seed_with_password("moviepilot", settings.mp_user, settings.mp_pass)


async def _seed_with_password(svc: str, username: str, password: str) -> list[str]:
    """用 `.env` 里的账号密码给**管理员**播一次这个应用的绑定。

    没配就不播——本人绑一次也一样，只是多点一下。
    """
    from importlib import import_module

    from . import users as users_mod

    if not (username and password):
        return []
    mod = import_module(f".adapters.{svc}", package=__package__)
    svc_auth = mod.authenticate

    seeded: list[str] = []
    for user in users_mod._load()["users"]:
        if user.get("role") != "admin":
            continue
        uid = user.get("id") or ""
        if not uid:
            continue
        rows = _load().get(uid) or {}
        if svc in rows:
            continue
        try:
            info = await svc_auth(settings, username, password)
        except Exception as exc:  # noqa: BLE001 - 播不上就等本人绑
            log.warning("vault: %s 播种失败：%s", svc, exc)
            continue
        set_credential(
            uid, svc,
            username=username,
            password=password,
            token=info["token"],
            token_user_id=info.get("user_id", ""),
            refresh=info.get("refresh", ""),
            extra=info.get("extra", ""),
        )
        seeded.append(svc)
    return seeded


# 播种时只用于展示的应用账号名：这就是 .env 密钥的主人（recon/emby.md、
# recon/audiobookshelf.md 的管理员账号）。换人时清 vault 重播即可。
SEED_NAME = "tinyseven"


async def ensure_token(svc: str, uid: str) -> dict[str, Any]:
    """把这个成员在这个应用的 token 保证是能用的，返回凭据。

    **按表走**（sso.py）：每个应用自己说怎么验、怎么重登。新增应用不用改这里。
    检查挂了（401/失效）就用存的密码重登一次；重登也失败 = VaultError，
    交给绑定界面解决。
    卫生：deck-go 本身是低频动作（票据 30 秒一次性），不做缓存。
    """
    from . import sso
    from .adapters.base import AuthError

    svc = svc.lower()
    spec = sso.get(svc)
    if spec is None:
        raise VaultError(f"不认识的应用：{svc}")
    cred = get_credential(uid, svc)
    if cred is None:
        raise VaultError("这个成员还没绑定应用的账号")

    # 只做「浏览器侧登录」的应用（会话绑客户端 IP/UA）：用服务端登录做一次体检，
    # 体检过了才把账号密码交给页面（密码只在这一跳里出现一次）
    if spec.kind == "browser_login":
        if not cred["password"]:
            raise VaultError(f"没存 {spec.label} 密码，请到「应用绑定」重新绑定")
        try:
            await sso.resolve(spec.auth)(settings, cred["username"], cred["password"])
        except AuthError as exc:
            raise VaultError(f"{spec.label} 登录失败：{exc}；请重新绑定") from exc
        except Exception as exc:  # noqa: BLE001 - 网络抖动别拦死，交给浏览器试
            log.warning("vault: %s 体检失败（交给浏览器再试）：%s", svc, exc)
        return cred

    check = sso.resolve(spec.check)
    auth = sso.resolve(spec.auth)
    try:
        ok = await sso.call_check(check, settings, cred["token"], cred["token_user_id"])
    except Exception:  # noqa: BLE001 - 服务抖动按「未知」处理，别把人拦死
        ok = True
    if not ok:
        if not cred["password"]:
            raise VaultError("令牌已失效且没存密码，请到「应用绑定」重新绑定")
        cred = await auth(settings, cred["username"], cred["password"])
        update_token(uid, svc, cred["token"], cred.get("user_id", ""), cred.get("server_id", ""), cred.get("refresh", ""))
    if svc == "emby" and not cred.get("server_id"):
        from .adapters.emby import get_server_id as emby_server_id

        sid = await emby_server_id(settings)
        if sid:
            update_token(uid, "emby", cred["token"], cred["token_user_id"] or cred.get("user_id", ""), sid)
            cred["server_id"] = sid
    if not cred.get("token"):
        raise VaultError("拿不到有效的应用令牌，请重新绑定")
    return cred
