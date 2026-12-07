"""`deck` 路由（decisions/0087）。从 `main.create_app()` 逐段移植，路径/顺序保持不变。"""

from __future__ import annotations

import asyncio

from .deps import *

import logging

log = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/reading", response_model=ReadingResponse)
async def api_reading(request: Request) -> JSONResponse:
    """「我的阅读」门面数据：把 deck 访问者的 CW 会话转给 seven-reader 拿概览。

    为什么要经 deck 转一手：deck 和阅读器不同域，浏览器直连会有 CORS 与
    cookie 跨域问题；这里用服务端带着原样的 Cookie 去问，reader 侧既有的
    CW 免登录逻辑就能认人。**任何异常都降级成 ok=false，绝不拖慢首页。**
    """
    import httpx

    cookie = net_svc.strip_deck_cookies(request.headers.get("cookie", ""))
    url = (settings.reader_url or "").rstrip("/") + "/reader/api/home"
    try:
        async with http_svc.make_client(settings, timeout=httpx.Timeout(1.5, connect=0.8),
                               follow_redirects=False) as client:
            r = await client.get(url, headers={"cookie": cookie, "accept": "application/json"})
        if r.status_code != 200:
            return JSONResponse({"ok": False, "reason": f"reader {r.status_code}", "authenticated": False},
                                headers={"Cache-Control": "no-store"})
        data = r.json()
        return JSONResponse(data, headers={"Cache-Control": "no-store"})
    except Exception as exc:  # noqa: BLE001 - 阅读器挂了不能连累首页
        log.warning("reading proxy failed: %s", type(exc).__name__)
        return JSONResponse({"ok": False, "reason": type(exc).__name__, "authenticated": False},
                            headers={"Cache-Control": "no-store"})

@router.get("/api/services", response_model=ServicesResponse)
async def api_services(request: Request) -> JSONResponse:
    """抽屉用的**全量**服务清单（含只在局域网可达的那些）。

    为什么不复用 /api/deck：那里按 decisions/0071 会把公网入口的卡片裁成 external 那几张。
    首页现在不摆服务卡了，抽屉是"工具柜"，用户要看到全部 27 项——
    点不到是点击时的事，不该在清单里假装它不存在。
    """
    user = _current_user(request)
    if user is None:
        return _denied_user()

    svcs = _visible_services(registry_svc.load_services(), user)
    # 2026-11-05：外网收藏（ext-*）单独按 visibility.ext 过滤后并进来，
    # 这样首页服务区才有一个「外网」组，用户勾掉的那条就不出现。
    try:
        vis = accounts.visibility_of(user)
        allow_ext = vis.get("ext")
        all_svcs = registry_svc.load_services()
        ext_svcs = [x for x in all_svcs if (x.id or "").startswith("ext-")]
        if allow_ext is not None:
            ext_svcs = [x for x in ext_svcs if x.id in set(allow_ext)]
        have = {x.id for x in svcs}
        svcs = list(svcs) + [x for x in ext_svcs if x.id not in have]
    except Exception:  # noqa: BLE001
        log.warning("ext visibility filter failed", exc_info=True)
    return JSONResponse({"ok": True, "services": [s.to_dict() for s in svcs]},
                        headers={"Cache-Control": "no-store"})

@router.get("/api/team-feed", response_model=TeamFeedResponse)
async def api_team_feed(request: Request) -> Response:
    """团队动态（2026-11-11）：读 team/ 下的 decisions.md 和 current.md。

    仅管理员——普通成员不需要看团队内部决策。
    team/ 在宿主 /volume1/Media/Downloads/public/team/，容器里没挂载，
    所以走 ssh 读（deck 容器里有 ssh 吗？没有——改用 docker 挂载点或 HTTP？）
    """
    me = _current_user(request)
    if me is None or (me.get("role") or "") != "admin":
        return JSONResponse({"ok": False, "error": "仅管理员"}, status_code=403)

    import re as _re
    from pathlib import Path as _Path

    import os as _os

    # 固定路径读取（容器内挂载点），测试可用 DECK_TEAM_DIR 指到临时目录。
    base = _Path(_os.getenv("DECK_TEAM_DIR", "/app/.data/team"))
    dec_file = base / "decisions.md"
    cur_file = base / "current.md"

    mtimes: list[float] = []

    def _read(path):
        """固定路径读取 + 兜底：文件缺失/不可读只返回空串，绝不 500。"""
        try:
            mtimes.append(float(path.stat().st_mtime))
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    decisions: list[dict] = []
    dec_text = _read(dec_file) if dec_file.exists() else ""
    if dec_text:
        # 每条以 "## YYYY-MM-DD 标题" 开头
        try:
            for m in _re.finditer(r"(?m)^##\s+(\d{4}-\d{2}-\d{2})\s+(.+?)\s*$", dec_text):
                decisions.append({"date": m.group(1), "title": m.group(2).strip(), "who": ""})
        except Exception as exc:  # noqa: BLE001 - 解析失败按空态处理
            log.warning("team-feed decisions parse failed: %s", type(exc).__name__)
            decisions = []
    decisions.reverse()                       # 最新的在前
    decisions = decisions[:5]

    current: dict = {"doing": "", "todo": [], "blocked": ""}
    txt = _read(cur_file) if cur_file.exists() else ""
    if txt:

        def _section(name: str) -> str:
            m = _re.search(r"(?ms)^##\s*" + name + r"\s*$(.*?)(?=^##\s|\Z)", txt)
            return (m.group(1) if m else "").strip()

        doing = _section("在做")
        # 「在做」里取第一行非表头、非空
        for line in doing.splitlines():
            t = line.strip()
            if not t or t.startswith("|") and ("---" in t or "成员" in t):
                continue
            if t.startswith("|"):
                cells = [c.strip() for c in t.strip("|").split("|")]
                if len(cells) >= 2 and cells[1] and cells[1] not in ("—", "-", "（暂无）"):
                    current["doing"] = cells[0] + " · " + cells[1]
                    break
            elif t.startswith("-"):
                current["doing"] = t.lstrip("- ").strip()
                break

        todo_block = _section("待办")
        for line in todo_block.splitlines():
            t = line.strip()
            if t.startswith("- [ ]") or t.startswith("- [x]"):
                body = t[5:].strip()
                if body:
                    current["todo"].append(body)

        blk = _section("阻塞")
        for line in blk.splitlines():
            t = line.strip()
            if t.startswith("-"):
                body = t.lstrip("- ").strip()
                if body and body != "无":
                    current["blocked"] = body
                    break

    from datetime import datetime, timezone

    updated_at = (
        datetime.fromtimestamp(max(mtimes), tz=timezone.utc).isoformat(timespec="seconds")
        if mtimes
        else ""
    )
    return JSONResponse(
        {"ok": True, "decisions": decisions, "current": current, "updated_at": updated_at},
        headers={"Cache-Control": "no-store"})

@router.post("/api/summary", response_model=SummaryResponse)
async def api_summary(request: Request) -> JSONResponse:
    """给一条收藏配摘要（页面在卡片上按需调用）。

    抓的是那个网站自己的标题与描述，再让模型改写成一句中文；
    模型没配就退回原文。缓存在 `.data/summaries_svc.json`，30 天内不重复抓。
    """
    user = _current_user(request)
    if user is None:
        return _denied_user()
    body = await read_model(request, SummaryRequest)
    url = (body.url or "").strip()
    name = (body.name or "").strip()
    if not url:
        return JSONResponse({"error": "bad_request", "hint": "缺网址"}, status_code=400)
    try:
        bookmarks_svc.check_url(url)
    except bookmarks_svc.BookmarkError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    # 内网/保留段地址直接拒（别去连）
    try:
        await summaries_svc.check_public(url)
    except ValueError as exc:
        return JSONResponse({"error": "bad_request", "hint": str(exc)}, status_code=400)
    try:
        row = await summaries_svc.summarize(name, url, force=bool(body.force))
    except Exception as exc:  # noqa: BLE001 - 抓不到就如实说
        log.warning("summary failed: %s", type(exc).__name__)
        return JSONResponse(
            {"error": "summary_failed", "hint": f"{type(exc).__name__}: {exc}"}, status_code=502
        )
    return JSONResponse({"ok": True, "summary": row})

@router.get("/api/deck", response_model=DeckResponse)
async def deck(
    request: Request, force: int = Query(0, ge=0, le=1)
) -> JSONResponse:
    user = _current_user(request)
    if user is None:
        return _denied_user()
    # ⚠️ 必须先复制一层：缓存未命中时 get_snapshot 返回的就是缓存里那个
    # 对象本身（snapshot.py 存进去再原样 return），就地改字段会把
    # 「公网口径」写死进缓存，之后所有人（含内网）都只剩几张卡。
    payload = dict(await deck_svc.get_snapshot(force=bool(force), binding=accounts.binding_of(user)))
    payload["user"] = user

    # 简报里「N 个内容停在半途」必须等于下面「正在进行」的实际条数。
    # 以前这个 N 是各 adapter 自己报的 in_progress 之和（未完成条目总数），
    # 与按泳道配额裁剪后的展示条数不同源 —— ghost 会看到「3 个」却只有 2 张卡，
    # 而且那 3 里混着别的来源（2026-11-03 用户截图发现）。这里统一以 now_items 为准。
    try:
        now_rows = await deck_svc.now_items_cached(
            binding=accounts.binding_of(user), limit=12,
            cookie=request.headers.get("cookie", ""),
            uid=user.get("id") or "", is_admin=(user.get("role") == "admin"),
            force=bool(force))
        payload = deck_svc.apply_now_to_brief(payload, now_rows)
    except Exception:  # noqa: BLE001 - 简报算不准也不该拖垮首页
        log.warning("brief/now merge failed", exc_info=True)
    # 公网入口只给对外放开的那几张卡（decisions/0071）：内网直连看全量，
    # 外面点不到的服务不该出现在外面。
    if net_svc.is_public_request(request):
        payload["services"] = [
            s for s in payload["services"] if s.get("external")
        ]
    # 2026-11-05：按 user 的 visibility 裁（admin 全开 / member 按白名单）。
    # 服务端过滤——前端隐藏不算数（F12 就能看见）。
    payload["services"] = _visible_services(payload["services"], user)
    payload["visibility"] = accounts.visibility_of(user)
    payload["my_links"] = accounts.my_links_of(user)
    # 2026-11-05：brief（今日简报）默认关闭；关着就别返回那份数据，
    # 也不用再跑那几次全库统计查询（省开销）。
    if "brief" not in (payload["visibility"].get("modules") or []):
        payload.pop("brief", None)
        payload.pop("lead", None)
    # 「问谁」下拉：网关配好了才有这些项（decisions/0023、0024）
    payload["agents"] = agents_svc.hermes.agents() + await agents_svc.octop.agents()
    return JSONResponse(payload)

@router.get("/api/notifications", response_model=NotificationsResponse)
async def api_notifications(request: Request) -> JSONResponse:
    """页面通知（decisions/0026）：只在页面开着时被轮询，不往站外推。

    事件是服务端巡检落盘的快照，这里只读文件——某个服务挂了也不会拖住它。
    """
    who = _who(request)
    if who is None:
        return _denied_user()
    return JSONResponse(
        {
            "events": watcher_svc.events()[:50],
            "unread": watcher_svc.unread(who),
            "watching": watcher_svc.enabled(),
        }
    )

@router.post("/api/notifications/read", response_model=OkResponse)
async def api_notifications_read(request: Request) -> JSONResponse:
    who = _who(request)
    if who is None:
        return _denied_user()
    watcher_svc.mark_read(who)
    return JSONResponse({"ok": True})

@router.post("/api/agents/chat")
async def api_agents_chat(request: Request) -> StreamingResponse:
    """和配置里的 Hermes bot 聊（decisions/0023）。

    服务端转 SSE：浏览器拿到 ``data: {"t": "…"}`` 增量，最后一帧 ``{"done":true}``。
    密钥只在这里用，页面永远看不到。
    """
    user = _current_user(request)
    if user is None and not _check_token(request):
        user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
    if user is None:
        return _denied_user()
    body = await read_model(request, AgentChatRequest)
    text = (body.text or "").strip()
    if not text:
        return JSONResponse({"error": "empty"}, status_code=400)
    agent = (body.agent or "").strip()
    if agent.startswith("octop:"):
        if not agents_svc.octop.configured():
            return JSONResponse({"error": "agent_off"}, status_code=404)
        if not await agents_svc.octop.allowed(agent):
            return JSONResponse({"error": "unknown_agent"}, status_code=400)
    else:
        if not agents_svc.hermes.configured():
            return JSONResponse({"error": "agent_off"}, status_code=404)
        agent = agent or agents_svc.hermes.agents()[0]["key"]
        if not agents_svc.hermes.allowed(agent):
            return JSONResponse({"error": "unknown_agent"}, status_code=400)

    who = user.get("id") or user.get("name") or "anon"
    session_key = f"deck:{who}:{agent}"

    async def gen():
        # 上游可能在跑工具、几十秒才吐第一个字。中间没字节的话代理会掐断，
        # 页面也像死了一样——所以每 10s 发一行 SSE 注释当心跳（decisions/0023）。
        queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()

        async def pump() -> None:
            try:
                source = agents_svc.octop if agent.startswith("octop:") else agents_svc.hermes
                async for piece in source.chat_stream(agent, text, session_key):
                    await queue.put(("t", piece))
                await queue.put(("done", ""))
            except (agents_svc.hermes.AgentError, agents_svc.octop.OctopError) as exc:
                await queue.put(("error", str(exc)))
            except Exception as exc:  # noqa: BLE001 - 网络抖动也要让人看到一句话
                log.warning("agent stream failed: %s", type(exc).__name__)
                await queue.put(("error", f"网关没回话（{type(exc).__name__}）"))

        task = asyncio.create_task(pump())
        yield 'data: {"start": true}\n\n'
        try:
            while True:
                try:
                    kind, value = await asyncio.wait_for(queue.get(), timeout=10)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if kind == "t":
                    yield "data: " + json.dumps({"t": value}, ensure_ascii=False) + "\n\n"
                elif kind == "done":
                    yield 'data: {"done": true}\n\n'
                    return
                else:
                    yield "data: " + json.dumps({"error": value}, ensure_ascii=False) + "\n\n"
                    return
        finally:
            task.cancel()

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

@router.get("/api/library", response_model=LibraryResponse)
async def api_library(request: Request) -> JSONResponse:
    """听课 / 播客两栏的**全库**列表（2026-11-05：这两栏不止在途，库里有的都要）。

    分页：?lane=course|podcast&offset=0&limit=24。在途的置顶并带进度。
    """
    user = _current_user(request)
    if user is None:
        return _denied_user()
    lane = str(request.query_params.get("lane") or "course")
    if lane not in ("course", "podcast"):
        return JSONResponse({"error": "bad_request"}, status_code=400)
    try:
        offset = max(0, int(request.query_params.get("offset") or 0))
        limit = min(60, max(1, int(request.query_params.get("limit") or 24)))
    except ValueError:
        offset, limit = 0, 24
    data = await deck_svc.library_items(lane, offset=offset, limit=limit)
    return JSONResponse({"ok": True, **data}, headers={"Cache-Control": "no-store"})

@router.get("/api/now", response_model=NowResponse)
async def api_now(request: Request, force: int = Query(0, ge=0, le=1)) -> JSONResponse:
    """「正在进行的」（decisions/0045）：页内账 + 服务正账 + 下载中的合一。

    首页不再调它（deck 已下发同一份）；脚本/旧客户端仍可用。
    默认走 12 秒 SWR（decisions/0085），`?force=1` 显式绕过。
    """
    user = _current_user(request)
    if user is None:
        return _denied_user()
    items = await deck_svc.now_items_cached(
        binding=accounts.binding_of(user), cookie=request.headers.get("cookie", ""),
        uid=user.get("id") or "", is_admin=(user.get("role") == "admin"),
        force=bool(force))
    # no-store：这一格随时在变（进度/最近播放）。浏览器缓存旧响应会造成
    # 「明明改成 1 条了，页面上还是 2 条」的假象（2026-11-03 实际踩到）。
    return JSONResponse({"ok": True, "items": items},
                        headers={"Cache-Control": "no-store"})

@router.post("/api/ask", response_model=AskResponse)
async def api_ask(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None and not _check_token(request):
        # 没登录但口令对（curl / MCP 客户端用）：按管理员缺省视角
        user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
    if user is None:
        return _denied_user()
    body = await read_model(request, AskRequest)
    text = body.text or ""
    engine = body.engine or "auto"
    try:
        result = await deck_svc.ask(
            text,
            binding=accounts.binding_of(user),
            user_name=user.get("name", ""),
            engine=engine if engine in ("auto", "deck", "agent") else "auto",
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("ask failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "reply": f"出错了：{type(exc).__name__}: {exc}"}, status_code=200
        )
    return JSONResponse(result)

@router.post("/api/ask/confirm", response_model=AskConfirmResponse)
async def api_ask_confirm(request: Request) -> JSONResponse:
    user = _current_user(request)
    if user is None and not _check_token(request):
        user = {"name": "token", "role": "admin", "bindings": {}, "id": ""}
    if user is None:
        return _denied_user()
    body = await read_model(request, AskConfirmRequest)
    try:
        result = await deck_svc.confirm(body.token or "", user_name=user.get("name", ""))
    except Exception as exc:  # noqa: BLE001
        log.warning("ask failed: %s", type(exc).__name__)
        return JSONResponse(
            {"ok": False, "reply": f"出错了：{type(exc).__name__}: {exc}"}, status_code=200
        )
    if isinstance(result, dict) and result.get("error") == "forbidden":
        return JSONResponse(result, status_code=403)
    deck_svc.invalidate_now()
    return JSONResponse(result)
