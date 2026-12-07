"""Calibre-Web SSO 与 handoff（decisions/0085/0087）。

从 `main.create_app()` 原样移植：验签后才算登录、同名 Cookie、CW 会话与 deck
用户一致性、剥离 deck_*、页面导航限定、登录/退出抑制窗口都保持。
"""

from __future__ import annotations

import logging
import secrets
from urllib.parse import urlparse

from fastapi import Request

from .. import users, vault
from ..core.config import settings
from . import http, net
from .accounts import issue_session_cookies

log = logging.getLogger(__name__)

#: 必需服务 → Settings 字段（decisions/0093）。账号中心与 handoff 都从这里取，
#: 不再在代码里写死内网 IP/公网域名。
_PUBLIC_RAW = {
    "emby": "emby_public_raw",
    "abs": "abs_public_raw",
    "calibre": "calibre_public_raw",
    "qbittorrent": "qb_public_raw",
    "moviepilot": "mp_public_raw",
}
_PUBLIC_COMPAT = {
    "emby": "emby_public",
    "abs": "abs_public",
    "calibre": "calibre_public",
    "qbittorrent": "qb_public",
    "moviepilot": "mp_public",
}
_INTERNAL = {
    "emby": "emby_url",
    "abs": "abs_url",
    "qbittorrent": "qb_url",
    "moviepilot": "mp_url",
}


def public_url(spec) -> str:
    """应用公网 origin：显式 `*_PUBLIC_URL` 优先，未配置时保持旧有的兼容回退。

    `calibre` 是看书（reader/Krea）的底层凭据 key，但账号中心与 handoff 都用
    book 域；`READER_PUBLIC_URL` / `KREA_PUBLIC_URL` 与 `CALIBRE_PUBLIC_URL`
    必须解析成同一个 origin，否则「账号中心能打开、handoff 却 400」（评审 P2-3）。
    """
    if spec is None:
        return ""
    if spec.key == "calibre":
        raw = (settings.reader_public_raw or settings.calibre_public_raw or "").rstrip("/")
        if raw:
            # handoff 的基址必须是 origin；配置里写成 /reader/ 时不能拼出
            # `https://book/reader/deck-go`（评审 P2-3）。
            parsed = urlparse(raw)
            origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else raw
            # 显式 READER/CALIBRE_PUBLIC_URL 也要过与账号中心同一个内网校验，
            # 否则账号中心禁用「打开」、handoff 仍把内网地址下发（评审 P3-1）。
            return "" if net.looks_internal(origin) else origin
    raw = getattr(settings, _PUBLIC_RAW.get(spec.key, ""), "") or ""
    if raw:
        return "" if net.looks_internal(raw) else raw.rstrip("/")
    compat = getattr(settings, _PUBLIC_COMPAT.get(spec.key, ""), "") or ""
    if compat:
        return "" if net.looks_internal(compat) else compat.rstrip("/")
    fallback = (getattr(spec, "public_url", "") or "").rstrip("/")
    return "" if net.looks_internal(fallback) else fallback


def internal_url(spec) -> str:
    """应用内网 origin：取数/代登录一律走这里（0005 的取数地址）。"""
    if spec is None:
        return ""
    if spec.key == "calibre":
        return settings.effective_calibre_url
    field = _INTERNAL.get(spec.key, "")
    if field:
        return (getattr(settings, field, "") or "").rstrip("/")
    return (getattr(spec, "internal_url", "") or "").rstrip("/")


async def _cw_silent_login(uid: str) -> str:
    """用 vault 里绑定的 Calibre-Web 账密，在服务端登一次，返回 CW 的 session 值。

    为什么放在服务端：跨子域让浏览器"顺便"把 CW cookie 带过去，试过三轮都不稳
    （host-only 残留、同名多值、CSP/预取…）。改成由 deck 亲手持票，浏览器只负责
    接收一个父域 cookie，少一跳就少一个失败点。
    密码只在服务端内存里流转：不写日志、不下发前端。
    """
    import httpx
    from .. import sso as _sso

    spec = _sso.get("calibre")
    if spec is None:
        return ""
    cred = vault.get_credential(uid, "calibre")
    if not cred or not cred.get("username") or not cred.get("password"):
        log.warning("[deck] 静默登录跳过：vault 里没有可用的 calibre 账密（uid=%s, has=%s）"
                  % (uid, bool(cred)))
        return ""
    base = internal_url(spec)
    try:
        async with http.make_client(settings, timeout=httpx.Timeout(4.0, connect=2.0),
                               follow_redirects=False) as client:
            r1 = await client.get(base + "/login")
            import re as _re
            m = _re.search(r'name="csrf_token"[^>]*value="([^"]+)"', r1.text)
            if not m:
                log.warning("[deck] 静默登录失败：CW 登录页没有 csrf_token")
                return ""
            cookies = "; ".join(
                c.split(";")[0] for c in (r1.headers.get_list("set-cookie") or []))
            r2 = await client.post(base + "/login",
                                   data={"username": cred["username"],
                                         "password": cred["password"],
                                         "csrf_token": m.group(1), "submit": "", "next": ""},
                                   headers={"cookie": cookies} if cookies else {},
                                   )
            if 'name="password"' in r2.text:
                log.warning("[deck] 静默登录失败：CW 拒绝了凭据（用户名/密码不对）")
                return ""
            cw = ""
            for c in (r2.headers.get_list("set-cookie") or []):
                name, _, rest = c.partition("=")
                if name.strip() == "session":
                    cw = rest.split(";")[0]
            if not cw:
                log.warning("[deck] 静默登录失败：CW 登录成功但没回 session cookie")
            return cw
    except Exception as exc:  # noqa: BLE001
        log.warning("[deck] 静默登录异常：%s" % type(exc).__name__)
        return ""

def _handoff_url_base(svc: str, request: Request) -> tuple[str, str]:
    """票据要落到哪个域名。（deck 域 = 本请求的 Host；Emby/Calibre 域 = 公网地址）"""
    from .. import sso

    spec = sso.get(svc)
    public = public_url(spec) if spec else ""
    # 2026-11-03：abs 以前特殊处理成「用本请求的 Host」（当时 ABS 与 deck 同域）。
    # 现在 ABS 在独立域 audiobook.tinyseven.cc，票据必须落在**它自己的域**，
    # token 才写得进那域的 localStorage。该域的 /deck-go 由 web-front(8412) 透回 deck。
    return public, urlparse(public).netloc

async def calibre_sso_middleware(request, call_next):
    try:
        path = request.url.path
        # 刚点过退出：60 秒内不做任何 SSO 自动登录，让登录页真的出现
        if request.cookies.get("deck_logged_out"):
            return await call_next(request)
        # 评审 C-1：只看 Cookie 名会把伪造/旧 epoch 的 token 当成已登录，
        # 再用未验签 uid 去换 Calibre-Web 会话。这里必须用验签后的可写会话；
        # sso / v1 / 伪造 / 旧 epoch / 已删用户一律不算。
        _deck_user = users.from_request(dict(request.cookies))
        has_deck = _deck_user is not None
        # ⚠️ 同名 session 可能来两个（父域化之前遗留的 host-only + 新的 Domain=.tinyseven.cc）。
        # Starlette 的 cookies 是 dict，只会留下一个——如果留的是失效的那个，SSO 就永远不成立。
        # 所以这里看原始头，并把**剥离 deck_* 后的 Cookie 头**转给 reader（reader 会逐个验签）。
        _raw_cookie = request.headers.get("cookie", "")
        # 评审 H-3：host-only 是浏览器边界，服务端把整串 Cookie 转给兄弟应用
        # 等于把可写凭据送出 deck 主机。转发前统一剥离 deck_*。
        _upstream_cookie = net.strip_deck_cookies(_raw_cookie)
        # ⚠️ 别用子串判断：deck_session= 里也含 "session="，会误判成"有 CW 会话"，
        # 于是服务端代登永远不触发（这个 bug 让我们白折腾了三轮）。
        import re as _re2
        has_cw = bool(_re2.search(r"(?:^|;\s*)session=", _upstream_cookie))
        # 只在「页面导航」时做 SSO：API 请求即使签了会话也来不及被本次 handler 读到，
        # 浏览器先加载页面拿到 cookie 后，后续 /api/* 自然就带上了。
        # ② deck 已登录，但浏览器没有 CW 会话 —— 或者**有一个但已经失效**
        #    （CW 换 secret / 会话过期 / cookie 被写坏）。失效那种最坑：
        #    只要叫 session 的 cookie 在，就直接跳过代登，于是永远登不进去。
        #    所以先让 reader 验一次，验不过就当没有。
        if has_deck and has_cw and not path.startswith("/api/"):
            import httpx
            _u = (settings.reader_url or "").rstrip("/") + "/reader/api/home"
            _owner = ""
            try:
                async with http.make_client(settings, timeout=httpx.Timeout(1.2, connect=0.6),
                                       follow_redirects=False) as client:
                    _r = await client.get(_u, headers={"cookie": _upstream_cookie, "accept": "application/json"})
                _d = _r.json() if _r.status_code == 200 else {}
                has_cw = bool(_d.get("authenticated"))
                _owner = str((_d.get("user") or {}).get("name") or "")
            except Exception as exc:  # noqa: BLE001 - 验不了就当有，别乱覆盖
                log.warning("[deck] reader 会话校验失败：%s", type(exc).__name__)
                has_cw = True

            # ⚠️ 安全级：**会话有效 ≠ 是这个人在用**。浏览器里可能残留上一个用户
            # 的 CW 会话（同一台设备换人登录时必然发生）。以前只验「有效」，
            # 于是 ghost 顶着 tinyseven 的身份进书库，还能看到「上传书籍/管理权限」
            # （2026-11-03 用户截图报的越权）。这里必须核对「这个会话属于谁」，
            # 对不上就当作没有 → 走下面的代登分支重种成本人的。
            if has_cw and _owner:
                # 用验签后的身份比较，不再用未验签的 session_uid。
                _deck_name = str((_deck_user or {}).get("name") or "")
                if _deck_name and _owner.strip().lower() != _deck_name.strip().lower():
                    log.warning("[deck] CW 会话属于 %s，与 deck 当前用户 %s 不一致：作废并重种"
                          % (_owner, _deck_name))
                    has_cw = False

        if has_deck and not has_cw and not path.startswith("/api/"):
            try:
                _uid = str((_deck_user or {}).get("id") or "")
                if _uid:
                    _cw = await _cw_silent_login(_uid)
                    if _cw:
                        _resp = await call_next(request)
                        # 旧会话可能以两条同名 cookie 存在（历史 host-only + 现在的父域）。
                        # 只 set 不删的话，浏览器会带着两份，reader 逐个验签时
                        # 可能选中**别人那份**——串号就是这么回来的。
                        _resp.delete_cookie("session", path="/")
                        _resp.delete_cookie("session", path="/",
                                            domain=net.sso_cookie_domain(request))
                        # 父域 cookie 只在真域名下种得下：http://<ip>:9100 上浏览器会
                        # 直接拒收 Domain=tinyseven.cc（IP 不是该域的后缀），
                        # 于是「用 IP 打开」永远登不进 CW、我的阅读永远空态。
                        # IP 入口改种 host-only——cookie 不区分端口，
                        # IP 入口与 CW 端口共享同一份 host-only cookie，SSO 照样成立。
                        _host = (request.headers.get("host") or "").split(":")[0].lower()
                        _domain = None if _host.replace(".", "").isdigit() else "tinyseven.cc"
                        _resp.set_cookie(
                            "session", _cw, max_age=30 * 24 * 3600, path="/",
                            domain=_domain, httponly=True, samesite="lax",
                            secure=net.is_https(request.scope))
                        return _resp
            except Exception as _e:  # noqa: BLE001 - 代登失败就走原逻辑
                log.warning("[deck] 静默登录异常: %s: %s" % (type(_e).__name__, _e))

        if ((not has_deck) and has_cw and not path.startswith("/api/")
                and path not in ("/login", "/sso")):
            import httpx
            url = (settings.reader_url or "").rstrip("/") + "/reader/api/home"
            who = None
            try:
                async with http.make_client(settings, timeout=httpx.Timeout(1.2, connect=0.6),
                                       follow_redirects=False) as client:
                    r = await client.get(url, headers={
                        "cookie": _upstream_cookie,
                        "accept": "application/json"})
                if r.status_code == 200:
                    data = r.json()
                    if data.get("authenticated"):
                        who = data.get("user") or {}
            except Exception as exc:  # noqa: BLE001 - SSO 失败就当没登录，走原逻辑
                log.warning("[deck] SSO 反查失败：%s", type(exc).__name__)
                who = None
            if who and who.get("name"):
                name = str(who["name"])
                role = "admin" if who.get("role") == "admin" else "member"
                # 先按「应用绑定」反查（用户自己绑的，最准），再退回同名账号
                user = None
                try:
                    bound_uid = vault.find_user_by_svc_username("calibre", name)
                    if bound_uid:
                        user = users.find_user_by_id(bound_uid)
                except Exception as exc:  # noqa: BLE001 - 绑定表坏了就用同名兜底
                    log.warning("[deck] 绑定表反查失败：%s", type(exc).__name__)
                    user = None
                if user is None:
                    user = users.find_user(name)
                if user is None:
                    try:
                        user = users.add_user(name, secrets.token_urlsafe(24), role=role)
                    except Exception as exc:  # noqa: BLE001
                        log.warning("[deck] SSO 建号失败：%s", type(exc).__name__)
                        user = None
                if user is not None:
                    sess = users.make_session(user["id"], users.session_epoch(user))
                    sso = users.make_sso_session(
                        user["id"], users.session_epoch(user), settings.sso_ttl
                    )
                    response = await call_next(request)
                    issue_session_cookies(response, request, sess, sso)
                    return response
    except Exception:  # noqa: BLE001 - 中间件绝不能把请求搞挂
        log.warning("calibre sso middleware failed", exc_info=True)
    return await call_next(request)
