"""家庭账号：每人一个账号，存 `.data/users.json`。

规矩（decisions/0011）：
- 只有「家里人的账号」：姓名 + 密码，本地哈希，不引第三方依赖。
- 第一个创建的账号自动成为管理员（管理员负责添加成员、分配各应用账号）。
- 登录成功发一块 HttpOnly cookie（HMAC 签名，30 天），页面从此不用再填口令。
- 每个账号可以绑定自己在 Emby / Audiobookshelf 里的用户 id（管理员分配），
  绑定后 deck 显示的就是这个人的进度；没绑定就退回管理员默认（原行为）。

账号文件不进 git（`.data/` 已 gitignore），密码哈希用的是标准库 PBKDF2。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path
from typing import Any

from .audit import data_dir

COOKIE_NAME = "deck_session"
SESSION_TTL = 30 * 24 * 3600  # 30 天
PBKDF2_ITERS = 200_000

_USERS_FILE = data_dir() / "users.json"
_SESSION_FILE = data_dir() / "session.key"


# ── 密码哈希 ────────────────────────────────────────────────────────────

def _pbkdf2(password: str, salt: bytes, iters: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters).hex()


def hash_password(password: str) -> str:
    """存盘格式：pbkdf2$<轮数>$<盐>$<哈希>。轮数写在 salts 里，以后能单独升级。"""
    salt = secrets.token_bytes(16)
    iters = PBKDF2_ITERS
    return f"pbkdf2${iters}${salt.hex()}${_pbkdf2(password, salt, iters)}"


def verify_password(password: str, stored: str) -> bool:
    parts = (stored or "").split("$")
    if len(parts) != 4 or parts[0] != "pbkdf2":
        return False
    try:
        iters = int(parts[1])
        salt = bytes.fromhex(parts[2])
        good = bytes.fromhex(parts[3])
    except (ValueError, TypeError):
        return False
    if iters <= 0 or not salt or not good:
        return False
    candidate = _pbkdf2(password, salt, iters)
    return hmac.compare_digest(candidate, good.hex())


# ── 账号存取 ────────────────────────────────────────────────────────────

def _load() -> dict[str, Any]:
    if not _USERS_FILE.exists():
        return {"users": []}
    try:
        raw = json.loads(_USERS_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"users": []}
    users = raw.get("users")
    if not isinstance(users, list):
        return {"users": []}
    return {"users": [u for u in users if isinstance(u, dict)]}


def _save(data: dict[str, Any]) -> None:
    """原子写入：先写临时文件再改名，断电也不会写坏账号文件。"""
    _USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _USERS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_USERS_FILE)


def list_users() -> list[dict[str, Any]]:
    """对外展示前先抹掉密码字段——除了哈希，谁都不该在内存里见到它。"""
    return [public_view(u) for u in _load()["users"]]


def count_users() -> int:
    return len(_load()["users"])


def public_view(user: dict[str, Any]) -> dict[str, Any]:
    # 局部导入：vault 只在函数里反查 users，模块级互相引会成环
    from . import vault

    uid = user.get("id") or ""
    return {
        "id": uid,
        "name": user.get("name") or "",
        "role": user.get("role") or "member",
        "bindings": dict(user.get("bindings") or {}),
        # 免登录绑定状态只给「绑没绑」布尔；账号名走 /api/bind 给本人看
        "vault": {svc: vault.has(uid, svc) for svc in ("emby", "abs")},
        "created": user.get("created") or "",
    }


def find_user(name: str) -> dict[str, Any] | None:
    name = (name or "").strip()
    for u in _load()["users"]:
        if (u.get("name") or "").strip().lower() == name.lower():
            return u
    return None


def find_user_by_id(uid: str) -> dict[str, Any] | None:
    for u in _load()["users"]:
        if u.get("id") == uid:
            return u
    return None


def check_login(name: str, password: str) -> dict[str, Any] | None:
    """对得上就返回用户，对不上返回 None。两种失败不区分，防止枚举姓名。"""
    user = find_user(name)
    if not user:
        # 仍然跑一次哈希，让人猜不出「这个姓名不存在」
        hash_password(password or "x")
        return None
    if not verify_password(password or "", user.get("password_hash") or ""):
        return None
    return user


def add_user(name: str, password: str, role: str = "member") -> dict[str, Any]:
    """新增账号。库是空的时，第一个账号强制是管理员。"""
    name = (name or "").strip()
    if not name or len(name) > 20:
        raise ValueError("姓名要 1-20 个字")
    if len(password or "") < 4:
        raise ValueError("密码至少 4 位")
    if find_user(name):
        raise ValueError("这个名字已经有人用了")
    data = _load()
    role = "admin" if not data["users"] else (role if role in ("admin", "member") else "member")
    user = {
        "id": "u_" + secrets.token_hex(6),
        "name": name,
        "role": role,
        "password_hash": hash_password(password),
        "bindings": {},
        "created": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
    }
    data["users"].append(user)
    _save(data)
    return public_view(user)


def update_user(uid: str, password: str | None = None, bindings: dict | None = None) -> dict[str, Any] | None:
    data = _load()
    user = next((u for u in data["users"] if u.get("id") == uid), None)
    if not user:
        return None
    if password is not None:
        if len(password) < 4:
            raise ValueError("密码至少 4 位")
        user["password_hash"] = hash_password(password)
    if bindings is not None:
        if not isinstance(bindings, dict):
            raise ValueError("绑定必须是一张表")
        user["bindings"] = {
            k: str(v).strip() for k, v in bindings.items() if k in ("emby", "abs")
        }
    _save(data)
    return public_view(user)


def delete_user(uid: str) -> bool:
    data = _load()
    users = [u for u in data["users"] if u.get("id") != uid]
    if len(users) == len(data["users"]):
        return False
    if users and not any(u.get("role") == "admin" for u in users):
        raise ValueError("不能删除最后一个管理员")
    _save({"users": users})
    return True


# ── 会话（cookie） ─────────────────────────────────────────────────────

def _secret() -> bytes:
    """会话签名密钥：第一次自动生成，存 `.data/session.key`（不进 git）。"""
    if not _SESSION_FILE.exists():
        _SESSION_FILE.parent.mkdir(parents=True, exist_ok=True)
        _SESSION_FILE.write_text(secrets.token_hex(32), encoding="utf-8")
    try:
        return bytes.fromhex(_SESSION_FILE.read_text(encoding="utf-8").strip())
    except (ValueError, OSError):
        return secrets.token_bytes(32)


def make_session(uid: str) -> str:
    """`uid.到期秒.hmac(uid.到期秒)`。签名对了且没到期才算数。"""
    exp = str(int(time.time()) + SESSION_TTL)
    body = f"{uid}.{exp}"
    sig = hmac.new(_secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def read_session(value: str) -> str | None:
    """验一块会话。合法且没到期 → 返回 uid；否则 None。"""
    parts = (value or "").split(".")
    if len(parts) != 3:
        return None
    uid, exp, sig = parts
    body = f"{uid}.{exp}"
    good = hmac.new(_secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good):
        return None
    try:
        if float(exp) < time.time():
            return None
    except ValueError:
        return None
    return uid


def from_request(cookies: dict[str, str]) -> dict[str, Any] | None:
    """从 cookie 里恢复当前用户。没有 / 坏了 / 人被删了 → None。"""
    uid = read_session(cookies.get(COOKIE_NAME, ""))
    if not uid:
        return None
    user = find_user_by_id(uid)
    return public_view(user) if user else None


def binding_of(user: dict[str, Any] | None) -> dict[str, str]:
    """这个人的应用账号绑定。空绑定返回空表 = 沿用管理员默认。"""
    if not user:
        return {}
    bindings = user.get("bindings") or {}
    return {k: v for k, v in bindings.items() if k in ("emby", "abs") and v}


def data_file() -> Path:
    return _USERS_FILE
