"""`health` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

import logging
import time

from .deps import *

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/health", response_model=HealthResponse)
async def health(request: Request):
    payload: dict = {
        "ok": True,
        "version": request.app.version,
        "mcp": bool(get_mcp_token(request)),
    }
    try:
        info = health_svc.verify()
    except health_svc.DatabaseError as exc:
        # 首次请求（或测试里未跑 lifespan）库还没建：补一次 initialize；
        # 其他 DB 错误一律反映为不健康，不能继续报 ok=True（评审 P2-7）。
        if isinstance(exc, health_svc.StorageUnavailable) and not health_svc.db_path().exists():
            try:
                health_svc.initialize()
                info = health_svc.verify()
            except Exception as init_exc:  # noqa: BLE001
                log.warning("health db initialize failed: %s", type(init_exc).__name__)
                payload.update(
                    {"ok": False, "db": {"ok": False, "error": type(init_exc).__name__}}
                )
                return JSONResponse(payload, status_code=503)
        else:
            payload.update({"ok": False, "db": {"ok": False, "error": type(exc).__name__}})
            return JSONResponse(payload, status_code=503)
    except Exception as exc:  # noqa: BLE001 - 健康检查永不 500
        log.warning("health db verify failed: %s", type(exc).__name__)
        payload.update({"ok": False, "db": {"ok": False, "error": type(exc).__name__}})
        return JSONResponse(payload, status_code=503)
    payload["db"] = {
        "ok": bool(info.get("ok")),
        "version": info.get("version"),
        "journal_mode": info.get("journal_mode"),
        "integrity": info.get("integrity"),
    }
    if not info.get("ok"):
        payload["ok"] = False
        return JSONResponse(payload, status_code=503)
    return payload

@router.get("/api/version", response_model=VersionResponse)
async def api_version() -> Response:
    """2026-11-05：版本号给用户看，判断"是不是旧页面"。

    返回 HTML 的 md5 前 7 位 + 文件修改时间 + 大小 + 容器启动时间。
    """
    import hashlib

    web = ROOT / "web"
    idx = web / "index.html"
    try:
        raw = idx.read_bytes()
        h = hashlib.md5(raw).hexdigest()[:7]
        mt = time.strftime("%m-%d %H:%M", time.localtime(idx.stat().st_mtime))
        size = len(raw)
    except Exception as exc:  # noqa: BLE001
        log.warning("version index read failed: %s", type(exc).__name__)
        h, mt, size = "unknown", "unknown", 0
    try:
        import os
        up = int(time.time() - os.stat("/proc/1").st_mtime)
        uptime = "%dh%dm" % (up // 3600, (up % 3600) // 60)
    except Exception as exc:  # noqa: BLE001
        log.warning("uptime read failed: %s", type(exc).__name__)
        uptime = "?"
    return JSONResponse(
        {"hash": h, "built": mt, "size": size, "uptime": uptime},
        headers={"Cache-Control": "no-store"})

@router.get("/api/health/services", response_model=HealthServicesResponse)
async def service_health(request: Request) -> Response:
    """健康点单独一个接口，避免内网不可达的服务拖慢首屏（见 decisions/0001 风险项）。

    P0（decisions/0085）：未登录不得读到上游清单；登录成员可见，保持首页健康点。
    """
    user = _current_user(request)
    if user is None:
        return JSONResponse(
            {"error": "unauthorized", "hint": "先登录（/login）"},
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
    try:
        detail = await health_svc.probe_detail()
    except Exception as exc:  # noqa: BLE001
        log.warning("service health probe failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": str(exc), "up": {}, "services": []},
            headers={"Cache-Control": "no-store"},
        )

    def _iso(ts: float) -> str:
        if not ts:
            return ""
        from datetime import datetime, timezone

        return datetime.fromtimestamp(float(ts), tz=timezone.utc).isoformat(timespec="seconds")

    required_ids = {spec.key for spec in catalog_svc.REQUIRED}
    required_configured = {spec.key: catalog_svc.configured(spec) for spec in catalog_svc.REQUIRED}
    # 未配置的必需服务不能因为旧缓存/旧目标还留在 up 里而显示在线。
    up = {
        key: bool(item.get("up"))
        for key, item in detail.items()
        if key not in required_ids or required_configured.get(key, False)
    }
    rows: list[dict] = []
    for spec in catalog_svc.REQUIRED:
        item = detail.get(spec.key)
        configured = catalog_svc.configured(spec)
        if not configured:
            # 未配置优先于任何探测结果：旧缓存/旧目标不能把「没配」显示成在线，
            # 也不能掩盖服务已被停用（评审 P1-1）。
            status, checked_at = "unconfigured", ""
        elif item is not None:
            status = str(item.get("status") or ("up" if item.get("up") else "down"))
            checked_at = _iso(item.get("checked_at") or 0)
        else:
            # 已配置但不在本轮探测目标里：绝不冒充在线（0091/0093）。
            status, checked_at = "unknown", ""
        rows.append({
            "id": spec.key,
            "name": spec.label,
            "status": status,
            "checked_at": checked_at,
            "required": True,
        })
    known = {str(c.id): c.name for c in health_svc.load_services()}
    for key, item in detail.items():
        if key in required_ids:
            continue
        rows.append({
            "id": key,
            "name": known.get(key, key),
            "status": str(item.get("status") or ("up" if item.get("up") else "down")),
            "checked_at": _iso(item.get("checked_at") or 0),
            "required": False,
        })
    checked = max((float(v.get("checked_at") or 0) for v in detail.values()), default=0.0)
    return JSONResponse(
        {"ok": True, "up": up, "services": rows, "checked_at": _iso(checked)},
        headers={"Cache-Control": "no-store"},
    )

@router.get("/api/health/sso", response_model=SSOHealthResponse)
async def api_health_sso(request: Request) -> JSONResponse:
    """身份链路自检：一次跑完「vault 有凭据 → 能登 CW → reader 认得」，写清断在哪一跳。

    为什么要有这个：过去四轮登录墙都是同一类问题的变体，每次靠人肉翻浏览器
    cookie 面板和容器日志定位。把它做成接口，出问题先看这里。
    """
    out = {"ok": False, "steps": []}
    user = _current_user(request)
    if user is None:
        out["steps"].append({"step": "deck 会话", "ok": False, "hint": "未登录 deck"})
        return JSONResponse(out, status_code=401)
    out["steps"].append({"step": "deck 会话", "ok": True, "detail": user.get("name", "")})

    cred = None
    try:
        cred = vault_svc.get_credential(user["id"], "calibre")
    except Exception as exc:  # noqa: BLE001
        log.warning("calibre credential read failed: %s", type(exc).__name__)
        cred = None
    has_cred = bool(cred and cred.get("username") and cred.get("password"))
    out["steps"].append({"step": "账号映射（calibre）", "ok": has_cred,
                         "hint": "" if has_cred else "到「账号中心」里绑一次 Calibre-Web"})
    if not has_cred:
        return JSONResponse(out)

    if not settings.effective_calibre_url:
        out["steps"].append({"step": "服务端登 Calibre-Web", "ok": False,
                             "hint": "CALIBRE_URL/CW_URL 未配置"})
        return JSONResponse(out)

    cw = await _cw_silent_login(user["id"])
    out["steps"].append({"step": "服务端登 Calibre-Web", "ok": bool(cw),
                         "hint": "" if cw else "CW 拒绝凭据或连不上，看 deck 日志"})
    if not cw:
        return JSONResponse(out)

    if not settings.reader_url:
        out["steps"].append({"step": "reader 可达", "ok": False,
                             "hint": "READER_URL/KREA_URL 未配置"})
        return JSONResponse(out)

    import httpx
    url = settings.reader_url.rstrip("/") + "/reader/api/home"
    try:
        async with http_svc.make_client(settings, timeout=httpx.Timeout(2.0, connect=1.0),
                               follow_redirects=False) as client:
            r = await client.get(url, headers={"cookie": "session=" + cw, "accept": "application/json"})
        ok = r.status_code == 200 and bool(r.json().get("authenticated"))
        out["steps"].append({"step": "reader 认这个会话", "ok": ok,
                             "hint": "" if ok else "reader 与 CW 的 flask_session_key 不一致（挂载的 app.db 是否当前那份）"})
        out["ok"] = ok
    except Exception as exc:  # noqa: BLE001
        log.warning("reader health check failed: %s", type(exc).__name__)
        # 步骤名与正常分支保持固定四步；异常类型只进日志，不下发内部细节
        # （评审 P3-4）。
        out["steps"].append({
            "step": "reader 认这个会话",
            "ok": False,
            "hint": "reader 不可达或返回异常，看 deck 日志与 reader 容器",
        })
    return JSONResponse(out)
