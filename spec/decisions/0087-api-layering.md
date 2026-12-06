# 0087 · API 分层：routers / services / Pydantic 契约 / 统一错误信封

> 状态：**实施中（待人工验收）**
> 关联：`0001`（单进程 BFF）、`0084`（SQLite/CI）、`0085`（安全边界）、`0086`（前端 ES modules）
> 基线：`origin/main` = `ec7a337`；工作分支 `feature/requirement-12-20261205-2336`

## 背景

`src/seven_deck/main.py` 在 `ec7a337` 实测 3,414 行，`create_app()` 从 L223 起 3,181 行，
112 个 deck 路由全部写在闭包里；`_require_admin`、`_current_user`、`_visible_services`、
`_sso_cookie_domain` 等 helper 也只能靠闭包共享。结果是：

- 路由无法单独 import / 单测 / 挂载，安全网只能靠整进程 `TestClient`；
- 业务规则下沉不足（如 `/api/deck` 内用正则改简报文案）；
- 0 处 `BaseModel` / `pydantic`，写接口普遍 `await request.json()` 后 `str(body.get(...))`；
- 错误体是 `{"error": "xxx"}` / `{"ok": false, "error": ...}` 多种形状，没有 request id；
- `/openapi.json` 完全关闭，200 响应 schema 为空。

## 决策

1. **分层**：`api → services → repository/adapters → core`。
   - `core/`：config（唯一 Settings 实现）、security（CSP/HSTS/CSRF/BodyLimit/RequestId）、logging、errors、db（只 re-export 顶层 `db.py`）。
   - `api/`：8 个业务 router + `deps` + `contracts` + `middleware` + `mcp`。
   - `schemas/`：Pydantic 请求/响应/错误模型。
   - `services/`：业务规则、账号/SSO/维护循环；以显式 service 模块向下调用既有业务模块/repository/adapters，不再有 `services/runtime.py` 通配门面。
   - 保留**单数** `repository/`（#9 的真实 SQL 层），不新建复数包，不恢复 JSON 存储。
2. **main.py 只装配**：`create_app()` + lifespan，`< 200` 行；无 `@app.get/post/...`；`create_app()` 内只嵌套 `lifespan`。
3. **显式依赖**：闭包 helper 迁到 `api/deps.py`、`services/`、`core/`；`app.state` 保存 `settings`、`mcp_token`、`http_client_factory`、`calibre_sessions`。
4. **契约**：写接口声明 `RequestModel`（`extra="ignore"`、`coerce_numbers_to_str=True`）；读接口 JSON 200 声明具名 `ResponseModel`（`extra="ignore"`，禁止 `additionalProperties: true` 兜底）。handler 仍返回 `JSONResponse`，模型只用于 OpenAPI/契约，不做运行时过滤。
   - 校验位置：**在 handler 自己的鉴权/顺序门之后**调用 `read_model()`。省略字段走模型默认值，让旧 handler 返回原来的 400/401/403/404；只有真正的类型不兼容才 422。
   - `/api/annotations/{book_id}` PUT 的顺序固定为 Calibre 会话 → CSRF → deck 身份 → `AnnotationsReplace`；非法 `items` 422 且绝不落盘。
   - 非 JSON 200（HTML/JS/manifest/SSE/音频）在 OpenAPI 声明正确 content-type；`/api/health` 503 仍走统一信封，`/api/health/sso` 401 保留 `steps`，`/api/dl-auth` 401 空 body（nginx auth_request 协议例外）。
   - 同一语义字段在不同接口形状不同时，不复用模型：`/api/me` 的 `vault` 用 `VaultStatusModel | null`（账号名），其余用户视图仍是布尔摘要；音乐专辑/艺人/歌单分别用 `MusicAlbumModel`/`MusicArtistModel`/`MusicPlaylistModel`，不再复用 `MusicTrackModel`。
5. **统一错误信封**：`{"ok":false,"error":{"code","message"},"request_id"}`；固定错误码闭集；旧形状由 `ErrorEnvelopeMiddleware` 在 HTTP 边界翻译。
6. **OpenAPI 登录门**：匿名 401 信封；可写 `deck_session` 或合法 `MCP_TOKEN` 200；`/docs`、`/redoc` 仍 404；`/audiobookshelf/*` 不进 schema。
7. **测试先行**：从 `ec7a337` 生成并冻结 112 deck + 2 ABS + 2 WS + 静态挂载的 manifest，每条含 anon/member/admin 状态码与 200 关键字段；ABS 逐方法记录三套身份状态，冒烟逐条精确比对。另含路由顺序、AST 分层、错误信封、OpenAPI 具名模型/content-type、响应递归 key + 值类型（`$ref`/`anyOf`/数组元素/`additionalProperties`）、契约回归（13 个状态码 + 422 白名单）、lifespan 取消、异常纪律。
8. **分批迁移**：先测试，再 core，再每个 router 一批；每批全量 pytest + ruff。

## 备选与不选理由

- **保持单文件**：无法单测、冲突面最大；不选。
- **换 Flask Blueprint**：换框架，部署/依赖/中间件全变；不选。
- **全量重写**：行为漂移不可控；不选。
- **手写 dict 校验**：没有 OpenAPI，422/400 口径不可靠；不选。
- **逐路由改错误体**：112 处易漏、没有统一 request id；不选。
- **新建 `repositories/`**：会恢复 JSON 时代目录并覆盖 #9；不选。

## 后果与风险

- 外部契约只允许三类变化：错误体、`/openapi.json` 登录门、非法类型 422；其余状态码/权限/文案/Cookie/数据层/前端结构不变。
- `api/` 不直接 import `repository/`、`adapters/`、`main.py`；`services/` 不 import `api/`。
- 路由顺序是硬约束：静态 Mount 最后，`/openapi.json` 在 Mount 前，player/music/pages/bindings 的具体路径先于通配。
- `web/api.d.ts` 只供编辑器，不引 Node 构建链；前端 `api.js` 兼容新信封。
- 不新增 `except Exception: pass`；新层 0 宽泛静默。

## 验证

```bash
cd seven-deck
uv run pytest -q                 # 基线 534 + 新增契约/安全网 = 598 passed
uv run ruff check src tests
wc -l src/seven_deck/main.py     # < 200
```

人工取证：匿名 `/openapi.json` 401；登录后 200 且含 `BookmarkCreate`/`AnnotationsReplace` 等模型；`POST /api/bookmarks` 传 `name:{}` 422；`PUT /api/annotations/1` 传 `items:{}` 422 且原批注不变；畸形 JSON 400；`/docs`、`/redoc` 404。
