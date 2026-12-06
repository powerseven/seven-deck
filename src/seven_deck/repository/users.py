"""repository 层：账号、绑定、令牌（decisions/0084）。"""

from __future__ import annotations

import json
import secrets
import time
from typing import Any

from .. import db


def _decode_user(row: Any) -> dict[str, Any]:
    extra: dict[str, Any] = {}
    try:
        raw = json.loads(row["extra_json"] or "{}")
        if isinstance(raw, dict):
            extra = raw
    except (json.JSONDecodeError, TypeError):
        extra = {}
    user: dict[str, Any] = dict(extra)
    user.update(
        {
            "id": str(row["id"]),
            "name": str(row["name"]),
            "role": str(row["role"]),
            "password_hash": str(row["password_hash"]),
            "session_epoch": int(row["session_epoch"] or 0),
            "created": str(row["created"] or ""),
        }
    )
    try:
        vis = json.loads(row["visibility_json"]) if row["visibility_json"] else None
    except (json.JSONDecodeError, TypeError):
        vis = None
    if isinstance(vis, dict):
        user["visibility"] = vis
    try:
        links = json.loads(row["my_links_json"] or "[]")
    except (json.JSONDecodeError, TypeError):
        links = []
    user["my_links"] = links if isinstance(links, list) else []
    user["bindings"] = bindings_of(str(row["id"]))
    return user


def _decode_binding(row: Any) -> dict[str, Any]:
    return {
        "remote_id": str(row["remote_id"] or ""),
        "username": str(row["username"] or ""),
        "secret_enc": str(row["secret_enc"] or ""),
        "token_user_id": str(row["token_user_id"] or ""),
        "server_id": str(row["server_id"] or ""),
        "updated": str(row["updated"] or ""),
        "verify_state": str(row["verify_state"] or ""),
        "last_verified_at": str(row["last_verified_at"] or ""),
        "last_used_at": str(row["last_used_at"] or ""),
        "source": str(row["source"] or "legacy"),
    }


def list_users() -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute("SELECT * FROM users ORDER BY created, id").fetchall()
        return [_decode_user(r) for r in rows]


def count_users() -> int:
    with db.read_conn() as con:
        return int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def get(uid: str) -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        return _decode_user(row) if row else None


def find_by_name(name: str) -> dict[str, Any] | None:
    name = (name or "").strip()
    if not name:
        return None
    with db.read_conn() as con:
        row = con.execute(
            "SELECT * FROM users WHERE name = ? COLLATE NOCASE", (name,)
        ).fetchone()
        return _decode_user(row) if row else None


def public_all() -> list[dict[str, Any]]:
    """一次取全部用户 + 全部绑定，避免 public_view 逐人 N+1。"""
    with db.read_conn() as con:
        rows = con.execute("SELECT * FROM users ORDER BY created, id").fetchall()
        binds = _all_bindings(con)
    out = []
    for row in rows:
        user = _decode_user(row)
        user["bindings"] = binds.get(str(row["id"]), {})
        out.append(user)
    return out


def _all_bindings(con: Any) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for row in con.execute("SELECT user_id, service, remote_id FROM bindings"):
        remote = str(row["remote_id"] or "")
        if remote:
            out.setdefault(str(row["user_id"]), {})[str(row["service"])] = remote
    return out


def bindings_of(uid: str) -> dict[str, str]:
    with db.read_conn() as con:
        out: dict[str, str] = {}
        for row in con.execute(
            "SELECT service, remote_id FROM bindings WHERE user_id=?", (uid,)
        ):
            remote = str(row["remote_id"] or "")
            if remote:
                out[str(row["service"])] = remote
        return out


def insert_user(
    *, name: str, role: str, password_hash: str, created: str, visibility: dict | None = None
) -> dict[str, Any]:
    """事务内插入；返回完整用户。调用方负责唯一性/角色规则。"""
    uid = "u_" + secrets.token_hex(6)
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO users(id, name, role, password_hash, session_epoch, created, "
            "visibility_json, my_links_json, extra_json) VALUES(?,?,?,?,?,?,?,?,?)",
            (
                uid,
                name,
                role,
                password_hash,
                0,
                created,
                json.dumps(visibility, ensure_ascii=False) if visibility else None,
                "[]",
                "{}",
            ),
        )
    got = get(uid)
    assert got is not None
    return got


def _replace_bindings(con: Any, uid: str, bindings: dict[str, str]) -> None:
    """事务内替换某人的 emby/abs 绑定（旧管理员下拉用）。

    2026-12 起**不再因为清空下拉就删掉带凭据的行**：那会把 vault 里的应用
    密码一起清掉（账号中心的映射也被误删）。只有「没有用户名、没有密文、
    没有 token、remote 也为空」的空行才删除；有凭据的行只更新 remote_id。
    """
    wanted = {
        svc: str(remote).strip()
        for svc, remote in bindings.items()
        if svc in ("emby", "abs") and str(remote).strip()
    }
    existing = {
        str(row["service"]): row
        for row in con.execute(
            "SELECT service, username, secret_enc, token_user_id FROM bindings "
            "WHERE user_id=? AND service IN ('emby','abs')",
            (uid,),
        )
    }
    for svc in set(existing) - set(wanted):
        row = existing[svc]
        has_cred = bool(row["username"] or row["secret_enc"] or row["token_user_id"])
        if has_cred:
            # 旧下拉清空 id：凭据仍在，但读进度身份没了。必须标成需修复，
            # 不能留着 `verify_state=ok` 让页面显示「已绑定」（评审 P3-1）。
            con.execute(
                "UPDATE bindings SET remote_id='', verify_state='mismatch' "
                "WHERE user_id=? AND service=?",
                (uid, svc),
            )
        else:
            con.execute("DELETE FROM bindings WHERE user_id=? AND service=?", (uid, svc))
    verified_at = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
    for svc, remote in wanted.items():
        # 管理员显式写回映射就是把冲突修好了：清掉 mismatch，并记一次
        # 验证时间，避免「修复成功但页面仍显示需重绑」（评审 P3-3）。
        con.execute(
            "INSERT INTO bindings(user_id, service, remote_id, verify_state, last_verified_at) "
            "VALUES(?,?,?,'',?) "
            "ON CONFLICT(user_id, service) DO UPDATE SET "
            "remote_id=excluded.remote_id, verify_state='', "
            "last_verified_at=excluded.last_verified_at",
            (uid, svc, remote, verified_at),
        )


def update(
    uid: str,
    *,
    password_hash: str | None = None,
    session_epoch: int | None = None,
    role: str | None = None,
    visibility: dict | None | object = ...,
    my_links: list | None = None,
    bindings: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    with db.write_tx() as con:
        row = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if row is None:
            return None
        sets: list[str] = []
        args: list[Any] = []
        if password_hash is not None:
            sets.append("password_hash=?")
            args.append(password_hash)
        if session_epoch is not None:
            sets.append("session_epoch=?")
            args.append(int(session_epoch))
        if role is not None:
            sets.append("role=?")
            args.append(role)
        if visibility is not ...:
            sets.append("visibility_json=?")
            args.append(
                json.dumps(visibility, ensure_ascii=False) if isinstance(visibility, dict) else None
            )
        if my_links is not None:
            sets.append("my_links_json=?")
            args.append(json.dumps(my_links, ensure_ascii=False))
        if sets:
            args.append(uid)
            con.execute(f"UPDATE users SET {', '.join(sets)} WHERE id=?", args)
        if bindings is not None:
            _replace_bindings(con, uid, bindings)
    return get(uid)


def set_visibility(uid: str, visibility: dict[str, Any] | None) -> dict[str, Any] | None:
    """单字段原子写；None 表示恢复角色默认（写 NULL）。"""
    with db.write_tx() as con:
        if con.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone() is None:
            return None
        con.execute(
            "UPDATE users SET visibility_json=? WHERE id=?",
            (
                json.dumps(visibility, ensure_ascii=False)
                if isinstance(visibility, dict)
                else None,
                uid,
            ),
        )
    return get(uid)


def mutate_visibility(uid: str, mutate: Any) -> dict[str, Any] | None:
    """在 `BEGIN IMMEDIATE` 内读当前 visibility → 交给 mutate → 写回。"""
    with db.write_tx() as con:
        row = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if row is None:
            return None
        try:
            current = json.loads(row["visibility_json"]) if row["visibility_json"] else None
        except (json.JSONDecodeError, TypeError):
            current = None
        value = mutate(current if isinstance(current, dict) else None, str(row["role"] or "member"))
        con.execute(
            "UPDATE users SET visibility_json=? WHERE id=?",
            (
                json.dumps(value, ensure_ascii=False) if isinstance(value, dict) else None,
                uid,
            ),
        )
    return get(uid)


def mutate_links(uid: str, mutate: Any) -> dict[str, Any] | None:
    """在事务内读写 my_links，避免整表快照覆盖别人的更新。"""
    with db.write_tx() as con:
        row = con.execute("SELECT my_links_json FROM users WHERE id=?", (uid,)).fetchone()
        if row is None:
            return None
        try:
            links = json.loads(row["my_links_json"] or "[]")
        except (json.JSONDecodeError, TypeError):
            links = []
        if not isinstance(links, list):
            links = []
        result = mutate(links)
        if result is None:
            return None
        con.execute(
            "UPDATE users SET my_links_json=? WHERE id=?",
            (json.dumps(result, ensure_ascii=False), uid),
        )
    return get(uid)


def set_bindings(uid: str, bindings: dict[str, str]) -> dict[str, Any] | None:
    with db.write_tx() as con:
        if con.execute("SELECT 1 FROM users WHERE id=?", (uid,)).fetchone() is None:
            return None
        _replace_bindings(con, uid, bindings)
    return get(uid)


def set_role(uid: str, role: str) -> tuple[dict[str, Any] | None, str]:
    """事务内改角色；最后一个管理员不能降级（check-then-act 竞态修复）。"""
    if role not in ("admin", "member"):
        return None, "bad_role"
    with db.write_tx() as con:
        row = con.execute("SELECT role FROM users WHERE id=?", (uid,)).fetchone()
        if row is None:
            return None, "not_found"
        if role != "admin" and str(row["role"]) == "admin":
            admins = int(
                con.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]
            )
            if admins <= 1:
                return None, "last_admin"
        con.execute("UPDATE users SET role=? WHERE id=?", (role, uid))
    return get(uid), ""


def set_password_hash(
    uid: str, password_hash: str, *, bump_epoch: bool = False
) -> dict[str, Any] | None:
    with db.write_tx() as con:
        row = con.execute("SELECT session_epoch FROM users WHERE id=?", (uid,)).fetchone()
        if row is None:
            return None
        if bump_epoch:
            con.execute(
                "UPDATE users SET password_hash=?, session_epoch=? WHERE id=?",
                (password_hash, int(row["session_epoch"] or 0) + 1, uid),
            )
        else:
            con.execute(
                "UPDATE users SET password_hash=? WHERE id=?", (password_hash, uid)
            )
    return get(uid)


def change_password_checked(
    uid: str, expected_hash: str, new_hash: str
) -> bool:
    """只有当前哈希仍等于校验过的值时才能改，防止并发覆盖别人的改密。"""
    with db.write_tx() as con:
        cur = con.execute(
            "UPDATE users SET password_hash=? WHERE id=? AND password_hash=?",
            (new_hash, uid, expected_hash),
        )
        return cur.rowcount > 0


def delete_checked(uid: str) -> tuple[bool, str]:
    """事务内删除；最后一个管理员不能删。"""
    with db.write_tx() as con:
        row = con.execute("SELECT role FROM users WHERE id=?", (uid,)).fetchone()
        if row is None:
            return False, "not_found"
        if str(row["role"]) == "admin":
            admins = int(
                con.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]
            )
            total = int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            # 只剩一个 admin 时禁止删；但空库里删掉唯一账号（total=1）要允许，
            # 这样「删光后重新建第一个管理员」的旧行为不变。
            if admins <= 1 and total > 1:
                return False, "last_admin"
        con.execute("DELETE FROM users WHERE id=?", (uid,))
        return True, ""


def delete(uid: str) -> bool:
    with db.write_tx() as con:
        cur = con.execute("DELETE FROM users WHERE id=?", (uid,))
        return cur.rowcount > 0


def admin_count(con: Any | None = None) -> int:
    if con is not None:
        return int(con.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0])
    with db.read_conn() as c:
        return int(c.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0])


# ── 凭据（原 vault.json） ───────────────────────────────────────────────

def credentials_of(uid: str) -> dict[str, dict[str, Any]]:
    with db.read_conn() as con:
        return {
            str(r["service"]): _decode_binding(r)
            for r in con.execute("SELECT * FROM bindings WHERE user_id=?", (uid,))
        }


def credential(uid: str, svc: str) -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute(
            "SELECT * FROM bindings WHERE user_id=? AND service=?", (uid, svc)
        ).fetchone()
        return _decode_binding(row) if row else None


def all_credentials() -> dict[str, dict[str, dict[str, Any]]]:
    out: dict[str, dict[str, dict[str, Any]]] = {}
    with db.read_conn() as con:
        for row in con.execute("SELECT * FROM bindings"):
            uid = str(row["user_id"])
            svc = str(row["service"])
            if not (row["secret_enc"] or row["username"] or row["token_user_id"]):
                continue
            out.setdefault(uid, {})[svc] = _decode_binding(row)
    return out


def set_credential(
    uid: str,
    svc: str,
    *,
    username: str,
    secret_enc: str,
    token_user_id: str = "",
    server_id: str = "",
    updated: str = "",
    source: str = "self",
    verify_state: str = "",
    last_verified_at: str = "",
) -> None:
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO bindings(user_id, service, remote_id, username, secret_enc, "
            "token_user_id, server_id, updated, source, verify_state, last_verified_at) "
            "VALUES(?,?,'',?,?,?,?,?,?,?,?) "
            "ON CONFLICT(user_id, service) DO UPDATE SET "
            "username=excluded.username, secret_enc=excluded.secret_enc, "
            "token_user_id=excluded.token_user_id, server_id=excluded.server_id, "
            "updated=excluded.updated, source=excluded.source, "
            "verify_state=excluded.verify_state, "
            "last_verified_at=excluded.last_verified_at",
            (
                uid, svc, username, secret_enc, token_user_id, server_id, updated,
                source, verify_state, last_verified_at,
            ),
        )


def set_binding_identity(uid: str, svc: str, remote_id: str) -> bool:
    """把读进度用的 remote_id 写成与换票身份一致的值（decisions/0088）。"""
    with db.write_tx() as con:
        cur = con.execute(
            "UPDATE bindings SET remote_id=? WHERE user_id=? AND service=?",
            (str(remote_id or ""), uid, svc),
        )
        return cur.rowcount > 0


def set_binding_verification(
    uid: str,
    svc: str,
    *,
    state: str = "",
    verified_at: str = "",
) -> bool:
    """写验证状态；`state` 为空表示只更新时间（调用方决定）。"""
    with db.write_tx() as con:
        cur = con.execute(
            "UPDATE bindings SET verify_state=?, last_verified_at=? "
            "WHERE user_id=? AND service=?",
            (str(state or ""), str(verified_at or ""), uid, svc),
        )
        return cur.rowcount > 0


def touch_binding_used(uid: str, svc: str, *, used_at: str = "") -> bool:
    """记录「真正把会话交给应用」的时间（/deck-go 验票成功之后）。"""
    with db.write_tx() as con:
        cur = con.execute(
            "UPDATE bindings SET last_used_at=? WHERE user_id=? AND service=?",
            (str(used_at or ""), uid, svc),
        )
        return cur.rowcount > 0


def count_shared_identity(svc: str, identity: str) -> int:
    """有多少个 deck 成员指向同一个上游身份（decisions/0088 的 shared 标记）。

    identity 为空一律 0：空值不能互相匹配，否则所有未绑定行都会被算成共享。
    """
    identity = (identity or "").strip()
    if not identity:
        return 0
    with db.read_conn() as con:
        row = con.execute(
            "SELECT COUNT(DISTINCT user_id) FROM bindings WHERE service=? AND ("
            "remote_id=? OR token_user_id=? OR username=?)",
            (svc, identity, identity, identity),
        ).fetchone()
        return int(row[0] or 0)


def update_credential_token(
    uid: str,
    svc: str,
    *,
    secret_enc: str,
    token_user_id: str,
    server_id: str,
    updated: str,
    expected_secret_enc: str | None = None,
) -> bool:
    """条件更新 token；传入 `expected_secret_enc` 时做乐观并发（评审 P2-3）。

    并发刷新时后写者若基于旧密文计算，`WHERE secret_enc=?` 会失败而不是
    用旧密文覆盖新密文；调用方重新读取后再试。
    """
    with db.write_tx() as con:
        sql = (
            "UPDATE bindings SET secret_enc=?, token_user_id=?, server_id=?, updated=? "
            "WHERE user_id=? AND service=? AND secret_enc <> ''"
        )
        params: list[Any] = [secret_enc, token_user_id, server_id, updated, uid, svc]
        if expected_secret_enc is not None:
            sql += " AND secret_enc=?"
            params.append(expected_secret_enc)
        cur = con.execute(sql, tuple(params))
        return cur.rowcount > 0


def clear_credential(uid: str, svc: str) -> bool:
    with db.write_tx() as con:
        row = con.execute(
            "SELECT 1 FROM bindings WHERE user_id=? AND service=?", (uid, svc)
        ).fetchone()
        if row is None:
            return False
        # 解绑必须同时清掉读进度用的 `remote_id`：凭据没了却留着旧上游身份，
        # `/api/music`、`/api/now` 仍会按旧账号取数，而账号中心显示未绑定
        # （评审 P1-2）。清空后下面的 DELETE 会把整行移除。
        con.execute(
            "UPDATE bindings SET remote_id='', username='', secret_enc='', "
            "token_user_id='', server_id='', updated='', verify_state='', "
            "last_verified_at='', last_used_at='', source='' "
            "WHERE user_id=? AND service=?",
            (uid, svc),
        )
        con.execute(
            "DELETE FROM bindings WHERE user_id=? AND service=? AND remote_id='' "
            "AND username='' AND secret_enc=''",
            (uid, svc),
        )
        return True


def find_user_by_service_username(svc: str, username: str) -> str | None:
    want = (username or "").strip().lower()
    if not want:
        return None
    with db.read_conn() as con:
        row = con.execute(
            "SELECT user_id FROM bindings WHERE service=? AND lower(username)=? LIMIT 1",
            (svc, want),
        ).fetchone()
        return str(row["user_id"]) if row else None


# ── 令牌（原 tokens.json / publish_tokens.json）────────────────────────

def insert_token(
    *, token_id: str, token_hash: str, kind: str, user_id: str | None, label: str,
    created: float, last_used: float = 0.0,
) -> None:
    with db.write_tx() as con:
        con.execute(
            "INSERT INTO tokens(token_id, token_hash, kind, user_id, label, created, last_used) "
            "VALUES(?,?,?,?,?,?,?)",
            (token_id, token_hash, kind, user_id, label, created, last_used),
        )


def token_by_hash(token_hash: str, kind: str = "personal") -> dict[str, Any] | None:
    with db.read_conn() as con:
        row = con.execute(
            "SELECT * FROM tokens WHERE token_hash=? AND kind=?", (token_hash, kind)
        ).fetchone()
        return dict(row) if row else None


def list_tokens(
    user_id: str, kind: str = "personal"
) -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT * FROM tokens WHERE user_id=? AND kind=? ORDER BY created DESC",
            (user_id, kind),
        ).fetchall()
        return [dict(r) for r in rows]


def touch_token(token_id: str, *, now: float, min_gap: float = 60.0) -> bool:
    with db.write_tx() as con:
        cur = con.execute(
            "UPDATE tokens SET last_used=? WHERE token_id=? AND last_used < ?",
            (now, token_id, now - min_gap),
        )
        return cur.rowcount > 0


def revoke_token(user_id: str, token_id_prefix: str) -> bool:
    with db.write_tx() as con:
        rows = con.execute(
            "SELECT token_id FROM tokens WHERE user_id=? AND kind='personal' "
            "AND token_id LIKE ?",
            (user_id, token_id_prefix + "%"),
        ).fetchall()
        for row in rows:
            con.execute("DELETE FROM tokens WHERE token_id=?", (str(row["token_id"]),))
        return bool(rows)


def delete_token(token_id: str, kind: str = "publish") -> bool:
    with db.write_tx() as con:
        return con.execute(
            "DELETE FROM tokens WHERE token_id=? AND kind=?", (token_id, kind)
        ).rowcount > 0


def publish_tokens() -> list[dict[str, Any]]:
    with db.read_conn() as con:
        rows = con.execute(
            "SELECT * FROM tokens WHERE kind='publish' ORDER BY created DESC"
        ).fetchall()
        return [dict(r) for r in rows]


def verify_publish_token(token_hash: str, *, now: float) -> bool:
    with db.write_tx() as con:
        row = con.execute(
            "SELECT token_id FROM tokens WHERE kind='publish' AND token_hash=?",
            (token_hash,),
        ).fetchone()
        if row is None:
            return False
        con.execute("UPDATE tokens SET last_used=? WHERE token_id=?", (now, row["token_id"]))
        return True


def all_users_raw() -> list[dict[str, Any]]:
    return list_users()


def create_user(
    *, name: str, password_hash: str, created: str, requested_role: str
) -> tuple[dict[str, Any] | None, str]:
    """原子地创建账号：唯一性 + 首个账号强制管理员都在同一事务里判。"""
    with db.write_tx() as con:
        if con.execute(
            "SELECT 1 FROM users WHERE name = ? COLLATE NOCASE", (name,)
        ).fetchone():
            return None, "duplicate"
        total = int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        role = "admin" if total == 0 else (
            requested_role if requested_role in ("admin", "member") else "member"
        )
        uid = "u_" + secrets.token_hex(6)
        con.execute(
            "INSERT INTO users(id, name, role, password_hash, session_epoch, created, "
            "visibility_json, my_links_json, extra_json) VALUES(?,?,?,?,0,?,NULL,'[]','{}')",
            (uid, name, role, password_hash, created),
        )
    return get(uid), ""


def sync_users(rows: list[dict[str, Any]]) -> None:
    """兼容旧 `_save({"users": [...]})`，但**不再删除快照外的用户**。

    生产写路径已改为按用户/按字段的原子函数（`set_role`/`set_password_hash`/
    `set_visibility`/`set_bindings`/...）。这里只为旧调用保留 upsert 语义；
    删用户必须走 `delete_checked`，避免旧快照把并发新建的账号连级联数据一起删掉。
    """
    with db.write_tx() as con:
        for user in rows:
            uid = str(user.get("id") or "")
            if not uid:
                continue
            vis = user.get("visibility")
            links = user.get("my_links") if isinstance(user.get("my_links"), list) else []
            con.execute(
                "INSERT INTO users(id, name, role, password_hash, session_epoch, created, "
                "visibility_json, my_links_json, extra_json) VALUES(?,?,?,?,?,?,?,?,'{}') "
                "ON CONFLICT(id) DO UPDATE SET name=excluded.name, role=excluded.role, "
                "password_hash=excluded.password_hash, session_epoch=excluded.session_epoch, "
                "created=excluded.created, visibility_json=excluded.visibility_json, "
                "my_links_json=excluded.my_links_json",
                (
                    uid,
                    str(user.get("name") or ""),
                    "admin" if user.get("role") == "admin" else "member",
                    str(user.get("password_hash") or ""),
                    int(user.get("session_epoch") or 0),
                    str(user.get("created") or ""),
                    json.dumps(vis, ensure_ascii=False) if isinstance(vis, dict) else None,
                    json.dumps(links, ensure_ascii=False),
                ),
            )
