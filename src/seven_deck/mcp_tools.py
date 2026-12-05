from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .audit import tail as recent_write_log
from .adapters import emby
from .config import settings
from .probe import probe_health
from .registry import health_targets, load_services
from .search import search_all
from .snapshot import get_snapshot
from . import bookmarks
from . import reminders
from . import stacks
from . import pages as pages_mod
from .adapters import moviepilot_dl
from . import summaries
from . import users as users_mod
from .writes import (
    mark_emby_favorite,
    mark_emby_watched,
    set_emby_progress,
    set_torrent_paused,
)

READ_ONLY = ToolAnnotations(
    readOnlyHint=True,
    destructiveHint=False,
    idempotentHint=True,
    openWorldHint=True,
)

# 本地数据的写（提醒）：不碰外部服务，也不破坏东西；但确实会改东西，
# 所以 readOnly 是 False。不幂等——同样一句话加两次就是两条提醒（decisions/0029）。
LOCAL_WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=False,
    idempotentHint=False,
    openWorldHint=False,
)

# 写工具：会改动外部服务。destructiveHint 标 True，是让客户端知道该先问用户。
WRITE = ToolAnnotations(
    readOnlyHint=False,
    destructiveHint=True,
    idempotentHint=True,
    openWorldHint=True,
)

INSTRUCTIONS = """\
七小站 是 NAS 的驾驶舱。读工具不会改动任何服务；写工具会改。

数据来自四个适配器（Emby / Audiobookshelf / Calibre-Web / qBittorrent），
任一服务不可用时对应部分会降级，并在 degraded / sources 里说明原因，不会让整次调用失败。

写工具的三条规矩：
- 默认只预览。返回「现在是什么样 → 会变成什么样」，什么都不改。
- 确认无误后加 apply=true 再调一次，才真的写。
- 写的是绝对值（进度=第几秒、已看=true、暂停=true），重复执行结果一样。
- 每次真的写入都记进状态库 audit 表（decisions/0084），可以用 recent_writes 查。

使用建议：
- 想知道「现在有什么要紧事」→ get_brief
- 想知道「上次看到哪、点哪里继续」→ list_resume
- 想知道「库里有没有某本书/某部电影」→ search_library（结果里的 id 写工具要用）
- 想知道「NAS 上有什么服务、地址是什么」→ list_services
- 想知道「谁在线」→ check_health
- 需要一次拿全量 → get_deck
"""

#: `binding` / `emby_user` / `actor` 是页面上「当前登录的人」的上下文，
#: 只在页面这条路生效；MCP 协议入口不会传它们（MCP 永远是管理员缺省视角，decisions/0011）。
Binding = dict[str, str] | None


def _failure(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


# ── 工具实现（模块层） ──────────────────────────────────────────────────
# 这里是唯一实现。MCP 注册（build_mcp_server）和页面提问（ask.py 里那条 LLM 路）
# 都调这一层，保证「两边看到的工具只有一份」。

async def tool_get_brief(force_refresh: bool = False, binding: Binding = None) -> dict[str, Any]:
    try:
        payload = await get_snapshot(force=force_refresh, binding=binding)
    except Exception as exc:  # noqa: BLE001 - 工具层永远返回结构化结果
        return _failure(exc)
    brief = dict(payload["brief"])
    brief["cached"] = payload["meta"]["cached"]
    return {"ok": True, **brief}


async def tool_list_resume(force_refresh: bool = False, binding: Binding = None) -> dict[str, Any]:
    try:
        payload = await get_snapshot(force=force_refresh, binding=binding)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    items = payload["resume"]
    return {"ok": True, "count": len(items), "items": items}


async def tool_list_services(group: str | None = None) -> dict[str, Any]:
    try:
        cards = [c.to_dict() for c in load_services()]
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    if group:
        cards = [c for c in cards if c["group"] == group]
    groups = sorted({c["group"] for c in cards})
    return {"ok": True, "count": len(cards), "groups": groups, "services": cards}


async def tool_check_health() -> dict[str, Any]:
    try:
        targets = health_targets()
        up = await probe_health(settings, targets)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    names = {c.id: c.name for c in load_services()}
    online = sum(1 for value in up.values() if value)
    return {
        "ok": True,
        "summary": f"{online} / {len(up)} 在线" if up else "未配置可探测的服务",
        "up": {names.get(sid, sid): value for sid, value in up.items()},
    }


async def tool_search_library(
    query: str, limit: int = 10, source: str | None = None, mode: str = "auto"
) -> dict[str, Any]:
    try:
        return await search_all(query, limit=limit, source=source, mode=mode)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_sync_library_index(apply: bool = False, actor: str = "") -> dict[str, Any]:
    try:
        from .library import sync_index

        return await sync_index(apply=apply, actor=actor)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_set_emby_progress(
    item_id: str, position_sec: float, apply: bool = False, binding: Binding = None, actor: str = ""
) -> dict[str, Any]:
    try:
        return await set_emby_progress(
            item_id, position_sec, apply=apply,
            emby_user=(binding or {}).get("emby") or None, actor=actor,
        )
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_mark_emby_watched(
    item_id: str, watched: bool, apply: bool = False, binding: Binding = None, actor: str = ""
) -> dict[str, Any]:
    try:
        return await mark_emby_watched(
            item_id, watched, apply=apply,
            emby_user=(binding or {}).get("emby") or None, actor=actor,
        )
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_mark_emby_favorite(
    item_id: str, favorite: bool, apply: bool = False, binding: Binding = None, actor: str = ""
) -> dict[str, Any]:
    try:
        return await mark_emby_favorite(
            item_id, favorite, apply=apply,
            emby_user=(binding or {}).get("emby") or None, actor=actor,
        )
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_set_torrent_paused(
    torrent_hash: str, paused: bool, apply: bool = False, actor: str = ""
) -> dict[str, Any]:
    try:
        return await set_torrent_paused(torrent_hash, paused, apply=apply, actor=actor)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_search_downloads(query: str, limit: int = 8, actor: str = "") -> dict[str, Any]:
    """按片名搜站点资源（只读）。候选带序号，加下载要用序号。"""
    try:
        return await moviepilot_dl.search(query, actor=actor, limit=limit)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_add_download(index: int, apply: bool = False, actor: str = "") -> dict[str, Any]:
    """把第 index 个候选加入下载（默认只预览，apply=true 才真的加）。"""
    try:
        return await moviepilot_dl.add(int(index), actor=actor, apply=apply)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_search_music(query: str, limit: int = 12) -> dict[str, Any]:
    """在 Emby 歌库里搜歌（只读）。结果可直接交给 play_music。"""
    try:
        songs = await emby.music_search(str(query), limit=max(1, min(limit, 30)))
        return {"ok": True, "query": query, "count": len(songs), "items": songs}
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_play_music(query: str) -> dict[str, Any]:
    """一句话点歌：翻到匹配的歌并给出「进队列开播」的动作。

    播放不改任何外部状态（Emby 的音乐进度本来就不记，见 recon/emby.md
    坑 5），所以这是本地动作，不走预览/确认。没搜到就如实说。
    """
    songs = await tool_search_music(str(query), 12)
    if not songs.get("ok"):
        return songs
    items = songs.get("items") or []
    if not items:
        return {
            "ok": True,
            "reply": f"歌库里没搜到「{query}」相关的歌。换个名字，或者要找片子请说「搜 X」。",
            "player": None,
        }
    names = "、".join(f"《{s['title']}》" for s in items[:3])
    more = f" 等 {len(items)} 首" if len(items) > 3 else ""
    return {
        "ok": True,
        "reply": f"从 Emby 歌库找到了：{names}{more}，开始播第一首，其余在队列里。",
        "player": {"items": items[:12]},
    }


async def tool_recent_writes(limit: int = 20) -> dict[str, Any]:
    try:
        rows = recent_write_log(limit=max(1, min(limit, 100)))
    except Exception as exc:  # noqa: BLE001 - 工具层返回结构化失败，不抛协议错误
        return _failure(exc)
    return {"ok": True, "count": len(rows), "writes": rows}


async def tool_list_pages() -> dict[str, Any]:
    """已发布页清单（decisions/0048，只读）。"""
    try:
        rows = pages_mod.list_pages()
        return {"ok": True, "count": len(rows), "pages": rows}
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_publish_page(
    html: str, title: str = "", slug: str = "", public: bool = False,
    apply: bool = False, actor: str = "",
) -> dict[str, Any]:
    """发布一页单文件 HTML 到 /pub/<slug>/（decisions/0048）。

    默认只预览；apply=true 才落盘。同 slug 覆盖算编辑，不做删除。
    默认要登录才能看；public=true 则任何人可看（slug 即分享地址）。
    """
    slug = str(slug or "").strip().lower() or pages_mod.suggest_slug(title)
    if not apply:
        exists = pages_mod.get_page(slug)
        err = pages_mod.validate(slug, html)
        return {
            "ok": not err,
            "preview": True,
            **({"error": err} if err else {}),
            "before": f"已有页面「{exists['title']}」（{len(exists['html'])} 字节）" if exists else "没有这个页面",
            "after": {
                "slug": slug,
                "title": title or slug,
                "public": bool(public),
                "bytes": len(str(html).encode("utf-8")),
            },
            "hint": "确认无误后加 apply=true 才写盘；页面地址 /pub/" + slug + "/",
        }
    return pages_mod.publish(slug, html, title=title, public=public, actor=actor)


async def tool_list_stacks() -> dict[str, Any]:
    """列 Dockge 栈目录（decisions/0046，只读）：每个栈的 compose 服务与镜像。"""
    try:
        out = stacks.list_stacks()
        return {"ok": True, "count": out["count"], "stacks": out["stacks"], "note": out["note"]}
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_add_stack(name: str, compose: str, apply: bool = False, actor: str = "") -> dict[str, Any]:
    """落一份新栈的 compose.yaml（decisions/0046）。

    默认只预览；apply=true 才真写。只允许**新建**：已有栈一律拒绝；
    不做删除 / 改名 / 改已有 compose。落盘不等于启动——启动去 Dockge
    面板点「启动」，那一步是天生的二次确认。写完记进 audit 表。
    """
    name, compose = str(name or ""), str(compose or "")
    if not apply:
        return {
            "ok": True,
            "preview": True,
            "before": "没有这个栈",
            "after": {
                "name": name,
                "compose_head": compose[:400],
                "bytes": len(compose.encode("utf-8")),
            },
            "hint": "请在页面上点「确认执行」；真的启动还要去 Dockge 面板点「启动」。",
        }
    out = stacks.add_stack(name, compose)
    if out.get("ok"):
        record_write("stack.add", {"name": name, "bytes": len(compose.encode("utf-8"))}, {"ok": True}, actor)
    return out


async def tool_add_reminder(text: str, due: str, actor: str = "") -> dict[str, Any]:
    """加一条提醒（decisions/0029）。

    这是 deck 本地数据，不是外部服务状态：用户亲口要的提醒，直接落盘，
    不再多一步确认；到点由巡检产出通知（0026 的铃铛）。
    """
    try:
        row = reminders.add(text, due, user=actor)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    return {"ok": True, "reminder": row, "note": "到点会出现在页面铃铛里。"}


async def tool_list_reminders(actor: str = "") -> dict[str, Any]:
    rows = reminders.pending(actor)
    return {
        "ok": True,
        "count": len(rows),
        "reminders": [
            {"text": r.get("text"), "due": r.get("due"), "due_text": reminders.fmt_due(str(r.get("due") or ""))}
            for r in rows
        ],
    }


async def tool_get_deck(force_refresh: bool = False, binding: Binding = None) -> dict[str, Any]:
    try:
        payload = await get_snapshot(force=force_refresh, binding=binding)
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    return {"ok": True, **payload}


# ── 外网收藏（decisions/0015）───────────────────────────────────────────

async def tool_list_bookmarks(binding: Binding = None, actor: str = "") -> dict[str, Any]:
    """列出外网收藏：内置默认 + 这个人的自建条目，每条带一句摘要。"""
    try:
        items = _bookmark_view(_actor_uid(actor))
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)
    return {"ok": True, "count": len(items), "bookmarks": items}


async def tool_add_bookmark(
    name: str, url: str, desc: str = "", apply: bool = False, binding: Binding = None, actor: str = ""
) -> dict[str, Any]:
    """加一条外网收藏。默认只预览，确认后 apply=true 才真写。"""
    try:
        if not apply:
            return {
                "ok": True,
                "preview": True,
                "before": "没有这条收藏",
                "after": {"name": name, "url": url, "desc": desc},
                "hint": "确认无误后加 apply=true 才会真的加。",
            }
        item = bookmarks.add(_actor_uid(actor), name, url, desc)
        record_write("bookmark.add", {"name": item["name"], "url": item["url"]}, {"ok": True}, actor)
        return {"ok": True, "bookmark": item}
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_edit_bookmark(
    bookmark_id: str, name: str = "", url: str = "", desc: str = "",
    apply: bool = False, binding: Binding = None, actor: str = "",
) -> dict[str, Any]:
    """改一条收藏。默认只预览，确认后 apply=true 才真写。"""
    try:
        uid = _actor_uid(actor)
        before = bookmarks.get(uid, bookmark_id)
        if before is None:
            return {"ok": False, "error": "not_found", "hint": "没有这条收藏"}
        after = {
            "name": name or before.get("name", ""),
            "url": url or before.get("url", ""),
            "desc": desc if desc else before.get("desc", ""),
        }
        if not apply:
            return {
                "ok": True,
                "preview": True,
                "before": {k: before.get(k) for k in ("name", "url", "desc")},
                "after": after,
                "hint": "确认无误后加 apply=true 才会真的改。",
            }
        item = bookmarks.update(uid, bookmark_id, name=after["name"], url=after["url"], desc=after["desc"])
        record_write("bookmark.edit", {"id": bookmark_id, "name": item["name"], "url": item["url"]}, {"ok": True}, actor)
        return {"ok": True, "bookmark": item}
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


async def tool_delete_bookmark(
    bookmark_id: str, apply: bool = False, binding: Binding = None, actor: str = ""
) -> dict[str, Any]:
    """删掉一条收藏（只删 deck 自己的收藏条目，不碰任何外部服务）。默认只预览。"""
    try:
        uid = _actor_uid(actor)
        before = bookmarks.get(uid, bookmark_id)
        if before is None:
            return {"ok": False, "error": "not_found", "hint": "没有这条收藏"}
        if not apply:
            return {
                "ok": True,
                "preview": True,
                "before": {k: before.get(k) for k in ("name", "url", "desc")},
                "after": "这条收藏没有了",
                "hint": "确认无误后加 apply=true 才会真的删。",
            }
        removed = bookmarks.delete(uid, bookmark_id)
        record_write("bookmark.delete", {"id": bookmark_id, "name": before.get("name", "")}, {"ok": removed}, actor)
        return {"ok": True, "removed": removed}
    except Exception as exc:  # noqa: BLE001
        return _failure(exc)


def _actor_uid(actor: str) -> str:
    """MCP 入口没有页面会话，按管理员（第一个账号）处理（decisions/0011）。"""
    if actor and actor in {u.get("id", "") for u in users_mod._load()["users"]}:
        return actor
    rows = users_mod._load()["users"]
    return rows[0].get("id", "") if rows else ""


def _bookmark_view(uid: str) -> list[dict[str, Any]]:
    out = []
    for item in bookmarks.list_for(uid):
        row = dict(item)
        hit = summaries.cached(item.get("url") or "")
        row["summary"] = (hit or {}).get("summary") or ""
        row["summary_source"] = (hit or {}).get("source") or ""
        out.append(row)
    return out


def record_write(tool: str, params: dict[str, Any], result: dict[str, Any], actor: str = "") -> None:
    from .audit import record

    record(tool, params, result, user=actor)


# ── MCP 包装：把模块层实现按 MCP 协议暴露出来：只在协议入口做转写，不重复实现。


def build_mcp_server() -> MCPServer:
    """构造 MCP 服务。实现都在上面的 tool_* 函数里，这里只负责注册。"""
    server: MCPServer = MCPServer(
        name="seven-deck",
        title="七小站",
        version="0.3.0",
        instructions=INSTRUCTIONS,
    )

    @server.tool(
        name="get_brief",
        title="今日简报",
        description=(
            "读取首页的今日简报快照：一句 lead、在线数据源数、最多 5 条带证据的信号，"
            "以及降级的服务。简报由规则生成，每个数字都来自对应服务的原始响应。"
        ),
        annotations=READ_ONLY,
    )
    async def get_brief(force_refresh: bool = False) -> dict[str, Any]:
        return await tool_get_brief(force_refresh=force_refresh, binding=None)

    @server.tool(
        name="list_resume",
        title="继续观看 / 收听",
        description=(
            "列出每个「服务 × 媒体类型」最近一条续播卡（最多 3 条），"
            "含标题、进度、位置与可直达条目的 deep_link。"
            "progress 为 null 表示该服务不提供秒级进度（例如 Emby 音频），不要当成 0%。"
        ),
        annotations=READ_ONLY,
    )
    async def list_resume(force_refresh: bool = False) -> dict[str, Any]:
        return await tool_list_resume(force_refresh=force_refresh, binding=None)

    @server.tool(
        name="list_services",
        title="服务目录",
        description=(
            "列出 services.yaml 里的服务卡片：名称、用途、分组、公网地址。"
            "可按 group 过滤（如「媒体」「下载」「AI」「工具」「系统」「外网」）。"
            "不探测在线状态；需要状态请用 check_health。"
        ),
        annotations=READ_ONLY,
    )
    async def list_services(group: str | None = None) -> dict[str, Any]:
        return await tool_list_services(group=group)

    @server.tool(
        name="check_health",
        title="服务在线状态",
        description=(
            "实时探测各内部服务的健康端点（60 秒缓存）。"
            "401/403 也算在线，因为服务活着只是需要身份校验；只有连接失败或 5xx 才算离线。"
            "外网收藏不参与探测。"
        ),
        annotations=READ_ONLY,
    )
    async def check_health() -> dict[str, Any]:
        return await tool_check_health()

    @server.tool(
        name="search_library",
        title="跨库搜索",
        description=(
            "按关键词搜 Emby（影视/剧集/音乐）、Audiobookshelf（有声书/播客）、"
            "Calibre-Web（电子书）三个库，返回统一格式的条目与直达链接。"
            "limit 是**每个库**的条数上限；某个库查不到或挂了会在 errors 里说明，不影响其他库。"
            "mode 决定怎么搜（decisions/0020）：默认「auto」先按意思搜（语义索引可用时），"
            "没命中或不可用时退回字面搜并写进 mode_note；「rule」只字面搜；「semantic」只要语义结果。"
            "响应里的 `mode` 说明当次实际用了哪种。"
            "注意：Calibre 的链接需要该站点已登录（未登录会跳登录页），其余两个库的链接可直接打开。"
        ),
        annotations=READ_ONLY,
    )
    async def search_library(
        query: str, limit: int = 10, source: str | None = None, mode: str = "auto"
    ) -> dict[str, Any]:
        return await tool_search_library(query, limit=limit, source=source, mode=mode)

    @server.tool(
        name="sync_library_index",
        title="把三库清单同步进语义索引",
        description=(
            "把 Emby/ABS/Calibre 的全部条目（标题/简介/类型/ID）同步成 WeKnora 知识库 "
            "deck-library 的文档，语义搜索（search_library 的 auto/semantic 模式）靠它才能按意思搜。"
            "**默认只预览**：回报缺多少要建、多少要更新、多少陈旧要删；apply=true 才真的写。"
            "同步是绝对值（重复执行结果一样）；写完重列核对；每次留痕 audit 表。"
            "只动 deck 自己建的知识库，不会碰你在 WeKnora 里的其他文档。"
        ),
        annotations=WRITE,
    )
    async def sync_library_index_tool(apply: bool = False) -> dict[str, Any]:
        return await tool_sync_library_index(apply=apply)

    @server.tool(
        name="set_emby_progress",
        title="设置 Emby 播放位置",
        description=(
            "把某条 Emby 影片/剧集的播放位置设成第几秒（绝对值，重复执行结果一样）。"
            "item_id 用 search_library 返回的 `id` 字段。"
            "**默认只预览**：返回现在的值和会变成的值，什么都不改；确认后加 apply=true 才会真的写。"
            "每次真的写入都会记进 audit 表（decisions/0084）。"
        ),
        annotations=WRITE,
    )
    async def set_emby_progress_tool(
        item_id: str, position_sec: float, apply: bool = False
    ) -> dict[str, Any]:
        return await tool_set_emby_progress(item_id, position_sec, apply=apply)

    @server.tool(
        name="mark_emby_watched",
        title="标记 Emby 已看 / 未看",
        description=(
            "把某条 Emby 影片/剧集标记为已看或未看。item_id 用 search_library 返回的 `id` 字段。"
            "**默认只预览**，确认后加 apply=true 才会真的写；每次写入都会留痕。"
        ),
        annotations=WRITE,
    )
    async def mark_emby_watched_tool(
        item_id: str, watched: bool, apply: bool = False
    ) -> dict[str, Any]:
        return await tool_mark_emby_watched(item_id, watched, apply=apply)

    @server.tool(
        name="mark_emby_favorite",
        title="收藏 / 取消收藏 Emby 条目",
        description=(
            "收藏或取消收藏某条 Emby 条目。item_id 用 search_library 返回的 `id` 字段。"
            "**默认只预览**，确认后加 apply=true 才会真的写；每次写入都会留痕。"
        ),
        annotations=WRITE,
    )
    async def mark_emby_favorite_tool(
        item_id: str, favorite: bool, apply: bool = False
    ) -> dict[str, Any]:
        return await tool_mark_emby_favorite(item_id, favorite, apply=apply)

    @server.tool(
        name="set_torrent_paused",
        title="暂停 / 恢复 qBittorrent 做种",
        description=(
            "暂停或恢复一个种子（qBittorrent）。hash 用 torrents/info 里的 hash。"
            "**默认只预览**，确认后加 apply=true 才会真的写；每次写入都会留痕。"
            "只改暂停状态，不会删除任何文件。"
        ),
        annotations=WRITE,
    )
    async def set_torrent_paused_tool(
        torrent_hash: str, paused: bool, apply: bool = False
    ) -> dict[str, Any]:
        return await tool_set_torrent_paused(torrent_hash, paused, apply=apply)

    @server.tool(
        name="recent_writes",
        title="最近改过什么",
        description="读写操作日志（SQLite `audit` 表，原 `.data/writes.log`）的最近若干条：什么时候、哪个工具、改了什么。",
        annotations=READ_ONLY,
    )
    async def recent_writes(limit: int = 20) -> dict[str, Any]:
        return await tool_recent_writes(limit=limit)

    @server.tool(
        name="search_downloads",
        title="搜片源",
        description=(
            "按片名搜索 MoviePilot 的站点资源（只读）。返回带序号的候选：标题、体积、"
            "做种数、站点、分辨率、是否免费。用户想『找片、下载』时先用它。"
        ),
        annotations=READ_ONLY,
    )
    async def search_downloads_tool(query: str, limit: int = 8) -> dict[str, Any]:
        return await tool_search_downloads(query, limit=limit)

    @server.tool(
        name="add_download",
        title="加下载",
        description=(
            "把 search_downloads 返回的第 index 个候选加入下载。"
            "**默认只预览**（会变成什么），确认后加 apply=true 才真的进下载器；每次写入留痕。"
        ),
        annotations=WRITE,
    )
    async def add_download_tool(index: int, apply: bool = False) -> dict[str, Any]:
        return await tool_add_download(index, apply=apply)

    @server.tool(
        name="search_music",
        title="搜歌",
        description=(
            "在 Emby 歌库里搜歌（只读）：按歌名/演唱者/专辑全文搜，空了再按歌手搜。"
            "返回 items：src=emby、ref=条目 id、title、sub。"
        ),
        annotations=READ_ONLY,
    )
    async def search_music_tool(query: str, limit: int = 12) -> dict[str, Any]:
        return await tool_search_music(query, limit=limit)

    @server.tool(
        name="play_music",
        title="点歌开播",
        description=(
            "一句话点歌：搜 Emby 歌库并把结果直接送进页面播放队列开播（第一首即播，"
            "其余排在队列里）。不加进度、不改收藏，无外部状态变化，不必先预览。"
        ),
        annotations=LOCAL_WRITE,
    )
    async def play_music_tool(query: str) -> dict[str, Any]:
        return await tool_play_music(query)

    @server.tool(
        name="add_reminder",
        title="加一条提醒",
        description=(
            "给用户加一条到点提醒。due 必须是带时区的 ISO 8601 时间"
            "（如 2026-10-24T08:30:00+08:00），由你根据用户的话换算成绝对时间；"
            "说不清时间就先问用户，别猜。到点后提醒会出现在页面铃铛里。"
        ),
        annotations=LOCAL_WRITE,
    )
    async def add_reminder_tool(text: str, due: str) -> dict[str, Any]:
        return await tool_add_reminder(text, due)

    @server.tool(
        name="list_reminders",
        title="待触发的提醒",
        description="列出还没到点的提醒（只列这个人自己的）。",
        annotations=READ_ONLY,
    )
    async def list_reminders_tool() -> dict[str, Any]:
        return await tool_list_reminders()

    @server.tool(
        name="list_bookmarks",
        title="外网收藏",
        description=(
            "列出外网收藏：内置默认（全家共有）+ 这个人自己加的，每条带一句"
            "「这站是干嘛的」摘要（缓存里现成的）。"
        ),
        annotations=READ_ONLY,
    )
    async def list_bookmarks() -> dict[str, Any]:
        return await tool_list_bookmarks()

    @server.tool(
        name="add_bookmark",
        title="加一条外网收藏",
        description=(
            "加一条外网收藏（名字、网址、可选备注）。**默认只预览**，"
            "确认后加 apply=true 才会真的加；每次写入都会留痕。"
        ),
        annotations=WRITE,
    )
    async def add_bookmark(
        name: str, url: str, desc: str = "", apply: bool = False
    ) -> dict[str, Any]:
        return await tool_add_bookmark(name=name, url=url, desc=desc, apply=apply)

    @server.tool(
        name="edit_bookmark",
        title="改一条外网收藏",
        description=(
            "改一条收藏的名字/网址/备注。**默认只预览**，确认后加 apply=true 才真写。"
        ),
        annotations=WRITE,
    )
    async def edit_bookmark(
        bookmark_id: str, name: str = "", url: str = "", desc: str = "", apply: bool = False
    ) -> dict[str, Any]:
        return await tool_edit_bookmark(
            bookmark_id=bookmark_id, name=name, url=url, desc=desc, apply=apply
        )

    @server.tool(
        name="delete_bookmark",
        title="删一条外网收藏",
        description=(
            "删掉一条**自己加的**收藏（内置默认删不掉）。只动 deck 自己的收藏数据，"
            "不碰任何外部服务。**默认只预览**，确认后加 apply=true 才真删。"
        ),
        annotations=WRITE,
    )
    async def delete_bookmark(bookmark_id: str, apply: bool = False) -> dict[str, Any]:
        return await tool_delete_bookmark(bookmark_id=bookmark_id, apply=apply)

    @server.tool(
        name="get_deck",
        title="完整快照",
        description=(
            "一次返回 /api/deck 的完整快照：brief、resume、services、meta。"
            "meta.sources 里有每个数据源是否成功、条数和错误；meta.cached 表示是否命中快照缓存。"
        ),
        annotations=READ_ONLY,
    )
    async def get_deck(force_refresh: bool = False) -> dict[str, Any]:
        return await tool_get_deck(force_refresh=force_refresh, binding=None)

    @server.tool(
        name="list_pages",
        title="已发布页面",
        description=(
            "列出挂在 /pub/<slug>/ 下的发布页（decisions/0048）：标题、地址名、是否公开、大小。"
            "只读；内容用浏览器打开对应地址看。"
        ),
        annotations=READ_ONLY,
    )
    async def list_pages() -> dict[str, Any]:
        return await tool_list_pages()

    @server.tool(
        name="publish_page",
        title="发布 HTML 页面",
        description=(
            "把一段单文件 HTML 发布到 /pub/<slug>/（decisions/0048）。默认只预览，"
            "确认后 apply=true 才写盘。同 slug 覆盖（算编辑），不能删除。"
            "默认要 deck 登录才能看；public=true 时任何人可看。"
            "页面被 CSP sandbox 隔离：拿不到 deck 的 cookie、调不了 deck 的 API。"
        ),
        annotations=WRITE,
    )
    async def publish_page(
        html: str, title: str = "", slug: str = "", public: bool = False, apply: bool = False
    ) -> dict[str, Any]:
        return await tool_publish_page(
            html=html, title=title, slug=slug, public=public, apply=apply
        )

    @server.tool(
        name="list_stacks",
        title="Dockge 栈清单",
        description=(
            "列出 Dockge 管的栈（decisions/0046）：扫 Dockge 的栈目录，"
            "读每份 compose.yaml，返回栈名、服务名、镜像、端口与环境变量样本。"
            "只读，不看容器实际运行状态（那要问 Docker，这里说明的是「栈里定义了什么」）。"
        ),
        annotations=READ_ONLY,
    )
    async def list_stacks() -> dict[str, Any]:
        return await tool_list_stacks()

    @server.tool(
        name="add_stack",
        title="新建 Dockge 栈",
        description=(
            "新建一个 Dockge 栈（decisions/0046）：把 compose 内容落到栈目录下"
            "一个**新**子目录的 compose.yaml。只许新建——已有栈一律拒绝，"
            "不做删除 / 改名 / 修改已有 compose，也不自己启动容器：落盘后让用户"
            "去 Dockge 面板确认并点「启动」。默认只预览，确认后 apply=true 才真的写。"
        ),
        annotations=WRITE,
    )
    async def add_stack(name: str, compose: str, apply: bool = False) -> dict[str, Any]:
        return await tool_add_stack(name=name, compose=compose, apply=apply)

    return server
