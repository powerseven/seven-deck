"""家庭账号：每人一个账号，存 SQLite `users` 表（decisions/0084）。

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
import os
import secrets
import time
from pathlib import Path
from typing import Any

from . import db
from .repository import users as user_repo

COOKIE_NAME = "deck_session"
#: 这台设备上登录过的成员（逗号分隔的会话值），供「谁在用」快速切换（decisions/0031）
SAVED_COOKIE = "deck_saved"
SESSION_TTL = 30 * 24 * 3600  # 30 天
PBKDF2_ITERS = 200_000

#: 仅为兼容旧测试的 monkeypatch 而保留的占位；生产代码不再读写这两个文件。
_USERS_FILE = None
_SESSION_FILE = None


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

# ── 可见性配置（2026-11-05，decisions/0076）──────────────────────────
# 每个用户一份 visibility：管他首页看到什么。
#   modules  : 模块开关（now/services/music/ask/brief）
#   services : 服务 id 白名单（来自 services.yaml）；None/缺省 = 按角色默认
#   ext      : 外网收藏 id 白名单（ext-*）
# 没配置时按角色给默认：admin 全开（None 表示不过滤）；member 只有内容入口。

MODULES = ["now", "services", "music", "ask", "brief"]

# 2026-11-05 用户要求：今日简报整块没用了，默认关闭（键保留，管理员可给个别人开）
DEFAULT_MODULES = ["now", "services", "music", "ask"]

# member 默认可见的服务（5 个内容入口）
# 2026-11-29：`emby-music` 已并入 `music`（services.yaml 去重，0083）。
MEMBER_DEFAULT_SERVICES = ["emby", "music", "tingshu", "podcast", "reader"]

#: 已删除的服务 id → 现在的 id。老用户的 visibility.services 里存着旧 id，
#: 不映射的话过滤后一张卡都不剩（成员首页空掉）。
RENAMED_SERVICES = {"emby-music": "music"}


def default_visibility(role: str = "member") -> dict[str, Any]:
    """角色默认可见性。admin 用 None 表示「不过滤」。"""
    if role == "admin":
        return {"modules": list(DEFAULT_MODULES), "services": None, "ext": None}
    return {"modules": list(DEFAULT_MODULES), "services": list(MEMBER_DEFAULT_SERVICES), "ext": None}


def visibility_of(user: dict[str, Any]) -> dict[str, Any]:
    """取用户的可见性；没配过就返回角色默认。"""
    vis = user.get("visibility")
    role = user.get("role") or "member"
    if not isinstance(vis, dict):
        return default_visibility(role)
    base = default_visibility(role)
    services = vis.get("services") if isinstance(vis.get("services"), list) else base["services"]
    if isinstance(services, list):
        # 读取时把已改名的旧 id 映射到新 id（幂等，不落盘）：
        # `{"emby-music": "music"}`，去重且保持原顺序。
        mapped: list[str] = []
        for sid in services:
            new_sid = RENAMED_SERVICES.get(str(sid), str(sid))
            if new_sid not in mapped:
                mapped.append(new_sid)
        services = mapped
    out = {
        "modules": vis.get("modules") if isinstance(vis.get("modules"), list) else base["modules"],
        "services": services,
        "ext": vis.get("ext") if isinstance(vis.get("ext"), list) else base["ext"],
    }
    return out


def set_visibility(uid: str, vis: dict[str, Any]) -> dict[str, Any] | None:
    """写入某人的可见性。传 None 表示恢复角色默认。"""
    got = user_repo.set_visibility(uid, vis)
    return public_view(got) if got else None


def my_links_of(user: dict[str, Any]) -> list[dict[str, Any]]:
    """本人自建的外网链接（2026-11-05）。只存在自己名下，别人看不到。"""
    links = user.get("my_links")
    return links if isinstance(links, list) else []


def _save_user_links(uid: str, links: list[dict[str, Any]]) -> dict[str, Any] | None:
    got = user_repo.mutate_links(uid, lambda _current: links)
    return public_view(got) if got else None


def add_my_link(uid: str, name: str, url: str) -> dict[str, Any] | None:
    import uuid as _uuid

    link = {"id": "lnk_" + _uuid.uuid4().hex[:10], "name": name, "url": url}

    def _mutate(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [*links, link]

    got = user_repo.mutate_links(uid, _mutate)
    return public_view(got) if got else None


def update_my_link(uid: str, lid: str, name: str | None, url: str | None) -> dict[str, Any] | None:
    def _mutate(links: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        found = False
        for link in links:
            if link.get("id") == lid:
                if name is not None:
                    link["name"] = name
                if url is not None:
                    link["url"] = url
                found = True
        return links if found else None

    got = user_repo.mutate_links(uid, _mutate)
    return public_view(got) if got else None


def delete_my_link(uid: str, lid: str) -> dict[str, Any] | None:
    def _mutate(links: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
        keep = [link for link in links if link.get("id") != lid]
        return keep if len(keep) != len(links) else None

    got = user_repo.mutate_links(uid, _mutate)
    return public_view(got) if got else None


def set_modules(uid: str, modules: list[str]) -> dict[str, Any] | None:
    """用户自助改自己的模块开关（不动 services/ext）。"""

    def _mutate(vis: dict[str, Any] | None, role: str) -> dict[str, Any]:
        base = vis if isinstance(vis, dict) else default_visibility(role)
        base["modules"] = [m for m in modules if m in MODULES]
        return base

    got = user_repo.mutate_visibility(uid, _mutate)
    return public_view(got) if got else None


def _load() -> dict[str, Any]:
    """兼容旧调用：返回 `{"users": [...]}`；真实存储在 SQLite。"""
    return {"users": user_repo.list_users()}


def _save(data: dict[str, Any]) -> None:
    """兼容旧调用：整表同步到 SQLite（不再写 JSON 文件）。"""
    rows = data.get("users") if isinstance(data, dict) else None
    user_repo.sync_users(rows if isinstance(rows, list) else [])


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
        "vault": {svc: vault.has(uid, svc) for svc in vault.SERVICES},
        "created": user.get("created") or "",
        "visibility": visibility_of(user),
        "my_links": my_links_of(user),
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
    user, reason = user_repo.create_user(
        name=name,
        password_hash=hash_password(password),
        created=time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime()),
        requested_role=role,
    )
    if user is None:
        raise ValueError("这个名字已经有人用了" if reason == "duplicate" else "创建账号失败")
    return public_view(user)


def update_user(uid: str, password: str | None = None, bindings: dict | None = None) -> dict[str, Any] | None:
    if password is not None:
        if len(password) < 4:
            raise ValueError("密码至少 4 位")
        got = user_repo.set_password_hash(uid, hash_password(password))
        if got is None:
            return None
    cleaned: dict[str, str] | None = None
    if bindings is not None:
        if not isinstance(bindings, dict):
            raise ValueError("绑定必须是一张表")
        cleaned = {
            k: str(v).strip()
            for k, v in bindings.items()
            if k in ("emby", "abs") and str(v).strip()
        }
    if cleaned is not None:
        got = user_repo.set_bindings(uid, cleaned)
    else:
        got = user_repo.get(uid)
    return public_view(got) if got else None


def reset_password(uid: str, password: str) -> dict[str, Any] | None:
    """管理员重置成员密码（decisions/0032）。

    和自助改密码的区别：**这里会 +1 会话代数**，这个人所有设备上的旧会话
    立刻作废——重置密码本来就是「怀疑号被人用了」时的动作。
    """
    if len(password or "") < 8:
        raise ValueError("密码至少 8 位")
    got = user_repo.set_password_hash(uid, hash_password(password), bump_epoch=True)
    return public_view(got) if got else None


def delete_user(uid: str) -> bool:
    removed, reason = user_repo.delete_checked(uid)
    if reason == "last_admin":
        raise ValueError("不能删除最后一个管理员")
    return removed


# ── 会话（cookie） ─────────────────────────────────────────────────────

def _secret() -> bytes:
    """会话签名密钥：第一次生成，存 `.data/session.key`（0600，不进 git）。"""
    path = db.data_dir() / "session.key"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        except FileExistsError:
            # 另一个进程刚好先建好了：直接读它，不要 500。
            pass
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(secrets.token_hex(32))
                fh.flush()
                os.fsync(fh.fileno())
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    for _ in range(40):
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                return bytes.fromhex(raw)
        except (ValueError, OSError):
            pass
        time.sleep(0.005)
    # 文件存在但迟迟读不到内容：宁可报错，也不要每次生成不同的会话密钥。
    raise RuntimeError(f"会话密钥不可读：{path}")


def make_session(uid: str, epoch: int = 0) -> str:
    """`uid.到期秒.代数.hmac(...)`。签名对了、没到期、代数对得上才算数。

    `epoch` 是「密码代数」：管理员重置密码时 +1，旧会话立刻作废（decisions/0032）。
    老格式（三段、没有代数）按代数 0 认，升级当次不会把所有人踢下线。
    """
    exp = str(int(time.time()) + SESSION_TTL)
    body = f"{uid}.{exp}.{int(epoch)}"
    sig = hmac.new(_secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def read_session_full(value: str) -> tuple[str, int] | None:
    """验一块会话，返回 (uid, 代数)。签名不对 / 过期 / 格式坏 → None。"""
    parts = (value or "").split(".")
    if len(parts) == 3:
        uid, exp, sig = parts
        epoch = 0
        body = f"{uid}.{exp}"
    elif len(parts) == 4:
        uid, exp, epoch_s, sig = parts
        try:
            epoch = int(epoch_s)
        except ValueError:
            return None
        body = f"{uid}.{exp}.{epoch}"
    else:
        return None
    good = hmac.new(_secret(), body.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good):
        return None
    try:
        if float(exp) < time.time():
            return None
    except ValueError:
        return None
    return uid, epoch


def read_session(value: str) -> str | None:
    """只要 uid（不校验代数）。要判断会话是否仍然有效用 `session_ok`。"""
    got = read_session_full(value)
    return got[0] if got else None


def session_epoch(user: dict[str, Any] | None) -> int:
    return int((user or {}).get("session_epoch") or 0)


def session_ok(user: dict[str, Any] | None, value: str) -> bool:
    """会话签名有效、且代数与当前用户一致。密码重置后旧会话到这里就失效。"""
    got = read_session_full(value)
    if not got or not user:
        return False
    uid, epoch = got
    return uid == user.get("id") and epoch == session_epoch(user)


def session_uid(value: str) -> str:
    return (value or "").split(".")[0]


def parse_saved(value: str) -> list[str]:
    """解析「本设备登录过的人」cookie：只留签名有效、未过期的会话，同一人保留最新。"""
    seen: dict[str, str] = {}
    for part in (value or "").split(","):
        part = part.strip()
        if not part:
            continue
        uid = read_session(part)
        if uid:
            seen.pop(uid, None)
            seen[uid] = part
    return list(seen.values())


def from_request(cookies: dict[str, str]) -> dict[str, Any] | None:
    """从 cookie 里恢复当前用户。没有 / 坏了 / 被人删了 / 密码被重置过 → None。"""
    value = cookies.get(COOKIE_NAME, "")
    uid = read_session(value)
    if not uid:
        return None
    user = find_user_by_id(uid)
    if not user or not session_ok(user, value):
        return None
    return public_view(user)


def binding_of(user: dict[str, Any] | None) -> dict[str, str]:
    """这个人的应用账号绑定。空绑定返回空表 = 沿用管理员默认。"""
    if not user:
        return {}
    bindings = user.get("bindings") or {}
    return {k: v for k, v in bindings.items() if k in ("emby", "abs") and v}


def data_file() -> Path:
    """旧接口：现在返回状态库路径（账号不再写 JSON 文件）。"""
    return db.db_path()


# ── 个人令牌（decisions/0030）───────────────────────────────────────────
# 全家共用一个 MCP_TOKEN 的痛点：谁调的都记成「token」，也没法单独撤销。
# 每人可以在页面上给自己发一枚，用在手机快捷指令/脚本上；撤销只影响自己。

_TOKENS_FILE = None  # 兼容旧测试 monkeypatch；真实存储在 SQLite
TOKEN_PREFIX = "deck_"


def _load_tokens() -> dict[str, Any]:
    """兼容旧调用：personal 令牌按 digest 映射成旧形状。"""
    rows: dict[str, Any] = {}
    with db.read_conn() as con:
        for row in con.execute(
            "SELECT token_hash, user_id, label, created, last_used, kind FROM tokens"
        ):
            if row["kind"] != "personal":
                continue
            digest = str(row["token_hash"])
            rows[digest] = {
                "user": str(row["user_id"] or ""),
                "label": str(row["label"] or ""),
                "created": float(row["created"] or 0),
                "last_used": float(row["last_used"] or 0),
            }
    return {"tokens": rows}


def _save_tokens(data: dict[str, Any]) -> None:
    """兼容旧调用：把 personal 令牌整表同步到 SQLite。"""
    rows = data.get("tokens") if isinstance(data, dict) else None
    if not isinstance(rows, dict):
        return
    with db.write_tx() as con:
        con.execute("DELETE FROM tokens WHERE kind='personal'")
        for digest, row in rows.items():
            if not isinstance(row, dict):
                continue
            con.execute(
                "INSERT INTO tokens(token_id, token_hash, kind, user_id, label, created, last_used) "
                "VALUES(?,?,'personal',?,?,?,?)",
                (
                    str(digest),
                    str(digest),
                    str(row.get("user") or "") or None,
                    str(row.get("label") or ""),
                    float(row.get("created") or 0),
                    float(row.get("last_used") or 0),
                ),
            )


def _token_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def issue_token(uid: str, label: str = "") -> dict[str, Any]:
    """给某个成员发一枚个人令牌。明文只在这一次返回，存盘只有哈希。"""
    user = find_user_by_id(uid)
    if not user:
        raise ValueError("没有这个成员")
    raw = TOKEN_PREFIX + secrets.token_urlsafe(24)
    digest = _token_hash(raw)
    label_text = (label or "").strip()[:40]
    user_repo.insert_token(
        token_id=digest,
        token_hash=digest,
        kind="personal",
        user_id=uid,
        label=label_text,
        created=time.time(),
    )
    return {"token": raw, "id": digest[:12], "label": label_text}


def token_user(value: str) -> dict[str, Any] | None:
    """用个人令牌换回成员。不是 `deck_` 开头直接不认（那是 MCP_TOKEN 的地盘）。"""
    value = (value or "").strip()
    if not value.startswith(TOKEN_PREFIX):
        return None
    digest = _token_hash(value)
    row = user_repo.token_by_hash(digest)
    if row is None:
        return None
    user = find_user_by_id(str(row.get("user_id") or ""))
    if not user:
        return None
    # 最近使用时间：最多每分钟写一次库
    user_repo.touch_token(str(row["token_id"]), now=time.time())
    return user


def list_tokens(uid: str) -> list[dict[str, Any]]:
    return [
        {
            "id": str(row["token_id"])[:12],
            "label": str(row["label"] or ""),
            "created": float(row["created"] or 0),
            "last_used": float(row["last_used"] or 0),
        }
        for row in user_repo.list_tokens(uid)
    ]


def revoke_token(uid: str, token_id: str) -> bool:
    """撤销自己的某枚令牌。前缀匹配即可（页面只给前 12 位，别让人记全哈希）。"""
    return user_repo.revoke_token(uid, str(token_id))


def change_password(uid: str, old: str, new: str) -> None:
    """自助改密码：必须旧密码正确，新密码至少 8 位。"""
    user = find_user_by_id(uid)
    if not user:
        raise ValueError("没有这个成员")
    expected = str(user.get("password_hash") or "")
    if not verify_password(old or "", expected):
        raise ValueError("旧密码不对")
    if len(new or "") < 8:
        raise ValueError("新密码至少 8 位")
    if not user_repo.change_password_checked(uid, expected, hash_password(new)):
        raise ValueError("密码已被其他人修改，请重新登录后再试")
