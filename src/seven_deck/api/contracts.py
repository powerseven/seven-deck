"""请求/响应模型登记、OpenAPI 登录门与真实 content-type（decisions/0087）。

请求校验不在全局中间件里做：那会跑在鉴权之前，把 401/403/404 变成 422。
各 handler 在通过自己的鉴权/顺序门后调用 `read_model()`；这里只负责把同一批
模型挂到 OpenAPI 上。
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel
from starlette.routing import Mount

from ..schemas import admin as admin_schemas
from ..schemas import auth as auth_schemas
from ..schemas import bookshelf as bookshelf_schemas
from ..schemas import common as common_schemas
from ..schemas import deck as deck_schemas
from ..schemas import health as health_schemas
from ..schemas import media as media_schemas
from ..schemas import music as music_schemas
from ..schemas import pages as pages_schemas
from ..schemas import sso as sso_schemas
from ..schemas.auth import (
    AdminPasswordReset,
    ExtUpdate,
    FamilyProvisionRequest,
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
from ..schemas.deck import AgentChatRequest, AskConfirmRequest, AskRequest, SummaryRequest
from ..schemas.bookshelf import BookShelfAddRequest, BookShelfPatchRequest
from ..schemas.media import (
    AnnotationsReplace,
    BookmarkCreate,
    BookmarkUpdate,
    PlayerHistoryCreate,
    PlayerPositionUpdate,
    PlayerProgressUpdate,
)
from ..schemas.music import MusicFavoriteUpdate
from ..schemas.pages import PagePublish, PublishTokenCreate
from ..schemas.sso import BindingCreate, HandoffRequest
from .deps import require_openapi_access

#: method + 路径正则 → 请求模型（只用于 OpenAPI 与契约测试）。
REQUEST_MODELS: list[tuple[str, re.Pattern[str], type]] = [
    ("POST", re.compile(r"/api/login"), LoginRequest),
    ("PUT", re.compile(r"/api/me/modules"), ModuleUpdate),
    ("PUT", re.compile(r"/api/me/ext"), ExtUpdate),
    ("POST", re.compile(r"/api/me/links"), LinkCreate),
    ("PUT", re.compile(r"/api/me/links/[^/]+"), LinkUpdate),
    ("POST", re.compile(r"/api/me/password"), PasswordChangeRequest),
    ("POST", re.compile(r"/api/me/bindings/[^/]+"), BindingCreate),
    ("POST", re.compile(r"/api/switch"), SwitchRequest),
    ("POST", re.compile(r"/api/tokens"), TokenCreate),
    ("POST", re.compile(r"/api/users"), UserCreate),
    ("PATCH", re.compile(r"/api/users/[^/]+"), UserPatch),
    ("PUT", re.compile(r"/api/admin/users/[^/]+/role"), RoleUpdate),
    ("PUT", re.compile(r"/api/admin/users/[^/]+/password"), AdminPasswordReset),
    ("PUT", re.compile(r"/api/admin/users/[^/]+/visibility"), VisibilityUpdate),
    ("POST", re.compile(r"/api/admin/users/[^/]+/links"), LinkCreate),
    ("PUT", re.compile(r"/api/admin/users/[^/]+/links/[^/]+"), LinkUpdate),
    ("POST", re.compile(r"/api/admin/users/[^/]+/bindings/[^/]+"), BindingCreate),
    ("POST", re.compile(r"/api/bind/[^/]+"), BindingCreate),
    ("POST", re.compile(r"/api/bookmarks"), BookmarkCreate),
    ("PATCH", re.compile(r"/api/bookmarks/[^/]+"), BookmarkUpdate),
    ("POST", re.compile(r"/api/bookshelf"), BookShelfAddRequest),
    ("PATCH", re.compile(r"/api/bookshelf/[^/]+"), BookShelfPatchRequest),
    ("PUT", re.compile(r"/api/annotations/[^/]+"), AnnotationsReplace),
    ("POST", re.compile(r"/api/summary"), SummaryRequest),
    ("POST", re.compile(r"/api/ask"), AskRequest),
    ("POST", re.compile(r"/api/ask/confirm"), AskConfirmRequest),
    ("POST", re.compile(r"/api/agents/chat"), AgentChatRequest),
    ("POST", re.compile(r"/api/music/favorites"), MusicFavoriteUpdate),
    ("POST", re.compile(r"/api/player/history"), PlayerHistoryCreate),
    ("POST", re.compile(r"/api/player/position"), PlayerPositionUpdate),
    ("POST", re.compile(r"/api/player/[^/]+/[^/]+/progress"), PlayerProgressUpdate),
    ("POST", re.compile(r"/api/pages"), PagePublish),
    ("POST", re.compile(r"/api/publish"), PagePublish),
    ("POST", re.compile(r"/api/publish-tokens"), PublishTokenCreate),
    ("POST", re.compile(r"/api/handoff/[^/]+"), HandoffRequest),
    ("POST", re.compile(r"/api/family/add"), FamilyProvisionRequest),
]

#: 非 JSON 200 的正确 content type（R4.3）。
_HTML_ROUTES = {
    ("GET", "/admin/users"),
    ("GET", "/go"),
    ("GET", "/deck-go"),
    ("GET", "/pub/{slug}"),
    ("GET", "/pub/{slug}/"),
    ("GET", "/music"),
    ("GET", "/music.html"),
}
_FILE_TYPES = {
    ("GET", "/manifest.webmanifest"): "application/manifest+json",
    ("GET", "/sw.js"): "application/javascript",
}
_STREAM_ROUTES = {
    ("POST", "/api/agents/chat"): "text/event-stream",
}
_AUDIO_ROUTES = {
    ("GET", "/api/player/{source}/{ref}/{index}"): "audio/mpeg",
}
_REDIRECTS = {
    ("GET", "/settings"): 302,
    ("GET", "/login"): 307,
}
_NO_CONTENT = {("GET", "/api/dl-auth"): 204, ("GET", "/api/ensure-book-session"): 204}

_ERROR_STATUSES = ("400", "401", "403", "404", "405", "413", "415", "422", "429", "500", "502", "503")


def _match_request(path: str, method: str):
    for m, pattern, model in REQUEST_MODELS:
        if m == method and pattern.fullmatch(path):
            return model
    return None


def _walk(routes):
    for route in routes:
        if isinstance(route, (APIRoute, Mount)):
            yield route
        original = getattr(route, "original_router", None)
        if original is not None:
            yield from _walk(original.routes)
            continue
        inner = getattr(route, "routes", None)
        if inner:
            yield from _walk(inner)


def _add_model(components: dict[str, Any], model: type[BaseModel]) -> None:
    schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
    defs = schema.pop("$defs", {})
    for name, value in defs.items():
        components.setdefault(name, value)
    components.setdefault(model.__name__, schema)


def _all_models() -> list[type[BaseModel]]:
    out: dict[str, type[BaseModel]] = {}
    for module in (
        admin_schemas, auth_schemas, common_schemas, deck_schemas,
        health_schemas, media_schemas, music_schemas, pages_schemas, sso_schemas,
        bookshelf_schemas,
    ):
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, BaseModel) and value.__module__ == module.__name__:
                out[value.__name__] = value
    return list(out.values())


def _string_content(media_type: str) -> dict[str, Any]:
    return {media_type: {"schema": {"type": "string"}}}


def _decorate_operation(
    app: FastAPI,
    route: APIRoute | None,
    path: str,
    method: str,
    op: dict[str, Any],
    components: dict[str, Any],
) -> None:
    key = (method, path)
    responses = op.setdefault("responses", {})

    # 先清掉 FastAPI 给无模型 handler 塞的默认 application/json。
    responses.pop("200", None)
    if key in _REDIRECTS:
        status = _REDIRECTS[key]
        responses[str(status)] = {
            "description": "跳转",
            "headers": {"Location": {"schema": {"type": "string"}}},
        }
    elif key in _NO_CONTENT:
        responses[str(_NO_CONTENT[key])] = {"description": "无内容"}
        responses["401"] = {"description": "未登录"}
    elif key in _AUDIO_ROUTES:
        responses["200"] = {"description": "音频字节流",
                            "content": _string_content(_AUDIO_ROUTES[key])}
    elif key in _STREAM_ROUTES:
        responses["200"] = {"description": "SSE 增量",
                            "content": _string_content(_STREAM_ROUTES[key])}
    elif key in _FILE_TYPES:
        responses["200"] = {"description": "静态文件",
                            "content": _string_content(_FILE_TYPES[key])}
    elif key in _HTML_ROUTES:
        responses["200"] = {"description": "HTML 页面",
                            "content": _string_content("text/html; charset=utf-8")}
        if key in {("GET", "/music"), ("GET", "/music.html")}:
            responses["307"] = {"description": "未登录跳登录页",
                                "headers": {"Location": {"schema": {"type": "string"}}}}
    elif route is not None and route.response_model is not None:
        model = route.response_model
        responses["200"] = {
            "description": "成功",
            "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{model.__name__}"}}},
        }
        if isinstance(model, type) and issubclass(model, BaseModel):
            _add_model(components, model)
    else:
        raise RuntimeError(f"OpenAPI 缺少具名 200 模型：{method} {path}")

    if path.startswith("/api") or path.startswith("/mcp"):
        sso_error = key == ("GET", "/api/health/sso")
        for status in _ERROR_STATUSES:
            if key == ("GET", "/api/dl-auth") and status == "401":
                responses[status] = {"description": "未登录（nginx auth_request 只读状态码）"}
                continue
            if sso_error and status == "401":
                responses[status] = {
                    "description": "未登录的自检结果",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/SSOHealthResponse"}}},
                }
            else:
                responses[status] = {
                    "description": "错误",
                    "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
                }
        responses["422"] = {
            "description": "类型不兼容",
            "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}},
        }

    model = _match_request(path, method)
    if model is not None:
        op["requestBody"] = {
            "required": True,
            "content": {"application/json": {"schema": {"$ref": f"#/components/schemas/{model.__name__}"}}},
        }
        if path in ("/api/pages", "/api/publish"):
            op["requestBody"]["content"]["multipart/form-data"] = {
                "schema": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "slug": {"type": "string"},
                        "html": {"type": "string"},
                        "public": {"type": "boolean"},
                        "file": {"type": "string", "format": "binary"},
                    },
                }
            }


def build_schema(app: FastAPI) -> dict[str, Any]:
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    for model in _all_models():
        _add_model(components, model)
    for model in (common_schemas.ErrorBody, common_schemas.ErrorEnvelope):
        _add_model(components, model)
    routes = {
        (method, route.path): route
        for route in _walk(app.routes)
        if isinstance(route, APIRoute)
        for method in (route.methods or ())
    }
    for path, item in schema.get("paths", {}).items():
        if path == "/openapi.json":
            continue
        for method, op in item.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            _decorate_operation(app, routes.get((method.upper(), path)), path, method.upper(), op, components)
    return schema


def attach_contracts(app: FastAPI) -> None:
    schema = build_schema(app)

    def _openapi() -> dict[str, Any]:
        return schema

    app.openapi = _openapi  # type: ignore[method-assign]
    app.openapi_schema = schema

    async def openapi_endpoint(request: Request) -> JSONResponse:
        require_openapi_access(request)
        return JSONResponse(app.openapi(), headers={"Cache-Control": "no-store"})

    app.add_api_route(
        "/openapi.json",
        openapi_endpoint,
        methods=["GET"],
        include_in_schema=False,
        name="openapi",
    )
