"""家庭百科 MCP 服务（decisions/0098）。

与管理员 `/mcp` 完全分开：

- 只认 `Authorization: Bearer fmcp_...`，身份只来自 transport；
- 10 个工具，家庭层只读、个人层只写本人状态；
- 没有任何下载/删除/命令/媒体库写工具；
- 工具不接受 `user_id`/`actor`/`owner` 等身份参数，出现即拒绝。

这个模块只做“协议边界 + 身份解析 + 错误信封”，业务在
`services/media_catalog.py`，SQL 在 `repository/media_catalog.py`。
"""

from __future__ import annotations

import functools
import json
import logging
from typing import Any, Awaitable, Callable

from mcp.server.context import ServerRequestContext, ServerMiddleware
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import ToolAnnotations
from mcp_types import CallToolResult, TextContent
from pydantic import ValidationError

from .services import family_tokens
from .services import media_catalog as catalog

log = logging.getLogger(__name__)

FORBIDDEN_IDENTITY_KEYS = frozenset(
    {"user_id", "actor", "owner", "as_user", "uid", "account_id", "member_id", "username"}
)
# 参数名可能被写成 userId / UserID / user-id / ownerId。比较时去掉分隔符并
# 转小写，任何形式的身份参数都拒绝（评审 P3-7）。
_NORMALIZED_FORBIDDEN_KEYS = frozenset(
    {key.replace("_", "").replace("-", "").lower() for key in FORBIDDEN_IDENTITY_KEYS}
    | {"user", "userid", "actorid", "ownerid", "asuser", "accountid",
       "memberid", "uid", "username"}
)


def forbidden_identity_keys(arguments: Any) -> list[str]:
    if not isinstance(arguments, dict):
        return []
    return sorted(
        str(key) for key in arguments
        if str(key).replace("_", "").replace("-", "").lower()
        in _NORMALIZED_FORBIDDEN_KEYS
    )

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
LOCAL_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=False,
)
EXTERNAL_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=True,
    openWorldHint=True,
)

INSTRUCTIONS = """\
你是家庭百科的服务端工具层。家庭层（全家的书/影视/听书/课程/音乐/播客）只读；
个人层（我的书架、听课进度、音乐收藏、备注）只读写当前令牌对应的账号。

身份只来自 Authorization: Bearer fmcp_...；工具不接受任何 user_id/actor 参数。
家庭问题先 search_family_media / get_family_media；个人问题只用 get_my_* / update_my_*。
回答混合问题时必须分「家里的：」「你的：」两段；没有工具结果不要编造拥有状态或链接。
"""


# ── 身份与错误 ──────────────────────────────────────────────────────────


def identity_from_headers(headers: Any) -> dict[str, Any] | None:
    header = ""
    try:
        header = str((headers or {}).get("authorization", ""))
    except Exception:  # noqa: BLE001
        header = ""
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        return None
    return family_tokens.resolve(value.strip())


def require_identity(ctx: Context) -> dict[str, Any]:
    try:
        headers = ctx.headers
    except Exception:  # noqa: BLE001 - 直接调用无请求上下文
        headers = None
    who = identity_from_headers(headers)
    if who is None:
        raise catalog.CatalogError("unauthorized", "缺少或无效的家庭 MCP 令牌", status=401)
    return who


def _error_envelope(exc: Exception, scope: str) -> dict[str, Any]:
    if isinstance(exc, catalog.CatalogError):
        return exc.envelope(scope)
    log.warning("family mcp tool failed: %s", type(exc).__name__)
    return {
        "ok": False,
        "scope": scope,
        "error": {"code": "upstream_failed", "message": "现在查不了，请稍后再试"},
    }


def argument_error(
    name: str, arguments: Any, tool: Any = None
) -> catalog.CatalogError | None:
    """在 SDK 的 `tools/call` 处理器**之前**用工具自己的参数模型做前置校验。

    SDK 的 `_handle_call_tool` 会把参数校验异常直接 `str(exc)` 回给模型，
    泄露 Pydantic 版本/URL/原始输入值；未知工具也只回 `Unknown tool: ...`。
    这里复用 SDK 注册工具时的同一个 pydantic 参数模型（`validate_arguments`），
    统一转成稳定信封（invalid_argument / not_found），错误信息只带字段名，
    不含值（评审 P2-1）。
    """
    if tool is None:
        return catalog.CatalogError("not_found", "没有这个工具", field="name")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return catalog.CatalogError("invalid_argument", "arguments 必须是对象", field="arguments")
    try:
        tool.fn_metadata.validate_arguments(arguments)
    except ValidationError as exc:
        errors = exc.errors()
        first = errors[0] if errors else {}
        loc = first.get("loc") or ()
        field = ".".join(str(part) for part in loc) or "arguments"
        message = (
            "缺少必填参数" if first.get("type") == "missing"
            else "参数类型或取值不合法"
        )
        return catalog.CatalogError("invalid_argument", message, field=field)
    except Exception:  # noqa: BLE001 - 模型不可用时不阻断，SDK 仍会兜底
        return None
    return None


def _wire(result: Any) -> Any:
    """业务失败也以 MCP `isError=true` 返回，模型不会把 ok:false 当普通内容。"""
    if isinstance(result, dict) and result.get("ok") is False:
        return _tool_result(result)
    return result


def _guarded(scope: str):
    def deco(fn: Callable[..., Awaitable[dict[str, Any]]]):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            try:
                return await fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - 工具层只回稳定信封
                return _error_envelope(exc, scope)

        return wrapper

    return deco


# ── 工具实现（模块层，便于测试） ────────────────────────────────────────


@_guarded("family")
async def tool_search_family_media(
    ctx: Context,
    query: str | None = None,
    kind: str | None = None,
    source: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    contributor: str | None = None,
    role: str | None = None,
    genre: str | None = None,
    tag: str | None = None,
    series: str | None = None,
    limit: int = 10,
    cursor: str | None = None,
) -> dict[str, Any]:
    require_identity(ctx)
    return await catalog.search_family_media(
        query=query, kind=kind, source=source, year_from=year_from, year_to=year_to,
        contributor=contributor, role=role, genre=genre, tag=tag, series=series,
        limit=limit, cursor=cursor,
    )


@_guarded("family")
async def tool_get_family_media(ctx: Context, catalog_id: str) -> dict[str, Any]:
    require_identity(ctx)
    return catalog.get_family_media(catalog_id)


@_guarded("mine")
async def tool_get_my_listening_progress(
    ctx: Context, catalog_id: str | None = None, limit: int = 10
) -> dict[str, Any]:
    who = require_identity(ctx)
    return await catalog.get_my_listening_progress(who["user_id"], catalog_id, limit)


@_guarded("mine")
async def tool_update_my_listening_progress(
    ctx: Context, catalog_id: str, position_sec: float, apply: bool = False
) -> dict[str, Any]:
    who = require_identity(ctx)
    return await catalog.update_my_listening_progress(
        who["user_id"], catalog_id, position_sec, apply
    )


@_guarded("mine")
async def tool_list_my_shelf(ctx: Context, status: str | None = None) -> dict[str, Any]:
    who = require_identity(ctx)
    return catalog.list_my_shelf(who["user_id"], status)


@_guarded("mine")
async def tool_update_my_shelf(
    ctx: Context, catalog_id: str, status: str, note: str | None = None
) -> dict[str, Any]:
    who = require_identity(ctx)
    return catalog.update_my_shelf(who["user_id"], catalog_id, status, note)


@_guarded("mine")
async def tool_list_my_music_favorites(ctx: Context) -> dict[str, Any]:
    who = require_identity(ctx)
    return catalog.list_my_music_favorites(who["user_id"])


@_guarded("mine")
async def tool_set_my_music_favorite(
    ctx: Context, catalog_id: str, on: bool
) -> dict[str, Any]:
    who = require_identity(ctx)
    return catalog.set_my_music_favorite(who["user_id"], catalog_id, on)


@_guarded("mine")
async def tool_get_my_notes(ctx: Context, catalog_id: str | None = None) -> dict[str, Any]:
    who = require_identity(ctx)
    return catalog.get_my_notes(who["user_id"], catalog_id)


@_guarded("mine")
async def tool_set_my_note(ctx: Context, catalog_id: str, note: str) -> dict[str, Any]:
    who = require_identity(ctx)
    return catalog.set_my_note(who["user_id"], catalog_id, note)


# ── 中间件：拒绝身份参数与协议校验失败 ─────────────────────────────────


class FamilyGuardMiddleware(ServerMiddleware[Any]):
    #: build_family_mcp_server 装配后注入：name → SDK 注册的 Tool（含参数模型）。
    tool_lookup: Callable[[str], Any] | None = None

    async def __call__(
        self,
        ctx: ServerRequestContext[Any, Any],
        call_next: Callable[[ServerRequestContext[Any, Any]], Awaitable[Any]],
    ) -> Any:
        if ctx.method != "tools/call":
            return await call_next(ctx)
        params = ctx.params or {}
        arguments = params.get("arguments") if isinstance(params, dict) else None
        if isinstance(arguments, dict):
            bad = forbidden_identity_keys(arguments)
            if bad:
                env = catalog.CatalogError(
                    "forbidden_cross_account",
                    "工具不接受身份参数；身份只来自当前令牌",
                ).envelope("family")
                env["error"]["fields"] = bad
                return _tool_result(env)
        name = str(params.get("name") or "") if isinstance(params, dict) else ""
        lookup = self.tool_lookup
        if lookup is not None:
            if not name:
                return _tool_result(catalog.CatalogError(
                    "invalid_argument", "缺少工具名", field="name"
                ).envelope("family"))
            try:
                tool = lookup(name)
            except Exception:  # noqa: BLE001 - 查表失败按未知工具处理，别漏 SDK 原文
                tool = None
            err = argument_error(name, arguments, tool)
            if err is not None:
                return _tool_result(err.envelope("family"))
        try:
            return await call_next(ctx)
        except Exception as exc:  # noqa: BLE001 - 未知工具/兜底校验也转稳定 JSON
            env = _error_envelope(exc, "family")
            if env["error"]["code"] == "upstream_failed":
                env["error"] = {
                    "code": "invalid_argument",
                    "message": "参数不合法或工具不存在",
                }
            return _tool_result(env)


def _tool_result(env: dict[str, Any]) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(env, ensure_ascii=False))],
        structuredContent=env,
        isError=True,
    )


# ── 服务装配 ────────────────────────────────────────────────────────────


def build_family_mcp_server() -> MCPServer:
    server: MCPServer = MCPServer(
        name="seven-deck-family",
        title="家庭百科",
        version="0.1.0",
        instructions=INSTRUCTIONS,
        middleware=[],
    )
    guard = FamilyGuardMiddleware()
    # 复用 SDK 注册工具时的同一个参数模型（tools/list 的 schema 也来自它）。
    # middleware 在任何参数校验之前运行，非法参数不会落到 SDK 的原始报错路径。
    guard.tool_lookup = getattr(server, "_tool_manager", None).get_tool  # type: ignore[union-attr]
    server.middleware.append(guard)

    @server.tool(
        name="search_family_media",
        title="查家里的媒体库",
        description=(
            "按标题/别名/类型/来源/年份/人物/类型标签查全家共享的媒体库（书、影视、"
            "听书/课程、音乐、播客），返回是否拥有、来源、公网深链。至少给 query 或"
            "一个结构化过滤；不要用它查个人进度/书架。"
        ),
        annotations=READ_ONLY,
    )
    async def search_family_media(
        query: str | None = None,
        kind: str | None = None,
        source: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        contributor: str | None = None,
        role: str | None = None,
        genre: str | None = None,
        tag: str | None = None,
        series: str | None = None,
        limit: int = 10,
        cursor: str | None = None,
        ctx: Context = None,  # type: ignore[assignment]
    ) -> dict[str, Any]:
        return _wire(await tool_search_family_media(
            ctx, query, kind, source, year_from, year_to, contributor, role,
            genre, tag, series, limit, cursor,
        ))

    @server.tool(
        name="get_family_media",
        title="家庭媒体详情",
        description="按 catalog_id 取一条家庭媒体详情；不存在或已下架返回 not_found。",
        annotations=READ_ONLY,
    )
    async def get_family_media(catalog_id: str, ctx: Context = None) -> dict[str, Any]:  # type: ignore[assignment]
        return _wire(await tool_get_family_media(ctx, catalog_id))

    @server.tool(
        name="get_my_listening_progress",
        title="我的听课进度",
        description=(
            "只返回当前账号本人的 ABS 听书/课程/播客进度（含章节、秒数、深链）。"
            "没有绑定本人 ABS 令牌时返回空并说明 not_bound，绝不读别人的进度。"
        ),
        annotations=READ_ONLY,
    )
    async def get_my_listening_progress(
        catalog_id: str | None = None, limit: int = 10, ctx: Context = None  # type: ignore[assignment]
    ) -> dict[str, Any]:
        return _wire(await tool_get_my_listening_progress(ctx, catalog_id, limit))

    @server.tool(
        name="update_my_listening_progress",
        title="更新我的听课进度",
        description=(
            "默认只预览本人 ABS 进度会从哪变到哪；apply=true 才用本人用户令牌写绝对值。"
            "没有绑定本人令牌返回 403 not_bound，绝不使用管理员 key 代写。"
        ),
        annotations=EXTERNAL_WRITE,
    )
    async def update_my_listening_progress(
        catalog_id: str, position_sec: float, apply: bool = False, ctx: Context = None  # type: ignore[assignment]
    ) -> dict[str, Any]:
        return _wire(await tool_update_my_listening_progress(ctx, catalog_id, position_sec, apply))

    @server.tool(
        name="list_my_shelf",
        title="我的书架",
        description="只列当前账号自己的书架（wishlist/in_progress/finished）。",
        annotations=READ_ONLY,
    )
    async def list_my_shelf(status: str | None = None, ctx: Context = None) -> dict[str, Any]:  # type: ignore[assignment]
        return _wire(await tool_list_my_shelf(ctx, status))

    @server.tool(
        name="update_my_shelf",
        title="更新我的书架",
        description="把条目放进/移出当前账号的书架；写入是绝对值，重复调用结果一致。",
        annotations=LOCAL_WRITE,
    )
    async def update_my_shelf(
        catalog_id: str, status: str, note: str | None = None, ctx: Context = None  # type: ignore[assignment]
    ) -> dict[str, Any]:
        return _wire(await tool_update_my_shelf(ctx, catalog_id, status, note))

    @server.tool(
        name="list_my_music_favorites",
        title="我的音乐收藏",
        description="只列当前账号自己的音乐收藏，不返回其他账号的收藏。",
        annotations=READ_ONLY,
    )
    async def list_my_music_favorites(ctx: Context = None) -> dict[str, Any]:  # type: ignore[assignment]
        return _wire(await tool_list_my_music_favorites(ctx))

    @server.tool(
        name="set_my_music_favorite",
        title="收藏/取消收藏音乐",
        description="只写 deck 本地收藏，不写 Emby；on 是绝对值。",
        annotations=LOCAL_WRITE,
    )
    async def set_my_music_favorite(
        catalog_id: str, on: bool, ctx: Context = None  # type: ignore[assignment]
    ) -> dict[str, Any]:
        return _wire(await tool_set_my_music_favorite(ctx, catalog_id, on))

    @server.tool(
        name="get_my_notes",
        title="我的备注",
        description="只读当前账号自己的备注，可按 catalog_id 过滤。",
        annotations=READ_ONLY,
    )
    async def get_my_notes(catalog_id: str | None = None, ctx: Context = None) -> dict[str, Any]:  # type: ignore[assignment]
        return _wire(await tool_get_my_notes(ctx, catalog_id))

    @server.tool(
        name="set_my_note",
        title="写我的备注",
        description="覆盖写当前账号对某条目的备注（最多 2000 字）；空串表示清空。",
        annotations=LOCAL_WRITE,
    )
    async def set_my_note(
        catalog_id: str, note: str, ctx: Context = None  # type: ignore[assignment]
    ) -> dict[str, Any]:
        return _wire(await tool_set_my_note(ctx, catalog_id, note))

    return server
