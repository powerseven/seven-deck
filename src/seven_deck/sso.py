"""一站式登录：一张表说清「每个应用怎么登录、怎么注入、落到哪」。

这个模块是**唯一样板**：加一个新应用的免登录，只需要

1. 在 `adapters/<应用>.py` 写两个函数：`authenticate`（服务端代登录）与
   `check`（验会话还活着吗）；
2. 在下面的 `APPS` 里加一条，写清注入方式与落点白名单。

其余（票据、凭据库、绑定接口、帮手页、绑定面板、卡片识别、分流前置）全部
从这里读——页面与配置不再为每个应用各写一套。

三种注入方式（`kind`）：

- ``localstorage``：服务端代登录拿到令牌 → 帮手页把它写进该域的 localStorage；
- ``cookie``：同上，只是写的是 cookie（HttpOnly 的也能写：服务端只看值）；
- ``browser_login``：这个应用的会话**绑在客户端**（IP/UA），服务端换的会话给
  浏览器用不了 → 让浏览器自己在本域登录一次（账号密码只在这一跳里出现一次）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AppSpec:
    """一个应用的免登录配方。"""

    key: str
    label: str
    #: 识别用的主机名片段（前端按这个把链接认成哪个应用）
    host: str
    #: 公网基址（票据的域名绑定、帮手页的落点域）
    public_url: str
    #: 内网基址（服务端代登录走这里）
    internal_url: str
    #: 注入方式：localstorage / cookie / browser_login
    kind: str
    #: 落点白名单前缀（票据只许落回它自己的应用）
    then_prefix: str
    #: 没指定落点时的默认
    default_then: str
    #: 帮手页注入的 JS 模板（localstorage/cookie 用）。可用占位：
    #: {token} {username} {password} {server_id} {user_id} {extra}
    inject: str = ""
    #: browser_login 用的 JS（自己登录；可用 {username} {password} {then}）
    login_js: str = ""
    #: 服务端代登录：``模块名:函数名``（空 = 这个应用只能 browser_login）
    auth: str = ""
    #: 验会话：``模块名:函数名``
    check: str = ""
    #: cookie 型注入用的 cookie 名
    cookie_name: str = ""
    #: browser_login（DSM 系）用的 SYNO 会话名
    session: str = ""
    #: 落点白名单要不要额外放行应用根（"/"）
    allow_root: bool = True
    #: 播种用的 .env 键（账号、口令）
    seed_env: tuple[str, str] = field(default_factory=tuple)


def _abs_inject() -> str:
    return "try{localStorage.setItem('token',{token})}catch(e){}"


def _emby_inject() -> str:
    """Emby 的形状来自官方 apiclient credentials.js（StorageKey=servercredentials3）。"""
    return (
        "(function(){var k='servercredentials3',sid={server_id};"
        "var c={};try{c=JSON.parse(localStorage.getItem(k)||'{}')}catch(e){}"
        "c.Servers=Array.isArray(c.Servers)?c.Servers:[];var e=null;"
        "for(var i=0;i<c.Servers.length;i++){if(String(c.Servers[i].Id||'').toLowerCase()"
        "===String(sid).toLowerCase()){e=c.Servers[i];break}}"
        "var now=Date.now();if(!e){e={Id:sid,DateLastAccessed:now};c.Servers.push(e)}"
        "e.Id=sid;e.UserId={user_id};e.AccessToken={token};"
        "e.DateLastAccessed=now;e.ManualAddress=location.origin;e.ConnectionMode=1;"
        "try{localStorage.setItem(k,JSON.stringify(c))}catch(e){}})()"
    )


def _moviepilot_inject() -> str:
    """MoviePilot：令牌在 localStorage['auth']，档案在 localStorage['user']。

    档案也得写——只写令牌的话，界面会按「没档案」渲染（看着像普通用户）。
    """
    return (
        "try{localStorage.setItem('auth',JSON.stringify({token:{token},"
        "remember:true,originalPath:null}));"
        "localStorage.setItem('user',JSON.stringify({superUser:{super_user},"
        "userID:{user_id},userName:{username},avatar:{avatar},level:{level},"
        "permissions:{permissions}}))}catch(e){}"
    )


def _lucky_inject() -> str:
    """Lucky 的 storage 是个包装：localStorage['lucky'] 里放 token 字段。"""
    return (
        "try{var k='lucky',o={};try{o=JSON.parse(localStorage.getItem(k)||'{}')}catch(e){}"
        "o.token={token};localStorage.setItem(k,JSON.stringify(o))}catch(e){}"
    )


def _stirling_inject() -> str:
    return "try{localStorage.setItem('stirling_jwt',{token})}catch(e){}"


def _qb_cookie_inject() -> str:
    """qBittorrent 的会话是 SID cookie（服务端登录时发的，HttpOnly 也照样能用）。"""
    return "try{document.cookie='SID='+{token}+'; path=/'}catch(e){}"


def _calibre_login_js() -> str:
    """Calibre-Web：会话绑 IP+UA，必须让浏览器自己在本域登一次。"""
    return (
        "var c={username:{username},password:{password}};"
        "fetch('/login',{credentials:'same-origin'}).then(function(r){return r.text()})"
        ".then(function(h){"
        "var m=h.match(/name=\\\"csrf_token\\\"[^>]*value=\\\"([^\\\"]+)\\\"/)"
        "||h.match(/value=\\\"([^\\\"]+)\\\"[^>]*name=\\\"csrf_token\\\"/);"
        "var t=m?m[1]:'';"
        "return fetch('/login',{method:'POST',credentials:'same-origin',"
        "headers:{'Content-Type':'application/x-www-form-urlencoded'},"
        "body:'username='+encodeURIComponent(c.username)+'&password='+encodeURIComponent(c.password)"
        "+'&csrf_token='+encodeURIComponent(t)+'&next='+encodeURIComponent({then}))});"
        "}).then(function(){location.replace({then})}).catch(function(){location.replace('/login')})"
    )


def _dsm_login_js() -> str:
    """DSM 系（File Station 等）：用 API 登录并让浏览器自己收 cookie（format=cookie）。"""
    return (
        "var c={username:{username},password:{password}};"
        "fetch('/webapi/entry.cgi?api=SYNO.API.Auth&version=7&method=login'"
        "+'&account='+encodeURIComponent(c.username)"
        "+'&passwd='+encodeURIComponent(c.password)"
        "+'&session='+encodeURIComponent({session})+'&format=cookie'"
        ",{credentials:'same-origin'})"
        ".then(function(r){return r.json()})"
        ".then(function(j){if(j&&j.success){location.replace({then})}else{location.replace('/')}})"
        ".catch(function(){location.replace('/')})"
    )


def _dockge_login_js() -> str:
    """Dockge：登录走 socket.io。

    实测（服务端源码 backend/socket-handlers/main-socket-handler.ts）：
    socket.on("login", async (data, callback) —— **第一个参数是对象**
    {username, password, token}（不能按位置发），成功回调 {ok, token}；
    JWT 存进 storage()（键 "token"，remember 决定 local 还是 session，两个都写）。
    """
    return (
        "var s=document.createElement('script');s.src='/socket.io/socket.io.js';"
        "s.onload=function(){try{"
        "var sock=io({path:'/socket.io/'});"
        "sock.on('connect',function(){"
        "sock.emit('login',{username:{username},password:{password},token:''},function(res){"
        "if(res&&res.ok){try{localStorage.setItem('token',res.token);"
        "sessionStorage.setItem('token',res.token)}catch(e){}location.replace({then})}else{"
        "location.replace('/login')}})});"
        "sock.on('connect_error',function(){location.replace('/login')});"
        "}catch(e){location.replace('/login')}};"
        "s.onerror=function(){location.replace('/login')};"
        "document.head.appendChild(s);"
    )


def _octop_inject() -> str:
    """Octop：登录回 {access_token}，前端存 localStorage["auth_token"]，
    后续请求带 X-Octop-Access-Token 头。"""
    return "try{localStorage.setItem('auth_token',{token})}catch(e){}"


def _weknora_inject() -> str:
    """WeKnora：登录回 {token, refresh_token, user}；前端存
    localStorage["weknora_token"]（刷新令牌有就一起写）。"""
    return (
        "try{localStorage.setItem('weknora_token',{token});"
        "if({refresh})localStorage.setItem('weknora_refresh_token',{refresh})}catch(e){}"
    )


def _hermes_inject() -> str:
    """Hermes：登录回 {token, userId, theme}；前端存
    localStorage["hermes_api_key"]，后续请求 Authorization: Bearer。"""
    return "try{localStorage.setItem('hermes_api_key',{token})}catch(e){}"


def _kavita_inject() -> str:
    """Kavita：前端把**整个 User 对象**存 localStorage["kavita-user"]。

    {extra} 是登录响应剥掉 token/refreshToken/authKeys 后的那包（id、roles、
    preferences …，来自 adapters/kavita.py）；token/refreshToken 用占位符现写，
    保证重登/换令牌后注入的永远是最新的一对，不会和 extra 里的旧值打架。
    kavita-lastlogin 是它的「上次登录名」（前端登录页预填用）。
    """
    return (
        "try{var u={};try{u=JSON.parse({extra})}catch(e){}"
        "u.id=u.id||{user_id};u.username={username};"
        "u.token={token};u.refreshToken={refresh};u.roles=u.roles||['Login'];"
        "localStorage.setItem('kavita-user',JSON.stringify(u));"
        "localStorage.setItem('kavita-lastlogin',{username})}catch(e){}"
    )


#: 所有支持免登录的应用。顺序 = 绑定面板里的顺序。
APPS: tuple[AppSpec, ...] = (
    AppSpec(
        key="emby", label="Emby", host="emby",
        public_url="https://emby.tinyseven.cc:7777", internal_url="http://192.168.31.231:8396",
        kind="localstorage", then_prefix="/web", default_then="/web/index.html",
        inject=_emby_inject(), auth="emby:authenticate", check="emby:check_token",
    ),
    AppSpec(
        key="abs", label="Audiobookshelf", host="audiobook",
        public_url="https://audiobook.tinyseven.cc:7777", internal_url="http://192.168.31.231:13378",
        kind="localstorage", then_prefix="/audiobookshelf", default_then="/audiobookshelf/",
        inject=_abs_inject(), auth="abs:authenticate", check="abs:check_token",
    ),
    AppSpec(
        key="calibre", label="Calibre-Web", host="book",
        public_url="https://book.tinyseven.cc:7777", internal_url="http://192.168.31.231:8083",
        kind="browser_login", then_prefix="/book", default_then="/",
        login_js=_calibre_login_js(), auth="calibre:authenticate", check="calibre:check_session",
    ),
    AppSpec(
        key="moviepilot", label="MoviePilot", host="mp.",
        public_url="https://mp.tinyseven.cc:7777", internal_url="http://192.168.31.231:3000",
        kind="localstorage", then_prefix="/#", default_then="/#/dashboard",
        inject=_moviepilot_inject(), auth="moviepilot:authenticate", check="moviepilot:check_token",
    ),
    AppSpec(
        key="qbittorrent", label="qBittorrent", host="qb.",
        public_url="https://qb.tinyseven.cc:7777", internal_url="http://192.168.31.231:8085",
        kind="cookie", then_prefix="/", default_then="/",
        inject=_qb_cookie_inject(), cookie_name="SID",
        auth="qbittorrent:authenticate", check="qbittorrent:check_session",
    ),
    AppSpec(
        key="stirling", label="Stirling PDF", host="pdf.",
        public_url="https://pdf.tinyseven.cc:7777", internal_url="http://192.168.31.231:9075",
        kind="localstorage", then_prefix="/", default_then="/",
        inject=_stirling_inject(), auth="stirling:authenticate", check="stirling:check_token",
    ),
    AppSpec(
        key="lucky", label="Lucky", host="lucky",
        public_url="https://lucky.tinyseven.cc:7777", internal_url="http://192.168.31.231:16601",
        kind="localstorage", then_prefix="/", default_then="/",
        inject=_lucky_inject(), auth="lucky:authenticate", check="lucky:check_token",
    ),
    AppSpec(
        key="filestation", label="File Station", host="file.",
        public_url="https://file.tinyseven.cc:7777", internal_url="http://192.168.31.231:7071",
        kind="browser_login", then_prefix="/", default_then="/",
        login_js=_dsm_login_js(), auth="dsm:authenticate", check="dsm:check_session",
    ),
    AppSpec(
        key="photos", label="Synology Photos", host="photo.",
        public_url="https://photo.tinyseven.cc:7777", internal_url="http://192.168.31.231:7076",
        kind="browser_login", then_prefix="/", default_then="/",
        login_js=_dsm_login_js(), auth="dsm:authenticate", check="dsm:check_session",
        session="Photos",
    ),
    AppSpec(
        key="drive", label="Synology Drive", host="drive.",
        public_url="https://drive.tinyseven.cc:7777", internal_url="http://192.168.31.231:7072",
        kind="browser_login", then_prefix="/", default_then="/",
        login_js=_dsm_login_js(), auth="dsm:authenticate", check="dsm:check_session",
        session="SynologyDrive",
    ),
    AppSpec(
        key="dockge", label="Dockge", host="docker.",
        public_url="https://docker.tinyseven.cc:7777", internal_url="http://192.168.31.231:8765",
        kind="browser_login", then_prefix="/", default_then="/",
        login_js=_dockge_login_js(), auth="dockge:authenticate", check="dockge:check_token",
    ),
    AppSpec(
        key="octop", label="Octop", host="octop.",
        public_url="https://octop.tinyseven.cc:7777", internal_url="http://192.168.31.231:8088",
        kind="localstorage", then_prefix="/", default_then="/",
        inject=_octop_inject(), auth="octop:authenticate", check="octop:check_token",
    ),
    AppSpec(
        key="weknora", label="WeKnora", host="weknora.",
        public_url="https://weknora.tinyseven.cc:7777", internal_url="http://192.168.31.231:18800",
        kind="localstorage", then_prefix="/", default_then="/",
        inject=_weknora_inject(), auth="weknora:authenticate", check="weknora:check_token",
    ),
    AppSpec(
        key="hermes", label="Hermes", host="hermes.",
        public_url="https://hermes.tinyseven.cc:7777", internal_url="http://192.168.31.231:6060",
        kind="localstorage", then_prefix="/hermes/", default_then="/hermes/chat",
        inject=_hermes_inject(), auth="hermes:authenticate", check="hermes:check_token",
    ),
    AppSpec(
        key="kavita", label="Kavita", host="read.",
        public_url="https://read.tinyseven.cc:7777", internal_url="http://192.168.31.231:5100",
        kind="localstorage", then_prefix="/", default_then="/",
        inject=_kavita_inject(), auth="kavita:authenticate", check="kavita:check_token",
    ),
)

BY_KEY: dict[str, AppSpec] = {a.key: a for a in APPS}
KEYS: tuple[str, ...] = tuple(a.key for a in APPS)


def get(key: str) -> AppSpec | None:
    return BY_KEY.get((key or "").lower())


def render(template: str, values: dict[str, Any]) -> str:
    """把模板里的 {占位符} 换掉。

    **不用 str.format**：模板里全是 JS，花括号会被 format 当成字段名。
    这里只认我们那几个占位符（token/username/…），其余原样留着。
    """
    out = template
    for key, val in values.items():
        out = out.replace("{" + key + "}", val if isinstance(val, str) else str(val))
    return out


def resolve(ref: str) -> Any:
    """把 "模块:函数" 变成真的函数（模块按需导入，避免循环）。"""
    if not ref:
        return None
    mod_name, _, fn_name = ref.partition(":")
    from importlib import import_module

    mod = import_module(f".adapters.{mod_name}", package=__package__)
    return getattr(mod, fn_name)


async def call_check(fn: Any, st: Any, token: str, user_id: str = "") -> bool:
    """调各家的「验会话」函数——有的收 user_id，有的不收，按签名自适应。"""
    if fn is None:
        return True
    import inspect

    try:
        params = list(inspect.signature(fn).parameters)
        if len(params) >= 3:
            return await fn(st, token, user_id)
    except (TypeError, ValueError):  # pragma: no cover - 签名字面拿不到就按两参来
        pass
    return await fn(st, token)


def public_view() -> list[dict[str, Any]]:
    """给页面的清单：key、名字、主机名片段——页面据此渲染绑定行与识别卡片。"""
    return [
        {"key": a.key, "label": a.label, "host": a.host, "kind": a.kind}
        for a in APPS
    ]
