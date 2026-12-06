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

from . import db
from .config import settings
from .repository import users as user_repo

log = logging.getLogger(__name__)

#: 仅为兼容旧测试 monkeypatch 而保留的占位；生产代码不再读写这两个文件。
_VAULT_FILE = None
_KEY_FILE = None

#: 支持免登录的应用清单——跟着 sso 表走（0017），加应用不用改这里
from .sso import APPS as _SSO_APPS

SERVICES = tuple(a.key for a in _SSO_APPS)


def now_iso() -> str:
    """统一时间格式：UTC ISO8601（与 DB/健康探测一致，跨时区可比较）。"""
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


class VaultError(RuntimeError):
    """代登录失败（密码失效 / 应用挂了）。deck-go 的错误页与绑定界面共用。"""


def _harden(path) -> None:
    """落盘的密钥/密文只许本账号读：umask 别指望，写完直接收权限。"""
    try:
        os.chmod(path, 0o600)
    except OSError:  # noqa: BLE001 - 某些挂载点改不了就别挡道
        pass


def _key_path():
    return db.data_dir() / "vault.key"


def _fernet() -> Fernet:
    """对称加密密钥：第一次自动生成，落 `.data/vault.key`（0600，不进 git）。"""
    path = _key_path()
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(Fernet.generate_key().decode("ascii"))
                fh.flush()
                os.fsync(fh.fileno())
    _harden(path)
    for _ in range(40):
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                return Fernet(raw)
        except (ValueError, OSError):
            pass
        time.sleep(0.005)
    raise VaultError(f"凭据密钥不可读：{path}")


def _load() -> dict[str, Any]:
    """兼容旧调用：嵌套的 {uid: {svc: row}}，数据来自 bindings 表。"""
    return user_repo.all_credentials()


def _save(data: dict[str, Any]) -> None:
    """兼容旧调用：整表同步凭据列到 SQLite（不动 remote_id）。"""
    with db.write_tx() as con:
        seen: set[tuple[str, str]] = set()
        for uid, rows in (data or {}).items():
            if not isinstance(rows, dict):
                continue
            for svc, row in rows.items():
                if not isinstance(row, dict):
                    continue
                seen.add((str(uid), str(svc)))
                con.execute(
                    "INSERT INTO bindings(user_id, service, remote_id, username, secret_enc, "
                    "token_user_id, server_id, updated) VALUES(?,?,'',?,?,?,?,?) "
                    "ON CONFLICT(user_id, service) DO UPDATE SET username=excluded.username, "
                    "secret_enc=excluded.secret_enc, token_user_id=excluded.token_user_id, "
                    "server_id=excluded.server_id, updated=excluded.updated",
                    (
                        str(uid),
                        str(svc),
                        str(row.get("username") or ""),
                        str(row.get("secret_enc") or ""),
                        str(row.get("token_user_id") or ""),
                        str(row.get("server_id") or ""),
                        str(row.get("updated") or ""),
                    ),
                )
        for row in con.execute(
            "SELECT user_id, service FROM bindings WHERE secret_enc <> '' OR username <> '' "
            "OR token_user_id <> ''"
        ).fetchall():
            key = (str(row["user_id"]), str(row["service"]))
            if key not in seen:
                con.execute(
                    "UPDATE bindings SET username='', secret_enc='', token_user_id='', "
                    "server_id='', updated='' WHERE user_id=? AND service=?",
                    key,
                )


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
    *,
    source: str = "self",
    verify_state: str = "",
    last_verified_at: str = "",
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
    blob = _fernet().encrypt(
        json.dumps(
            {"password": password, "token": token, "refresh": refresh, "extra": extra},
            ensure_ascii=False,
        ).encode("utf-8")
    ).decode("ascii")
    user_repo.set_credential(
        uid,
        svc,
        username=username,
        secret_enc=blob,
        token_user_id=token_user_id,
        server_id=server_id,
        updated=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        source=source,
        verify_state=verify_state,
        last_verified_at=last_verified_at,
    )


def get_credential(uid: str, svc: str) -> dict[str, Any] | None:
    """解密取回。没存过 → None；坏密钥/坏密文 → None（绑过的要重新绑）。"""
    row = user_repo.credential(uid, svc)
    if not row or not row.get("secret_enc"):
        return None
    try:
        secret = json.loads(_fernet().decrypt(row["secret_enc"].encode("ascii")))
    except (InvalidToken, ValueError, json.JSONDecodeError):
        return None
    return {
        "username": row.get("username") or "",
        "password": secret.get("password") or "",
        "token": secret.get("token") or "",
        "refresh": secret.get("refresh") or "",
        "extra": secret.get("extra") or "",
        "token_user_id": row.get("token_user_id") or "",
        "server_id": row.get("server_id") or "",
    }


def verify_state_of(uid: str, svc: str) -> str:
    """绑定验证状态（服务端内部用；不把凭据/内网地址带进 API）。"""
    row = user_repo.credential(uid, svc)
    return str((row or {}).get("verify_state") or "")


def username_of(uid: str, svc: str) -> str:
    """只回应用账号名（展示用），不碰密文。"""
    row = user_repo.credential(uid, svc)
    return (row or {}).get("username") or ""


def has(uid: str, svc: str) -> bool:
    row = user_repo.credential(uid, svc)
    return bool(row and (row.get("username") or row.get("secret_enc") or row.get("token_user_id")))


def clear(uid: str, svc: str) -> bool:
    return user_repo.clear_credential(uid, svc)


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
    for _attempt in range(3):
        row = user_repo.credential(uid, svc)
        if not row or not row.get("secret_enc"):
            return
        expected_secret = str(row["secret_enc"])
        try:
            secret = json.loads(_fernet().decrypt(expected_secret.encode("ascii")))
        except (InvalidToken, ValueError):
            return
        secret["token"] = token
        if refresh:
            secret["refresh"] = refresh
        new_secret = _fernet().encrypt(
            json.dumps(secret, ensure_ascii=False).encode("utf-8")
        ).decode("ascii")
        token_user = token_user_id or row.get("token_user_id") or ""
        server = server_id or row.get("server_id") or ""
        updated = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime())
        # 乐观并发：密文被别的进程换掉时返回 False，重新读取后再算一次，
        # 避免把新 token 用旧密文覆盖掉（评审 P2-3）。
        if user_repo.update_credential_token(
            uid,
            svc,
            secret_enc=new_secret,
            token_user_id=str(token_user),
            server_id=str(server),
            updated=updated,
            expected_secret_enc=expected_secret,
        ):
            return


def touch_used(uid: str, svc: str) -> bool:
    """记录一次「会话真正交给应用」的时间（/deck-go 验票成功之后）。"""
    return user_repo.touch_binding_used(uid, svc, used_at=now_iso())


def find_user_by_svc_username(svc: str, username: str) -> str | None:
    """反查：这个应用上的这个账号，绑在哪位 deck 成员身上。

    免登录用（2026-11-01）：CW 那侧登录态确认了「我是 book 上的 tinyseven」，
    回到 deck 就得知道「那是 deck 的谁」——靠绑定表反查，比按用户名猜准得多。
    """
    return user_repo.find_user_by_service_username(svc, username)


def status(uid: str) -> dict[str, Any]:
    """给本人看的状态：绑定了哪些应用的哪些账号名（不含密码/token）。"""
    rows = user_repo.credentials_of(uid)
    return {
        svc: (
            {"username": rows[svc].get("username") or ""}
            if svc in rows
            and (
                rows[svc].get("username")
                or rows[svc].get("secret_enc")
                or rows[svc].get("token_user_id")
            )
            else None
        )
        for svc in SERVICES
    }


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
                source="env_seed",
            )
            seeded.append("emby")
        if abs_token and "abs" not in rows:
            set_credential(uid, "abs", username=SEED_NAME, password="", token=abs_token,
                           source="env_seed")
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
            source="env_seed",
            verify_state="ok",
            last_verified_at=now_iso(),
        )
        seeded.append(svc)
    return seeded


# 播种时只用于展示的应用账号名：这就是 .env 密钥的主人（recon/emby.md、
# recon/audiobookshelf.md 的管理员账号）。换人时清 vault 重播即可。
SEED_NAME = "tinyseven"


def _audit_repair(uid: str, svc: str, action: str, *, ok: bool = True) -> None:
    """自动修复身份也要写审计（U13，评审 P2-4）；不含密码/令牌。"""
    try:
        from .services import audit as audit_svc

        user = user_repo.get(uid) or {}
        audit_svc.record(
            "binding.repair",
            {"service": svc, "trigger": "token_refresh", "action": action},
            {"ok": bool(ok)},
            user=str(user.get("name") or ""),
        )
    except Exception as exc:  # noqa: BLE001 - 审计失败不能回滚已完成的修复
        log.warning("vault repair audit failed (%s): %s", svc, type(exc).__name__)


def _reconcile_identity(uid: str, svc: str, token_user_id: str) -> None:
    """静默重登后对齐 remote_id/token_user_id（decisions/0088）。

    - remote_id 为空 → 回填成换票身份（不猜历史，只补空值）；
    - 两者不一致 → 保持原值并标 mismatch，账号中心提示重绑，不静默覆盖；
    - 一致 → verify_state=ok。

    这三种结果都可能改变「读进度用谁」，自动路径必须留审计（评审 P2-4）。
    """
    row = user_repo.credential(uid, svc) or {}
    remote = str(row.get("remote_id") or "")
    token_user = str(token_user_id or row.get("token_user_id") or "")
    if not remote and token_user:
        user_repo.set_binding_identity(uid, svc, token_user)
        user_repo.set_binding_verification(uid, svc, state="ok", verified_at=now_iso())
        _audit_repair(uid, svc, "identity_backfilled")
    elif remote and token_user and remote != token_user:
        user_repo.set_binding_verification(uid, svc, state="mismatch", verified_at=now_iso())
        _audit_repair(uid, svc, "identity_mismatch", ok=False)
    else:
        user_repo.set_binding_verification(uid, svc, state="ok", verified_at=now_iso())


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
            raise VaultError(f"没存 {spec.label} 密码，请到「账号中心」重新绑定")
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
            raise VaultError("令牌已失效且没存密码，请到「账号中心」重新绑定")
        cred = await auth(settings, cred["username"], cred["password"])
        update_token(uid, svc, cred["token"], cred.get("user_id", ""), cred.get("server_id", ""), cred.get("refresh", ""))
        _reconcile_identity(uid, svc, cred.get("user_id", ""))
        _audit_repair(uid, svc, "ensure_token_relogin")
    else:
        # 体检通过也算一次真实验证；不改 remote_id，只刷新验证时间。
        user_repo.set_binding_verification(uid, svc, state="ok", verified_at=now_iso())
    if svc == "emby" and not cred.get("server_id"):
        from .adapters.emby import get_server_id as emby_server_id

        sid = await emby_server_id(settings)
        if sid:
            update_token(uid, "emby", cred["token"], cred["token_user_id"] or cred.get("user_id", ""), sid)
            cred["server_id"] = sid
    if not cred.get("token"):
        raise VaultError("拿不到有效的应用令牌，请重新绑定")
    return cred
