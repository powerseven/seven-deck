# ruff: noqa: F401
"""API 依赖：当前用户、权限、令牌、复合门与响应模型（decisions/0087）。

这里只做 HTTP 边界适配；业务读写一律经 `services/`。router 依赖本模块的
显式导出，不依赖 `create_app()` 的闭包变量；`app.state` 缺失时回退全局
settings，保证 router 可以单独挂载。
"""

from __future__ import annotations

import json
import logging
import secrets
from html import escape as html_escape

from fastapi import APIRouter, Body, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Receive, Scope, Send

from ..core import errors
from ..core.config import ROOT, settings
from ..core.db import DatabaseError
from ..core.security import request_id_of
from ..schemas.admin import (
    AccountModel,
    AccountResponse,
    AdminLinkListResponse,
    AdminUserListResponse,
    FamilyDeleteResponse,
    FamilyProvisionResponse,
    BindingListResponse,
    BindingModel,
    ServiceUserModel,
    ServiceUsersResponse,
    SSOAppModel,
    SSOAppsResponse,
    UserListResponse,
    UserResponse,
)
from ..schemas.bookshelf import (
    BookshelfAdd,
    BookshelfItemModel,
    BookshelfItemResponse,
    BookshelfListResponse,
    CandidateListResponse,
    CandidateModel,
    ReadingRecordItemModel,
    ReadingRecordListResponse,
    ReadingRecordResponse,
    ReadingRecordUpsert,
    RecordStateModel,
)
from ..schemas.auth import (
    AdminPasswordReset,
    ExtUpdate,
    FamilyProvisionRequest,
    HandoffRequest,
    LinkCreate,
    LinkUpdate,
    LoginRequest,
    ModuleUpdate,
    PasswordChangeRequest,
    RoleUpdate,
    SwitchRequest,
    TokenCreate,
    UserCreate,
    UserPatch,
    VisibilityUpdate,
)
from ..schemas.common import (
    ErrorBody,
    ErrorEnvelope,
    JsonObject,
    MyLinkModel,
    OkResponse,
    ResponseModel,
    UserModel,
    VisibilityModel,
)
from ..schemas.deck import (
    AgentChatRequest,
    AgentChatResponse,
    AgentModel,
    AgentStreamEvent,
    AskConfirmRequest,
    AskConfirmResponse,
    AskRequest,
    AskResponse,
    BriefModel,
    DeckResponse,
    LibraryItemModel,
    LibraryResponse,
    MeResponse,
    MetaModel,
    NotificationsResponse,
    NowItemModel,
    NowResponse,
    ReadingResponse,
    ResumeCardModel,
    ServiceCardModel,
    ServicesResponse,
    SessionItemModel,
    SessionsResponse,
    SourceStatusModel,
    SummaryModel,
    SummaryRequest,
    SummaryResponse,
    TeamCurrentModel,
    TeamDecisionModel,
    TeamFeedResponse,
    TokenCreateResponse,
    TokenItemModel,
    TokenListResponse,
    WhoamiResponse,
)
from ..schemas.health import (
    BootstrapStatusResponse,
    HealthDBModel,
    HealthResponse,
    HealthServicesResponse,
    ServiceHealthResponse,
    SSOHealthResponse,
    SSOHealthStep,
    VersionResponse,
)
from ..schemas.media import (
    AnnotationItem,
    AnnotationModel,
    AnnotationsReplace,
    AnnotationsResponse,
    AnnotationSaveResponse,
    BookmarkCreate,
    BookmarkItem,
    BookmarkListResponse,
    BookmarkResponse,
    BookmarkUpdate,
    MyPasswordResponse,
    PlayItemModel,
    PlayerHistoryCreate,
    PlayerHistoryResponse,
    PlayerHistorySaveResponse,
    PlayerLyricsResponse,
    PlayerPositionUpdate,
    PlayerProgressResponse,
    PlayerProgressUpdate,
    PlayerResolveResponse,
    PlayerResumeResponse,
    PlayerSpotSaveResponse,
    PlayerTrackModel,
    PlayPositionResponse,
)
from ..schemas.music import (
    EmbyUserModel,
    MusicAlbumListResponse,
    MusicAlbumModel,
    MusicAlbumResponse,
    MusicArtistListResponse,
    MusicFavoritesResponse,
    MusicPlaylistListResponse,
    MusicSearchResponse,
    MusicContextResponse,
    MusicFavoriteResponse,
    MusicFavoriteUpdate,
    MusicItemsResponse,
    MusicPlaylistResponse,
    MusicTrackModel,
)
from ..schemas.pages import (
    PageItemModel,
    PageListResponse,
    PagePublish,
    PublishResponse,
    PublishTokenCreate,
    PageDeleteResponse,
    PageRestoreResponse,
    PublishTokenCreateResponse,
    PublishTokenListResponse,
    PublishTokenModel,
    PublishTokenRevokeResponse,
)
from ..schemas.sso import BindingCreate as SSOBindingCreate
from ..schemas.sso import BindResponse, BindStatusResponse, HandoffResponse
from ..services import accounts, admin as admin_svc, agents as agents_svc
from ..services import annotations as annotations_svc, audit as audit_svc
from ..services import bindcheck as bindcheck_svc, book as book_svc
from ..services import bookshelf as bookshelf_svc
from ..services import bookmarks as bookmarks_svc, catalog as catalog_svc, deck as deck_svc
from ..services import family as family_svc, favorites as favorites_svc
from ..services import handoff as handoff_svc, health as health_svc, http as http_svc
from ..services import inprogress as inprogress_svc, login_limit as login_limit_svc
from ..services import media as media_svc, music as music_svc, net as net_svc
from ..services import pages as pages_svc, player as player_svc, playlists
from ..services import plays as plays_svc, publish_tokens as publish_tokens_svc
from ..services import registry as registry_svc, sso as sso_svc
from ..services import sso_apps as sso_apps_svc, summaries as summaries_svc
from ..services import vault as vault_svc, watcher as watcher_svc

log = logging.getLogger(__name__)
BindingCreate = SSOBindingCreate


async def read_model(request: Request, model: type):
    """在 handler 的鉴权/顺序门之后解析请求体。

    只把「类型不兼容」判 422；缺字段用模型默认值，让 handler 返回原来的
    400/401/403/404。这样避免校验先于鉴权导致状态码漂移。
    """
    try:
        data = await request.json()
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise errors.ApiError(
            400, errors.ErrorCode.BAD_REQUEST, "JSON 解析失败"
        ) from exc
    except ValueError as exc:
        # Python 3.11+ 在 json.loads 内把超长整数字面量转 int 时会抛 ValueError
        # （不是 JSONDecodeError）。这是解析层输入错误，必须是 400，不能 500。
        raise errors.ApiError(
            400, errors.ErrorCode.BAD_REQUEST, "JSON 解析失败"
        ) from exc
    except RecursionError as exc:
        # 深层嵌套 JSON（如 2 万层数组）在 json.loads 里抛 RecursionError；
        # 它既不是 JSONDecodeError 也不是 ValueError。解析层输入错误统一 400。
        raise errors.ApiError(
            400, errors.ErrorCode.BAD_REQUEST, "JSON 解析失败"
        ) from exc
    if not isinstance(data, dict):
        raise errors.ApiError(400, errors.ErrorCode.BAD_REQUEST, "请求体必须是 JSON 对象")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise errors.ApiError(422, errors.ErrorCode.VALIDATION_ERROR, "请求参数类型不正确") from exc


def get_settings(request: Request):
    return getattr(request.app.state, "settings", settings)


def get_mcp_token(request: Request) -> str:
    state = getattr(request.app, "state", None)
    token = getattr(state, "mcp_token", None) if state is not None else None
    return str(token if token is not None else settings.mcp_token)


def get_http_factory(request: Request):
    state = getattr(request.app, "state", None)
    return getattr(state, "http_client_factory", None) if state is not None else None


def get_calibre_sessions(request: Request):
    state = getattr(request.app, "state", None)
    cache = getattr(state, "calibre_sessions", None) if state is not None else None
    if cache is None:
        cache = {}
        if state is not None:
            state.calibre_sessions = cache
    return cache


def current_user(request: Request) -> dict | None:
    """Cookie 优先；没有就试个人令牌。DB 故障原样上抛，交给 503 handler。"""
    try:
        user = accounts.from_request(dict(request.cookies))
        if user:
            return user
    except DatabaseError:
        raise
    except Exception:  # noqa: BLE001 - 会话坏掉就当没登录
        log.warning("session parse failed", exc_info=True)
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer":
        try:
            return accounts.token_user(value.strip())
        except DatabaseError:
            raise
        except Exception:  # noqa: BLE001 - 令牌坏了也不该 500
            log.warning("token parse failed", exc_info=True)
            return None
    return None


def denied_user() -> JSONResponse:
    return JSONResponse(
        {"error": "unauthorized", "hint": "先登录（/login）"}, status_code=401
    )


def denied_bind() -> JSONResponse:
    return JSONResponse(
        {
            "error": "unauthorized",
            "hint": "deck 的登录态没了：刷新页面重新登录，再来绑定（这不是应用账号的问题）",
        },
        status_code=401,
    )


def check_token(request: Request) -> JSONResponse | None:
    token = get_mcp_token(request)
    if not token:
        return JSONResponse({"error": "ask_disabled"}, status_code=404)
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not secrets.compare_digest(value.strip(), token):
        return JSONResponse(
            {"error": "unauthorized", "hint": "需要登录或 MCP_TOKEN"},
            status_code=401,
            headers={"WWW-Authenticate": 'Bearer realm="seven-deck"'},
        )
    return None


def who(request: Request) -> str | None:
    user = current_user(request)
    if user is not None:
        return str(user.get("id") or user.get("name") or "anon")
    if check_token(request) is None:
        return "token"
    return None


def require_admin(request: Request):
    user = current_user(request)
    if user is None:
        return None, denied_user()
    if (user.get("role") or "member") != "admin":
        return None, JSONResponse({"ok": False, "error": "需要管理员权限"}, status_code=403)
    return user, None


def admin_user(request: Request):
    """管理员校验：是管理员返回用户 dict，否则返回 401/403 响应。"""
    user = current_user(request)
    if user is None:
        return denied_user()
    if user.get("role") != "admin":
        return JSONResponse(
            {"error": "forbidden", "hint": "只有管理员能做这件事"}, status_code=403
        )
    return user


def need_admin(request: Request):
    user = current_user(request)
    if user is None:
        return JSONResponse({"ok": False, "error": "未登录"}, status_code=401)
    if (user.get("role") or "") != "admin":
        return JSONResponse({"ok": False, "error": "仅管理员"}, status_code=403)
    return None


def token_admin(request: Request):
    user = current_user(request)
    if user is None and not check_token(request):
        user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
    return user


def find_uid(uid: str):
    return admin_svc.find_uid(uid)


def find_by_id_or_name(uid: str):
    return admin_svc.find_by_id_or_name(uid)


def bind_error(exc: Exception) -> JSONResponse:
    status, payload = accounts.bind_error(exc)
    return JSONResponse(payload, status_code=status)


def visible_services(svcs, user):
    return deck_svc.visible_services(svcs, user)


def bookmark_view(uid: str) -> list[dict]:
    return media_svc.bookmark_view(uid)


def music_emby_uid(user: dict) -> str:
    return music_svc.music_emby_uid(user)


def music_effective_uid(user: dict) -> str:
    return music_svc.music_effective_uid(user)


async def annotation_user(request: Request, user: dict | None = None) -> tuple[str | None, str]:
    return await media_svc.annotation_user(request, user)


async def publish_body(request: Request) -> tuple[dict | None, JSONResponse | None]:
    """收发布请求：JSON 或 multipart（file/html 字段）。"""
    ctype = (request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            raw = await request.json()
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError):
            return None, JSONResponse(
                {"error": "bad_request", "hint": "JSON 解析失败"}, status_code=400)
        if not isinstance(raw, dict):
            return None, JSONResponse(
                {"error": "bad_request", "hint": "请求体必须是 JSON 对象"}, status_code=400)
        try:
            model = PagePublish.model_validate(raw)
        except ValidationError:
            raise errors.ApiError(422, errors.ErrorCode.VALIDATION_ERROR, "请求参数类型不正确")
        return model.model_dump(), None
    if "multipart/form-data" in ctype or "application/x-www-form-urlencoded" in ctype:
        form = await request.form()
        return await pages_svc.publish_body_form(form), None
    return None, JSONResponse(
        {"error": "unsupported_media_type",
         "hint": "用 application/json，或 multipart/form-data（字段 file 或 html）"},
        status_code=415)


def require_openapi_access(request: Request) -> None:
    """OpenAPI 登录门：可写 deck_session 或合法 MCP Bearer。"""
    cookie = request.cookies.get(accounts.COOKIE_NAME, "")
    claims = accounts.read_session_claims(cookie)
    user = accounts.from_request(dict(request.cookies))
    writable = bool(
        user
        and claims
        and not claims.legacy
        and claims.aud == "session"
        and claims.uid == user.get("id")
        and claims.epoch == accounts.session_epoch(user)
    )
    if writable:
        return
    if check_token(request) is None:
        return
    raise errors.ApiError(401, errors.ErrorCode.UNAUTHORIZED, "先登录（/login）")


_GO_CSS = (
    "background:var(--bg,#141414);color:var(--tx,#eee);font:14px/1.6 system-ui,"
    "sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;padding:24px;"
    "text-align:center"
)


def go_page(text: str, link: bool = True, redirect: str = "", secs: int = 2) -> HTMLResponse:
    back = ('<p><a href="/" style="color:var(--acc,#7cc4ff);text-decoration:none">← 回首页</a></p>'
            if link else "")
    jump = ""
    if redirect:
        esc = html_escape(redirect, quote=True)
        jump = (
            f'<meta http-equiv="refresh" content="{secs};url={esc}">'
            f'<p style="margin-top:12px"><a href="{esc}" style="color:#7cc4ff;text-decoration:none">'
            f'没反应？点这里继续 →</a></p>'
        )
    return HTMLResponse(
        f'<!doctype html><meta charset="utf-8">{jump}<body style="{_GO_CSS}"><div>{text}{back}</div></body>',
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
    )


def helper_html(svc: str, then: str, cred: dict) -> str:
    """把「这个人」的会话写进这个域，然后跳进应用。"""
    js = json.dumps
    spec = sso_apps_svc.get(svc)
    if spec is None:
        return "<!doctype html><meta charset=utf-8><body>不认识这个应用。</body>"
    if spec.kind == "browser_login":
        body_js = sso_apps_svc.render(spec.login_js, {
            "username": js(cred.get("username") or ""),
            "password": js(cred.get("password") or ""),
            "then": js(then),
            "session": js(spec.session or "FileStation"),
        })
        nav = ("setTimeout(function(){try{location.replace(then)}catch(e){}},2500)")
    else:
        values = {
            "token": js(cred.get("token") or ""),
            "username": js(cred.get("username") or ""),
            "password": js(cred.get("password") or ""),
            "server_id": js(cred.get("server_id") or ""),
            "user_id": js(cred.get("token_user_id") or ""),
            "avatar": js(cred.get("avatar") or ""),
            "level": js(cred.get("level") or 2),
            "super_user": js(bool(cred.get("super_user"))),
            "permissions": js(cred.get("permissions") or {}),
            "refresh": js(cred.get("refresh") or ""),
            "extra": js(cred.get("extra") or "{}"),
        }
        body_js = sso_apps_svc.render(spec.inject, values)
        nav = "try{location.replace(then)}catch(e){location.replace('/')}"
    esc_then = html_escape(then)
    fallback_link = (
        '<p style="margin-top:14px"><a href="' + esc_then +
        '" style="color:#7cc4ff;text-decoration:none">没反应？点这里直接进入 →</a></p>'
    )
    meta_refresh = '<meta http-equiv="refresh" content="3;url=' + esc_then + '">'
    redirect_js = (
        ";try{" + nav + "}catch(e){try{location.href=then}catch(e2){}}"
        if nav else ""
    )
    return (
        '<!doctype html><meta charset="utf-8"><title>跳转中…</title>'
        + meta_refresh
        + '<pre style="font:13px system-ui;color:#888;margin:24px">正在用你绑定的账号登录…'
        + '失败也会在 3 秒内自动跳到登录页</pre>'
        + fallback_link
        + "<script>(function(){var then=" + js(then) + ";"
        + "try{" + body_js + "}catch(e){}"
        + redirect_js
        + "})();</script>"
    )


# 兼容旧闭包名，router 代码保持逐段移植。
_current_user = current_user
_denied_user = denied_user
_denied_bind = denied_bind
_check_token = check_token
_who = who
_require_admin = require_admin
_need_admin = need_admin
_token_admin = token_admin
_find_uid = find_uid
_find_by_id_or_name = find_by_id_or_name
_bind_error = bind_error
_bind_user_svc = accounts.bind_user
_bindings_snapshot = accounts.bindings_snapshot
_visible_services = visible_services
_admin = admin_user
_publish_body = publish_body
_annotation_user = annotation_user
_calibre_who = media_svc.calibre_who
_calibre_ok = media_svc.calibre_ok
_bm_view = bookmark_view
_music_emby_uid = music_emby_uid
_music_effective_uid = music_effective_uid
_go_page = go_page
_helper_html = helper_html
_cw_silent_login = sso_svc._cw_silent_login
_handoff_url_base = sso_svc._handoff_url_base
__all__ = [name for name in globals() if not name.startswith("__")]
