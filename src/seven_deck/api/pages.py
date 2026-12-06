"""`pages` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

from .deps import *

router = APIRouter()


@router.get("/settings")
async def settings_page(request: Request):
    # 2026-11-05：设置并入 /admin/users，老链接 302 过去。
    # 2026-11-29：遗留的旧设置页与其路由一起删掉（0083）。
    from fastapi.responses import RedirectResponse

    return RedirectResponse("/admin/users#me", status_code=302)

@router.get("/admin/users")
async def admin_users_page(request: Request):
    """用户管理页（2026-11-05）。管理员专属，但页面本身只做静态壳，
    真正的权限判断在 /api/admin/users（member 调它会 403）。"""
    from fastapi.responses import HTMLResponse

    web_dir = ROOT / "web"
    f = web_dir / "admin.html"
    if not f.exists():
        return HTMLResponse("<h1>admin.html 缺失</h1>", status_code=500)
    return HTMLResponse(f.read_text(encoding="utf-8"))

@router.get("/login")
async def login_page(request: Request) -> object:
    """登录页的短地址：web/ 下是 login.html，这里做个名字上的跳转。

    **必须把 query 原样带过去**：门户的「通过主页登录」会带 `?next=<门户地址>`，
    307 到 /login.html 时丢掉 query 的话，登录完就回不到门户了（2026-11-03）。
    """
    from fastapi.responses import RedirectResponse

    qs = str(request.url.query or "")
    return RedirectResponse("/login.html" + ("?" + qs if qs else ""), status_code=307)

@router.get("/go")
async def go_page(
    request: Request, url: str = Query(""), name: str = Query(""), sec: int = Query(5)
) -> object:
    """外链启动页（decisions/0047）：倒数自动打开目标站，可停住、可立即去。

    外网收藏 / 外网服务全走这里——人先看到「要开去哪儿」，再数 5 秒；
    AI 打开外站也同人一样给这页（倒计时是给扫码登录等动作留时间的）。
    `sec=1..60` 定倒计时长度，默认 5 秒（0047 勘误；2026-11-29 起代码与文案一致，
    页内自动打开走 sec=1 的快版，不双重倒数）。
    只跳 http(s) 外部域名；内网地址 / 纯 IP / 非网页 scheme 一律拒绝。
    """
    import ipaddress
    from urllib.parse import urlparse

    u = urlparse(url or "")
    host = (u.hostname or "").lower()
    looks_lan = (
        host in ("localhost", "") or host.startswith(("127.", "10.", "192.168."))
        or host.endswith((".local", ".lan", ".internal", ".arpa"))
        or (host.startswith("172.") and host.split(".")[:2][-1].isdigit()
            and 16 <= int((host.split(".") + ["0"])[1]) <= 31)
    )
    ip_like = False
    try:
        ipaddress.ip_address(host)
        ip_like = True
    except ValueError:
        pass
    if u.scheme not in ("http", "https") or ip_like or looks_lan:
        return JSONResponse({"error": "bad_url"}, status_code=400)
    safe_url = json.dumps(url).replace("<", "\\u003c")
    try:
        _sec = int(sec)
    except (TypeError, ValueError):
        _sec = 5
    secs = min(60, max(1, _sec))
    shown = (name or host).strip() or host
    return HTMLResponse(
        f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html_escape(shown[:40])} · {secs} 秒后打开</title>
<style>
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;display:grid;place-items:center;
  background:#0b0e14;color:#e8eaf2;font-family:-apple-system,'PingFang SC','Microsoft YaHei',sans-serif}}
.card{{text-align:center;padding:44px 52px;border-radius:22px;background:#141824;
  border:1px solid rgba(255,255,255,.08);box-shadow:0 20px 60px rgba(0,0,0,.45);max-width:86vw}}
.lg{{width:88px;height:88px;margin:0 auto 18px;border-radius:22px;display:grid;place-items:center;
  font-size:34px;font-weight:700;color:#fff;letter-spacing:1px;
  background:linear-gradient(135deg,#4d6bfe,#7b5cff);box-shadow:0 10px 30px rgba(77,107,254,.3)}}
h1{{margin:0 0 6px;font-size:21px;word-break:break-all}}
.sub{{margin:0 0 24px;color:#8a90a8;font-size:13px;word-break:break-all}}
.cnt{{font-size:62px;font-weight:700;color:#4d6bfe;font-variant-numeric:tabular-nums;line-height:1}}
.hint{{margin-top:10px;color:#8a90a8;font-size:12px}}
.row{{margin-top:22px;display:flex;gap:10px;justify-content:center;flex-wrap:wrap}}
a.g{{display:inline-block;padding:10px 22px;border-radius:13px;font-size:14px;text-decoration:none;
  background:#4d6bfe;color:#fff;font-weight:600}}
a.g:hover{{filter:brightness(1.1)}}
button.st{{padding:10px 22px;border-radius:13px;font-size:14px;cursor:pointer;
  border:1px solid rgba(255,255,255,.14);color:#e8eaf2;background:transparent}}
button.st:hover{{background:rgba(255,255,255,.06)}}
</style></head><body>
<div class="card">
  <div class="lg">{html_escape(shown[:2].upper())}</div>
  <h1>{html_escape(shown[:40])}</h1>
  <p class="sub">{html_escape(url[:120])}</p>
  <div class="cnt" id="n">{secs}</div>
  <div class="hint">秒后自动打开 · 扫码 / 验证码时点「停住」，慢慢来</div>
  <div class="row"><a class="g" href="{html_escape(url)}">立即打开</a>
<button class="st" onclick="stop()">停住</button></div>
</div>
<script>
const TARGET = {safe_url};
let n = {secs}; let t = null;
const el = document.getElementById('n');
t = setInterval(() => {{
  n--; el.textContent = n > 0 ? n : 'GO';
  if (n <= 0) {{ clearInterval(t); t = null; location.assign(TARGET); }}
}}, 1000);
function stop(){{ if (t) clearInterval(t); t = null; el.textContent = '∞';
  document.querySelector('.hint').textContent = '已停住，点「立即打开」再去。'; }}
</script></body></html>"""
    )

@router.get("/pub/{slug}")
@router.get("/pub/{slug}/")
async def published_page(request: Request, slug: str) -> object:
    """发布页（decisions/0048）：/pub/<slug>/ 直接给磁盘上的单文件 HTML。

    默认要 deck 登录；public=true 时任何人可看（slug 就是分享链接）。
    渲染带 `CSP: sandbox`（没有 allow-same-origin）——发布页在独立源里跑，
    拿不到 deck 的 cookie，也调不了 deck 的 API。
    """
    from fastapi.responses import HTMLResponse as _HTML

    page = pages_svc.get_page(slug)
    if page is None:
        return JSONResponse({"error": "not_found"}, status_code=404)
    if not page["public"]:
        user = _current_user(request)
        if user is None and not _check_token(request):
            user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
        if user is None:
            return _denied_user()
    resp = _HTML(content=page["html"])
    resp.headers["Content-Security-Policy"] = (
        "sandbox allow-scripts allow-forms allow-modals allow-popups "
        "allow-popups-to-escape-sandbox allow-downloads"
    )
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-cache"
    # 公开分享是产品能力，但不应被搜索引擎索引（decisions/0085）。
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp

@router.get("/api/pages", response_model=PageListResponse)
async def api_pages(request: Request) -> JSONResponse:
    """已发布页清单（登录门）。"""
    user = _current_user(request)
    if user is None and not _check_token(request):
        user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
    if user is None:
        return _denied_user()
    rows = pages_svc.list_pages()
    return JSONResponse({"ok": True, "count": len(rows), "pages": rows})

@router.delete("/api/pages/{slug}", response_model=PageDeleteResponse)
async def api_delete_page(slug: str, request: Request) -> Response:
    deny = _need_admin(request)
    if deny:
        return deny
    r = pages_svc.delete_page(slug)
    if r is None:
        return JSONResponse({"ok": False, "error": "页面不存在或 slug 非法"}, status_code=404)
    return JSONResponse({"ok": True, **r})

@router.get("/api/pages-trash", response_model=PageListResponse)
async def api_pages_trash(request: Request) -> Response:
    deny = _need_admin(request)
    if deny:
        return deny
    rows = pages_svc.list_trash()
    return JSONResponse({"ok": True, "count": len(rows), "items": rows},
                        headers={"Cache-Control": "no-store"})

@router.post("/api/pages-trash/{trashed}/restore", response_model=PageRestoreResponse)
async def api_restore_page(trashed: str, request: Request) -> Response:
    deny = _need_admin(request)
    if deny:
        return deny
    r = pages_svc.restore_page(trashed)
    if r is None:
        return JSONResponse({"ok": False, "error": "回收项不存在、格式非法，或同名页面已存在"}, status_code=400)
    return JSONResponse({"ok": True, **r})

@router.post("/api/pages", response_model=PublishResponse)
@router.post("/api/publish", response_model=PublishResponse)
async def api_publish_page(request: Request) -> JSONResponse:
    """发布 / 覆盖一页（登录或 MCP_TOKEN）。外部 agent 的入口，见 decisions/0048。

    - JSON：`{"title": "...", "slug": "...", "html": "<html>…", "public": false}`
    - 表单：multipart 的 `file`（上传 .html）或 `html` 字段
    只写磁盘、只新建/覆盖，不删任何东西；返回相对 url 与绝对 abs_url。
    """
    user = _current_user(request)
    if user is None and not _check_token(request):
        user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
    if user is None:
        # 发布专用令牌（decisions/0049）：只在这个接口有效，干不了别的
        scheme, _, value = (request.headers.get("authorization") or "").partition(" ")
        if scheme.lower() != "bearer" or not publish_tokens_svc.verify(value.strip()):
            return _denied_user()
        user = {"name": "publish-token", "role": "publish", "bindings": {}, "id": ""}
    body, err = await _publish_body(request)
    if err is not None:
        return err
    body = body or {}
    # P0（decisions/0085）：公开发布只给管理员；成员/发布令牌/普通个人令牌
    # 只能发私有页，且在写盘之前拒绝，绝不覆盖旧页。
    if bool(body.get("public")) and (user.get("role") or "") != "admin":
        return JSONResponse(
            {"error": "forbidden", "hint": "公开发布仅管理员"},
            status_code=403,
        )
    title = str(body.get("title") or "").strip()
    slug = str(body.get("slug") or "").strip().lower() or pages_svc.suggest_slug(title)
    out = pages_svc.publish(
        slug,
        str(body.get("html") or ""),
        title=title,
        public=bool(body.get("public")),
        actor=(user or {}).get("name", ""),
    )
    if not out.get("ok"):
        return JSONResponse(out, status_code=400)
    base = (settings.deck_public or str(request.base_url)).rstrip("/")
    out["abs_url"] = base + out["url"]
    out["hint"] = "把 abs_url 给用户，或让他在首页「我的页面」里点开；要改就同 slug 再发一次。"
    return JSONResponse(out)

@router.get("/api/publish-tokens", response_model=PublishTokenListResponse)
async def api_publish_tokens(request: Request) -> JSONResponse:
    """发布令牌清单（只看元数据，永远不返回明文，decisions/0049）。"""
    user = _token_admin(request)
    if user is None:
        return _denied_user()
    rows = publish_tokens_svc.list_tokens()
    return JSONResponse({"ok": True, "count": len(rows), "tokens": rows})

@router.post("/api/publish-tokens", response_model=PublishTokenCreateResponse)
async def api_publish_token_create(request: Request) -> JSONResponse:
    """生成一枚发布令牌：明文只在这一次响应里出现。"""
    user = _token_admin(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, PublishTokenCreate)
    out = publish_tokens_svc.create(body.label or "")
    return JSONResponse(out)

@router.delete("/api/publish-tokens/{tid}", response_model=PublishTokenRevokeResponse)
async def api_publish_token_revoke(request: Request, tid: str) -> JSONResponse:
    """吊销一枚（立即失效）。删的是凭据本身，不是内容。"""
    user = _token_admin(request)
    if user is None:
        return _denied_user()
    ok = publish_tokens_svc.revoke(tid)
    return JSONResponse({"ok": ok, **({} if ok else {"error": "没有这枚令牌"})})

@router.get("/manifest.webmanifest")
async def webmanifest() -> FileResponse:
    return FileResponse(
        ROOT / "web" / "manifest.webmanifest",
        media_type="application/manifest+json",
        headers={"Cache-Control": "no-cache"},
    )

@router.get("/sw.js")
async def service_worker() -> FileResponse:
    return FileResponse(
        ROOT / "web" / "sw.js",
        media_type="application/javascript",
        # 2026-11-05：SW 文件本身绝不能被缓存，否则旧 worker 永远不更新。
        headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                 "Pragma": "no-cache", "Expires": "0"},
    )
