"""`health` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

import logging
import os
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
        result = await health_svc.probe()
    except Exception as exc:  # noqa: BLE001
        log.warning("service health probe failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "error": str(exc), "up": {}},
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse({"ok": True, "up": result}, headers={"Cache-Control": "no-store"})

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
    out["steps"].append({"step": "应用绑定（calibre）", "ok": has_cred,
                         "hint": "" if has_cred else "到「应用绑定」里绑一次 Calibre-Web"})
    if not has_cred:
        return JSONResponse(out)

    cw = await _cw_silent_login(user["id"])
    out["steps"].append({"step": "服务端登 Calibre-Web", "ok": bool(cw),
                         "hint": "" if cw else "CW 拒绝凭据或连不上，看 deck 日志"})
    if not cw:
        return JSONResponse(out)

    import httpx
    url = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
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
        out["steps"].append({"step": "reader 可达", "ok": False, "hint": type(exc).__name__})
    return JSONResponse(out)
