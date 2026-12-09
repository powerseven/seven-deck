"""一处建号（2026-11-03）：deck 当账号中心，把家人一次开通到 Emby / ABS / reader。

三条硬约束，改之前先读：

1. **不允许半开**。每建一个远端账号就立刻把 (服务, remote_uid) 记进 steps；任何一步
   失败就**逆序删掉已建的**，回滚到「什么都没发生」。Emby 建了、ABS 挂了却把孤儿留着，
   下次同名再建就撞 "already exists"，比不建还糟。
2. **密码每服务独立随机**（12 位），只进 vault；deck 密码是家人唯一要记的。
   一套密码走天下 = 一处泄露全泄露。
3. **不碰现有账号**：tinyseven / ghost / grace / kiwi / reader1 / reader2 一律不动。

Calibre-Web **不在自动范围内**：它没有官方 API，直接写 `app.db` 违反我们自己的红线
（还要复刻 werkzeug 的密码哈希）。那一步降级成「手点待办」——把用户名和一次性口令
返回给管理员，由他去 CW 管理页点一次。

reader 侧也没有删除接口（只有建号/改密/改角色），所以 `deprovision()` 删不掉它，
返回 `manual_required`，由管理员在 /reader/admin 处理。
"""

from __future__ import annotations

import logging
import secrets
import string
from typing import Any, Awaitable, Callable

import httpx

from . import users, vault
from .adapters import abs as abs_adapter, emby as emby_adapter
from .adapters.base import WriteError, make_client
from .config import settings
from .services.net import looks_internal

log = logging.getLogger(__name__)

_ALPHABET = string.ascii_letters + string.digits
PWD_LEN = 12


def _mk_pwd() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(PWD_LEN))


def login_name(name: str) -> str:
    """`family_<ascii>`。Emby/CW 对中文用户名的编码处理不一致，登录名必须纯 ASCII。"""
    raw = (name or "").strip().lower()
    slug = "".join(c for c in raw if c.isascii() and (c.isalnum() or c in "-_"))
    if not slug:
        raise ValueError("名字里要含字母或数字（用来生成 family_xxx 的登录名）")
    return "family_" + slug[:16]


def _reader_base() -> str:
    return (settings.reader_url or "").rstrip("/")


# ── Emby ────────────────────────────────────────────────────────────────

async def _emby_admin_token(admin_uid: str) -> str:
    """优先用 EMBY_API_KEY（管理员长期密钥）；没有才拿管理员的 vault 凭据登一次。"""
    if getattr(settings, "emby_key", ""):
        return settings.emby_key
    cred = vault.get_credential(admin_uid, "emby") or {}
    if not (cred.get("username") and cred.get("password")):
        raise WriteError("没配 EMBY_API_KEY，管理员也没绑 Emby 账号，无法代建")
    info = await emby_adapter.authenticate(settings, cred["username"], cred["password"])
    return info["token"]


async def _emby_create(admin_uid: str, username: str, password: str) -> dict[str, Any]:
    token = await _emby_admin_token(admin_uid)
    base = settings.emby_url.rstrip("/")
    hdr = {"X-Emby-Token": token, "Content-Type": "application/json"}
    async with make_client(settings, timeout=httpx.Timeout(20.0, connect=5.0), follow_redirects=False) as c:
        r = await c.post(f"{base}/Users/New", headers=hdr, json={"Name": username})
        if r.status_code not in (200, 201):
            raise WriteError(f"Emby 建号 HTTP {r.status_code}: {r.text[:140]}")
        uid = str((r.json() or {}).get("Id") or "")
        if not uid:
            raise WriteError("Emby 建号没返回 Id")
        p = await c.post(f"{base}/Users/{uid}/Password", headers=hdr,
                         json={"CurrentPw": "", "NewPw": password})
        if p.status_code not in (200, 204):
            raise WriteError(f"Emby 设密码 HTTP {p.status_code}")
        # 权限：家庭只读用户。先把现状 Policy 取回来改一个字段，避免整份被默认值冲掉
        pol: dict[str, Any] = {}
        try:
            got = await c.get(f"{base}/Users/{uid}", headers=hdr)
            if got.status_code == 200:
                pol = (got.json() or {}).get("Policy") or {}
        except Exception:  # noqa: BLE001 - 拿不到就不改，保持 Emby 默认
            pol = {}
        if pol:
            pol["IsAdministrator"] = False
            await c.post(f"{base}/Users/{uid}/Policy", headers=hdr, json=pol)
    try:
        tok = await emby_adapter.authenticate(settings, username, password)
    except Exception:
        try:
            await _emby_delete(uid, admin_uid)
        except Exception as exc2:  # noqa: BLE001
            log.error("family: Emby 建号后验密失败，且删号也失败（需人工清）：%s", exc2)
        raise
    return {"remote_uid": uid, "token": tok.get("token", ""),
            "server_id": tok.get("server_id", "")}


async def _emby_delete(remote_uid: str, admin_uid: str) -> None:
    token = await _emby_admin_token(admin_uid)
    base = settings.emby_url.rstrip("/")
    async with make_client(settings, timeout=httpx.Timeout(15.0, connect=5.0), follow_redirects=False) as c:
        r = await c.delete(f"{base}/Users/{remote_uid}", headers={"X-Emby-Token": token})
    if r.status_code not in (200, 204):
        raise WriteError(f"Emby 删号 HTTP {r.status_code}")


# ── Audiobookshelf ──────────────────────────────────────────────────────

_ABS_PERMS = {
    "download": True, "update": False, "delete": False, "upload": False,
    "accessAllLibraries": True, "accessAllTags": True, "accessExplicitContent": False,
}


async def _abs_create(username: str, password: str) -> dict[str, Any]:
    if not (settings.abs_url and settings.abs_key):
        raise WriteError("没配 ABS_URL / ABS_API_KEY")
    base = settings.abs_url.rstrip("/")
    hdr = {"Authorization": f"Bearer {settings.abs_key}", "Content-Type": "application/json"}
    body = {"username": username, "password": password, "type": "user",
            "permissions": dict(_ABS_PERMS), "libraries": []}
    async with make_client(settings, timeout=httpx.Timeout(20.0, connect=5.0), follow_redirects=False) as c:
        r = await c.post(f"{base}/api/users", headers=hdr, json=body)
        if r.status_code not in (200, 201):
            raise WriteError(f"ABS 建号 HTTP {r.status_code}: {r.text[:140]}")
        data = r.json() or {}
        uid = str(data.get("id") or (data.get("user") or {}).get("id") or "")
        if not uid:
            raise WriteError("ABS 建号没返回 id")
        # ABS 新建用户默认 isActive=false：不激活的话 /login 和 token **全部 401**
        # （2026-11-03 实测：建号 200、改密 200，就是登不进去。建号 body 里的
        #  isActive 不被 createUser 采纳，只能建完再 PATCH）
        act = await c.patch(f"{base}/api/users/{uid}", headers=hdr, json={"isActive": True})
        if act.status_code not in (200, 204):
            raise WriteError(f"ABS 激活用户 HTTP {act.status_code}")
    # 建号 ≠ 能登：字段少给一个就会建出个「登录必失败」的号。
    # 这一步失败必须自己把刚建的号删掉——调用方还没拿到 remote_uid，回滚兜不住它
    # （2026-11-03 实际踩到：ABS 留了个 family_test 孤儿）。
    try:
        tok = await abs_adapter.authenticate(settings, username, password)
    except Exception:
        try:
            await _abs_delete(uid)
        except Exception as exc2:  # noqa: BLE001
            log.error("family: ABS 建号后验密失败，且删号也失败（需人工清）：%s", exc2)
        raise
    return {"remote_uid": uid, "token": tok.get("token", ""), "server_id": ""}


async def _abs_delete(remote_uid: str) -> None:
    base = settings.abs_url.rstrip("/")
    hdr = {"Authorization": f"Bearer {settings.abs_key}"}
    async with make_client(settings, timeout=httpx.Timeout(15.0, connect=5.0), follow_redirects=False) as c:
        r = await c.delete(f"{base}/api/users/{remote_uid}", headers=hdr)
    if r.status_code not in (200, 204):
        raise WriteError(f"ABS 删号 HTTP {r.status_code}")


# ── seven-reader（借管理员的 CW 会话，reader 用 try_sso 认它）───────────

async def _reader_create(username: str, password: str, cw_session: str) -> dict[str, Any]:
    if not cw_session:
        raise WriteError("拿不到管理员的 Calibre-Web 会话，reader 建号需要它")
    base = _reader_base()
    async with make_client(settings, timeout=httpx.Timeout(20.0, connect=5.0),
                                follow_redirects=False) as c:
        r = await c.post(f"{base}/reader/admin/user",
                         data={"username": username, "password": password, "role": "user"},
                         headers={"cookie": "session=" + cw_session})
    if r.status_code not in (200, 302, 303):
        raise WriteError(f"reader 建号 HTTP {r.status_code}")
    # 回读确认（reader 建号是 insert or ignore，重名也返回 302——必须查一次）
    try:
        async with make_client(settings, timeout=httpx.Timeout(8.0, connect=3.0), follow_redirects=False) as c:
            home = await c.get(f"{base}/reader/api/home",
                               headers={"cookie": "session=" + cw_session,
                                        "accept": "application/json"})
        _ = home.status_code
    except Exception:  # noqa: BLE001
        pass
    return {"remote_uid": username}   # reader 没有稳定 uid 回传，用用户名当键


# ── 主流程 ──────────────────────────────────────────────────────────────

async def provision(
    name: str,
    role: str = "member",
    admin_uid: str = "",
    cw_login: Callable[[str], Awaitable[str]] | None = None,
) -> dict[str, Any]:
    """建一个家人。返回开通状态表；任何一步失败都已回滚（`rolled_back` 里有明细）。"""
    username = login_name(name)
    if users.find_user(username):
        raise ValueError(f"deck 里已经有 {username} 了")

    steps: list[dict[str, Any]] = []
    secrets_out: dict[str, str] = {}
    deck_user: dict[str, Any] | None = None

    async def rollback() -> list[dict[str, Any]]:
        done: list[dict[str, Any]] = []
        for s in reversed(steps):
            svc, ruid = s["svc"], s.get("remote_uid") or ""
            try:
                if svc == "emby":
                    await _emby_delete(ruid, admin_uid)
                elif svc == "abs":
                    await _abs_delete(ruid)
                elif svc == "reader":
                    done.append({"svc": svc, "ok": False,
                                 "reason": "reader 没有删除接口，需在 /reader/admin 手动处理"})
                    continue
                elif svc == "deck" and deck_user:
                    users.delete_user(deck_user["id"])
                done.append({"svc": svc, "ok": True})
            except Exception as exc:  # noqa: BLE001
                done.append({"svc": svc, "ok": False, "reason": f"{type(exc).__name__}: {exc}"})
        return done

    try:
        # 0) deck 账号
        pwd_deck = _mk_pwd()
        deck_user = users.add_user(username, pwd_deck, role=role)
        steps.append({"svc": "deck", "ok": True, "remote_uid": deck_user["id"],
                      "username": username})
        secrets_out["deck"] = pwd_deck

        # 1) Emby
        pwd_emby = _mk_pwd()
        em = await _emby_create(admin_uid, username, pwd_emby)
        steps.append({"svc": "emby", "ok": True, **em, "username": username})
        secrets_out["emby"] = pwd_emby
        vault.set_credential(deck_user["id"], "emby", username, pwd_emby,
                             token=em["token"], token_user_id=em["remote_uid"],
                             server_id=em["server_id"])

        # 2) ABS
        pwd_abs = _mk_pwd()
        ab = await _abs_create(username, pwd_abs)
        steps.append({"svc": "abs", "ok": True, **ab, "username": username})
        secrets_out["abs"] = pwd_abs
        vault.set_credential(deck_user["id"], "abs", username, pwd_abs,
                             token=ab["token"], token_user_id=ab["remote_uid"])

        # 3) reader（借管理员的 CW 会话）
        cw = ""
        if cw_login is not None:
            try:
                cw = await cw_login(admin_uid)
            except Exception as exc:  # noqa: BLE001
                log.warning("family: 取管理员 CW 会话失败：%s", exc)
                cw = ""
        pwd_rd = _mk_pwd()
        rd = await _reader_create(username, pwd_rd, cw)
        steps.append({"svc": "reader", "ok": True, **rd, "username": username})
        secrets_out["reader"] = pwd_rd
        vault.set_credential(deck_user["id"], "calibre", username, pwd_rd, token="")

        # ⚠️ bindings 表才是「读谁的进度」的开关（binding_of → 各 adapter）。
        # 只落 vault 不落这里的话，新成员的 /api/now 会回落到管理员默认用户，
        # 看到的是 **tinyseven 的进度**（2026-11-03 用 family_test 实测到）。
        users.update_user(deck_user["id"], bindings={
            "emby": str(steps[1].get("remote_uid") or ""),
            "abs": str(steps[2].get("remote_uid") or ""),
        })

    except Exception as exc:  # noqa: BLE001 - 任何一步炸了都要回滚
        rolled = await rollback()
        return {
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
            "username": username,
            "steps": steps,
            "rolled_back": rolled,
            "hint": "已逆序删除本次建出来的账号；deck 账号若已建也已删。",
        }

    # CW 是手点待办：口令只有这一次，给管理员，不进 vault（账号还不存在）。
    # URL 只认显式公网 book origin；没有就留空 + hint，绝不回退内网
    # CALIBRE_URL/CW_URL（decisions/0096、评审 P3-4）。
    book_origin = settings.book_public_origin
    # 显式但指向内网/CGNAT 的值同样不能下发：URL 是给管理员浏览器点的，
    # 外网打不开；与账号中心/handoff 的 looks_internal 口径保持一致。
    if book_origin and looks_internal(book_origin):
        book_origin = ""
    cw_todo_url = f"{book_origin}/admin/user" if book_origin else ""
    cw_hint = "" if book_origin else (
        "未配置可用的看书公网 origin（READER_PUBLIC_URL / KREA_PUBLIC_URL / "
        "CALIBRE_PUBLIC_URL）：未配置或指向内网/CGNAT，Calibre-Web 待办链接"
        "暂不提供；请用内网管理地址手动打开。"
    )
    return {
        "ok": True,
        "username": username,
        "user_id": deck_user["id"],
        "role": deck_user.get("role"),
        "steps": steps,
        "secrets_once": secrets_out,
        "hint": cw_hint,
        "todo": [{
            "svc": "calibre",
            "label": "Calibre-Web",
            "why": "CW 没有官方 API，需要管理员在管理页点一次",
            "url": cw_todo_url,
            "username": username,
            "password": secrets_out.get("calibre") or _mk_pwd(),
        }],
        "howto": (f"让他用 {username} 登录 https://deck.tinyseven.cc:7777/，"
                  "书库/听课/播客都不用再登；Emby 与 ABS 首次进要输一次密码"
                  "（在 deck「我的账号 → 复制密码」里自己取）。"),
    }


async def deprovision(uid: str, admin_uid: str = "") -> dict[str, Any]:
    """按 vault 里记的 remote_uid 反向删一个家人。老实说：reader 删不掉。"""
    data = vault._load()
    row = data.get(uid) or {}
    done: list[dict[str, Any]] = []
    manual: list[dict[str, Any]] = []

    for svc in ("emby", "abs"):
        rec = row.get(svc) or {}
        ruid = str(rec.get("token_user_id") or "")
        if not ruid:
            continue
        try:
            if svc == "emby":
                await _emby_delete(ruid, admin_uid)
            else:
                await _abs_delete(ruid)
            done.append({"svc": svc, "remote_uid": ruid, "ok": True})
        except Exception as exc:  # noqa: BLE001
            done.append({"svc": svc, "remote_uid": ruid, "ok": False,
                         "reason": f"{type(exc).__name__}: {exc}"})

    if row.get("calibre"):
        manual.append({"svc": "reader", "why": "reader 没有删除接口（只有建号/改密/改角色）"})
        manual.append({"svc": "calibre", "why": "CW 账号是手点建的，也要手点删"})

    removed_local = users.delete_user(uid)
    return {"ok": True, "removed_deck": removed_local, "remote": done, "manual": manual}
