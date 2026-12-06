"""`admin` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

import logging

from .deps import *

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/admin/users/{uid}/links", response_model=AdminLinkListResponse)
async def api_admin_user_links(uid: str, request: Request) -> JSONResponse:
    me, deny = _require_admin(request)
    if deny:
        return deny
    u = _find_uid(uid)
    if u is None:
        return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
    return JSONResponse({"ok": True, "user": {"id": u.get("id"), "name": u.get("name")},
                         "my_links": accounts.my_links_of(u)}, headers={"Cache-Control": "no-store"})

@router.post("/api/admin/users/{uid}/links", response_model=UserResponse)
async def api_admin_user_link_add(uid: str, request: Request) -> JSONResponse:
    me, deny = _require_admin(request)
    if deny:
        return deny
    u = _find_uid(uid)
    if u is None:
        return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
    body = await read_model(request, LinkCreate)
    name = (body.name or "").strip()
    url = (body.url or "").strip()
    if not name or not url:
        return JSONResponse({"ok": False, "error": "name 和 url 都要填"}, status_code=400)
    if not (url.startswith("http://") or url.startswith("https://")):
        return JSONResponse({"ok": False, "error": "url 必须以 http(s):// 开头"}, status_code=400)
    got = accounts.add_my_link(u.get("id") or "", name[:40], url[:500])
    if got is None:
        return JSONResponse({"ok": False, "error": "写入失败"}, status_code=500)
    return JSONResponse({"ok": True, "user": got})

@router.put("/api/admin/users/{uid}/links/{lid}", response_model=UserResponse)
async def api_admin_user_link_update(uid: str, lid: str, request: Request) -> JSONResponse:
    me, deny = _require_admin(request)
    if deny:
        return deny
    u = _find_uid(uid)
    if u is None:
        return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
    body = await read_model(request, LinkUpdate)
    name = body.name
    url = body.url
    if url is not None and not (url.startswith("http://") or url.startswith("https://")):
        return JSONResponse({"ok": False, "error": "url 必须以 http 开头"}, status_code=400)
    got = accounts.update_my_link(u.get("id") or "", lid, name, url)
    if got is None:
        return JSONResponse({"ok": False, "error": "没这条链接"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.delete("/api/admin/users/{uid}/links/{lid}", response_model=OkResponse)
async def api_admin_user_link_delete(uid: str, lid: str, request: Request) -> JSONResponse:
    me, deny = _require_admin(request)
    if deny:
        return deny
    u = _find_uid(uid)
    if u is None:
        return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
    got = accounts.delete_my_link(u.get("id") or "", lid)
    if got is None:
        return JSONResponse({"ok": False, "error": "没这条链接"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.get("/api/admin/users/{uid}/bindings", response_model=BindingListResponse)
async def api_admin_bindings(
    uid: str, request: Request, check: int = Query(0)
) -> JSONResponse:
    me, deny = _require_admin(request)
    if deny:
        return deny
    u = _find_uid(uid)
    if u is None:
        return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
    target_uid = u.get("id") or ""
    if check:
        # 只验目标成员，不验当前管理员：旧页面串用 /api/me/bindings/check 的 bug。
        await bindcheck_svc.verify_many(target_uid)
    return JSONResponse({"ok": True, "user": {"id": u.get("id"), "name": u.get("name")},
                         "bindings": _bindings_snapshot(target_uid)},
                        headers={"Cache-Control": "no-store"})

@router.post("/api/admin/users/{uid}/bindings/{svc}", response_model=BindingListResponse)
async def api_admin_bind(uid: str, svc: str, request: Request) -> JSONResponse:
    me, deny = _require_admin(request)
    if deny:
        return deny
    u = _find_uid(uid)
    if u is None:
        return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
    try:
        binding_key = catalog_svc.resolve(svc)
    except ValueError:
        return JSONResponse({"ok": False, "error": "bad_request", "hint": "不认识的服务"},
                            status_code=400)
    body = await read_model(request, BindingCreate)
    username = (body.username or "").strip()
    password = body.password
    if not username or not password:
        return JSONResponse({"ok": False, "error": "账号和密码都要填"}, status_code=400)
    try:
        await _bind_user_svc(u.get("id") or "", binding_key, username, password, source="admin")
    except Exception as exc:  # noqa: BLE001
        log.warning("admin bind user failed: %s", type(exc).__name__)
        audit_svc.record(
            "binding.bind",
            {"service": binding_key, "requested": svc, "target": u.get("name") or "",
             "username": username, "source": "admin"},
            {"ok": False, "error": accounts.bind_error(exc)[1].get("error", "")},
            user=me.get("name") or "",
        )
        return _bind_error(exc)
    audit_svc.record(
        "binding.bind",
        {"service": binding_key, "requested": svc, "target": u.get("name") or "",
         "username": username, "source": "admin"},
        {"ok": True},
        user=me.get("name") or "",
    )
    return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")})

@router.delete("/api/admin/users/{uid}/bindings/{svc}", response_model=BindingListResponse)
async def api_admin_unbind(uid: str, svc: str, request: Request) -> JSONResponse:
    me, deny = _require_admin(request)
    if deny:
        return deny
    u = _find_uid(uid)
    if u is None:
        return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
    try:
        binding_key = catalog_svc.resolve(svc)
    except ValueError:
        return JSONResponse({"ok": False, "error": "bad_request", "hint": "不认识的服务"},
                            status_code=400)
    removed = vault_svc.clear(u.get("id") or "", binding_key)
    audit_svc.record(
        "binding.unbind",
        {"service": binding_key, "requested": svc, "target": u.get("name") or ""},
        {"ok": bool(removed)},
        user=me.get("name") or "",
    )
    return JSONResponse({"ok": True, "bindings": _bindings_snapshot(u.get("id") or "")})

@router.put("/api/admin/users/{uid}/role", response_model=OkResponse)
async def api_set_role(uid: str, request: Request) -> Response:
    _me = _current_user(request)
    if _me is None or (_me.get("role") or "") != "admin":
        return JSONResponse({"ok": False, "error": "仅管理员"}, status_code=403)
    body = await read_model(request, RoleUpdate)
    role = (body.role or "").strip()
    if role not in ("admin", "member"):
        return JSONResponse({"ok": False, "error": "角色只能是 admin / member"}, status_code=400)
    u = _find_by_id_or_name(uid)
    if not u:
        return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
    # 最后管理员检查放进同一个写事务，避免两个管理员并发降级后归零。
    got, reason = admin_svc.set_role(str(u.get("id")), role)
    if reason == "last_admin":
        return JSONResponse(
            {"ok": False, "error": "这是最后一个管理员，不能降级；请先把别人设为 admin"},
            status_code=400)
    if got is None:
        return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
    return JSONResponse({"ok": True, "role": role})

@router.put("/api/admin/users/{uid}/password", response_model=OkResponse)
async def api_set_password(uid: str, request: Request) -> Response:
    me = _current_user(request)
    if me is None:
        return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
    target = _find_by_id_or_name(uid)
    if not target:
        return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
    if (me.get("role") != "admin") and (target.get("id") != me.get("id")):
        return JSONResponse({"ok": False, "error": "只能改自己的密码"}, status_code=403)
    body = await read_model(request, AdminPasswordReset)
    pw = str(body.password or "")
    # P0（decisions/0085）：不再保留 6 位特例，按目标账号角色统一 8/10 位。
    try:
        accounts.validate_new_password(pw, target.get("role") or "member")
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    # 2026-11-05 修 bug：字段名是 password_hash（不是 pw / pw_hash）。
    got = admin_svc.set_password_hash(str(target.get("id")), accounts.hash_password(pw))
    if got is None:
        return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
    return JSONResponse({"ok": True})

@router.get("/api/admin/users/{uid}/account", response_model=AccountResponse)
async def api_account_info(uid: str, request: Request) -> Response:
    me = _current_user(request)
    if me is None:
        return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
    target = _find_by_id_or_name(uid)
    if not target:
        return JSONResponse({"ok": False, "error": "用户不存在"}, status_code=404)
    if (me.get("role") != "admin") and (target.get("id") != me.get("id")):
        return JSONResponse({"ok": False, "error": "无权查看他人"}, status_code=403)
    return JSONResponse({"ok": True, "account": {
        "id": target.get("id"), "name": target.get("name"),
        "role": target.get("role") or "member",
        "last_login": target.get("last_login") or "",
        "enabled": target.get("enabled", True),
    }})

@router.get("/api/admin/users", response_model=UserListResponse)
async def api_admin_users(request: Request) -> JSONResponse:
    # 2026-11-05：member 也允许进（个人设置并入此页），但服务端只返回他自己。
    me, deny = _require_admin(request)
    if deny:
        # 不是 admin：只回自己那一条，不暴露其他人
        cur = _current_user(request)
        if cur is None:
            return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
        only = [u for u in accounts.list_users() if u.get("id") == cur.get("id")]
        rows = []
        for u in only:
            rows.append({
                "id": u.get("id"), "name": u.get("name"), "role": u.get("role"),
                "created": u.get("created"),
                "bindings": u.get("bindings") or {},
                "vault": u.get("vault") or {},
                "visibility": accounts.visibility_of(u),
                "my_links": accounts.my_links_of(u),
            })
        # 2026-11-05 关键修复：必须带 catalog / modules，否则 admin.html 的
        # paint() 里 DATA.modules.forEach 抛错，整个展开面板变空白。
        return JSONResponse({
            "ok": True, "users": rows, "self_only": True,
            "catalog": [x.to_dict() for x in registry_svc.load_services()],
            "modules": accounts.MODULES,
        }, headers={"Cache-Control": "no-store"})
    rows = []
    for u in accounts.list_users():
        rows.append({
            "id": u.get("id"), "name": u.get("name"), "role": u.get("role"),
            "created": u.get("created"),
            "bindings": u.get("bindings") or {},
            "vault": u.get("vault") or {},
            "visibility": u.get("visibility") or accounts.default_visibility(u.get("role") or "member"),
        })
    return JSONResponse({
        "ok": True,
        "users": rows,
        "catalog": [s.to_dict() for s in registry_svc.load_services()],
        "modules": accounts.MODULES,
    }, headers={"Cache-Control": "no-store"})

@router.put("/api/admin/users/{uid}/visibility", response_model=UserResponse)
async def api_admin_set_visibility(uid: str, request: Request) -> JSONResponse:
    # 2026-11-05：member 也能改**自己**的可见性（个人设置里要能勾选）。
    me, deny = _require_admin(request)
    if deny:
        cur = _current_user(request)
        if cur is None:
            return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
        target = _find_by_id_or_name(uid)
        if target is None or target.get("id") != cur.get("id"):
            return JSONResponse({"ok": False, "error": "只能改自己的显示设置"}, status_code=403)
    body = await read_model(request, VisibilityUpdate)

    vis = body.visibility
    if vis is not None and not isinstance(vis, dict):
        return JSONResponse({"ok": False, "error": "visibility 必须是对象或 null"}, status_code=400)
    if isinstance(vis, dict):
        # 只认这三个键，余下一律丢掉（防脏数据写进账号文件）
        clean = {
            "modules": [m for m in (vis.get("modules") or []) if m in accounts.MODULES],
            "services": vis.get("services"),
            "ext": vis.get("ext"),
        }
        if clean["services"] is not None:
            clean["services"] = [str(x) for x in clean["services"]][:200]
        if clean["ext"] is not None:
            clean["ext"] = [str(x) for x in clean["ext"]][:200]
        vis = clean

    got = accounts.set_visibility(uid, vis)
    if got is None:
        return JSONResponse({"ok": False, "error": "没这个用户"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.post("/api/admin/users/{uid}/copy-from/{other}", response_model=UserResponse)
async def api_admin_copy_visibility(uid: str, other: str, request: Request) -> JSONResponse:
    me, deny = _require_admin(request)
    if deny:
        return deny
    # other 可以是 uid 或用户名；先按 id 找，再按名字找
    src = accounts.find_user_by_id(other) or accounts.find_user(other)
    if src is None:
        return JSONResponse({"ok": False, "error": "源用户不存在"}, status_code=404)
    vis = accounts.visibility_of(src)
    got = accounts.set_visibility(uid, vis)
    if got is None:
        return JSONResponse({"ok": False, "error": "目标用户不存在"}, status_code=404)
    return JSONResponse({"ok": True, "user": got})

@router.get("/api/service-users", response_model=ServiceUsersResponse)
async def api_service_users(request: Request) -> JSONResponse:
    """Emby / Audiobookshelf 上的账号清单，给管理员挑绑定时用。"""
    if not isinstance((admin := _admin(request)), dict):
        return admin
    try:
        emby_rows = await admin_svc.list_emby_users()
    except Exception as exc:  # noqa: BLE001
        log.warning("service users emby failed: %s", type(exc).__name__)
        emby_rows = []
    try:
        abs_rows = await admin_svc.list_abs_users()
    except Exception as exc:  # noqa: BLE001
        log.warning("service users abs failed: %s", type(exc).__name__)
        abs_rows = []
    return JSONResponse(
        {"ok": True, "emby": emby_rows, "abs": abs_rows}
    )

@router.get("/api/users", response_model=UserListResponse)
async def api_users(request: Request) -> JSONResponse:
    if not isinstance((admin := _admin(request)), dict):
        return admin
    return JSONResponse({"ok": True, "users": accounts.list_users()})

@router.post("/api/users", response_model=UserResponse)
async def api_users_add(request: Request) -> JSONResponse:
    if not isinstance((admin := _admin(request)), dict):
        return admin
    body = await read_model(request, UserCreate)
    try:
        user = accounts.add_user(
            body.name,
            body.password,
            role=body.role or "member",
        )
    except ValueError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "user": user})

@router.patch("/api/users/{uid}", response_model=UserResponse)
async def api_users_patch(uid: str, request: Request) -> JSONResponse:
    if not isinstance((admin := _admin(request)), dict):
        return admin
    body = await read_model(request, UserPatch)
    password = body.password
    bindings = body.bindings
    try:
        if password:
            # 管理员重置：会 +1 会话代数，这个人的旧会话全部作废（decisions/0032）
            user = accounts.reset_password(uid, str(password))
            if user is None:
                return JSONResponse({"error": "not_found"}, status_code=404)
        user = accounts.update_user(
            uid,
            password=None,  # 密码只走 reset_password，别绕过代数
            bindings=bindings if isinstance(bindings, dict) else None,
        )
        if user is not None and isinstance(bindings, dict):
            # 旧管理员下拉分配/清空 id 也是改映射，必须留审计（评审 P2-4/P3-1）。
            admin = _admin(request)
            audit_svc.record(
                "binding.bind",
                {
                    "service": "emby/abs",
                    "target": user.get("name") or "",
                    "bindings": {str(k): str(v) for k, v in bindings.items()},
                    "source": "admin_dropdown",
                },
                {"ok": True},
                user=(admin.get("name") or "") if isinstance(admin, dict) else "",
            )
    except (ValueError, TypeError) as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    if user is None:
        return JSONResponse({"error": "not_found"}, status_code=404)
    return JSONResponse({"ok": True, "user": user})

@router.delete("/api/users/{uid}", response_model=OkResponse)
async def api_users_delete(uid: str, request: Request) -> JSONResponse:
    if not isinstance((admin := _admin(request)), dict):
        return admin
    try:
        removed = accounts.delete_user(uid)
    except ValueError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    if not removed:
        return JSONResponse({"error": "not_found"}, status_code=404)
    return JSONResponse({"ok": True})

@router.post("/api/family/add", response_model=FamilyProvisionResponse)
async def api_family_add(request: Request) -> JSONResponse:
    """deck 当账号中心：Emby → ABS → reader 一次开通（CW 那步手点，见 family_svc.py）。"""
    admin = _admin(request)
    if not isinstance(admin, dict):
        return admin
    body = await read_model(request, FamilyProvisionRequest)
    try:
        out = await family_svc.provision(
            body.name,
            role=body.role or "member",
            admin_uid=admin.get("id") or "",
            cw_login=_cw_silent_login,
        )
    except ValueError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    except Exception as exc:  # noqa: BLE001
        log.warning("family provision failed: %s", type(exc).__name__)
        return JSONResponse({"error": "failed",
                             "hint": f"{type(exc).__name__}: {exc}"}, status_code=500)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})

@router.post("/api/family/delete/{uid}", response_model=FamilyDeleteResponse)
async def api_family_delete(uid: str, request: Request) -> JSONResponse:
    """按 vault 里记的 remote_uid 反向删。reader / CW 没有删除接口，返回 manual。"""
    admin = _admin(request)
    if not isinstance(admin, dict):
        return admin

    try:
        out = await family_svc.deprovision(uid, admin_uid=admin.get("id") or "")
    except Exception as exc:  # noqa: BLE001
        log.warning("family deprovision failed: %s", type(exc).__name__)
        return JSONResponse({"error": "failed",
                             "hint": f"{type(exc).__name__}: {exc}"}, status_code=500)
    return JSONResponse(out, headers={"Cache-Control": "no-store"})
