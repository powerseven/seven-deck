# 架构索引

> 本文件是**导航与边界说明**，不是第二套决策源。架构决策以 `spec/decisions/` 为准；
> 冲突时以 ADR 为准。仓库权威入口是 [`AGENTS.md`](../AGENTS.md)。

## 1. 运行时全景

- **一个进程同时做后端和前端**：FastAPI 同时提供 `/api/*` 与 `web/` 静态页面，没有 Node 构建链（[0001](decisions/0001-architecture.md)）。
- **部署栈**：`compose.yaml` 里 `seven-deck`（FastAPI，:9100）与 `seven-deck-web-front`（nginx，8397–8399、8401–8409、8411–8414）两个容器；
  nginx 只做同域按路径分流，`/deck-go` 交给 deck，其余原样转给应用（[0013](decisions/0013-emby-path-split.md)）。
- **入口**：Lucky 反代 `deck.tinyseven.cc:7777` 到 deck（[0004](decisions/0004-deploy.md)）。
- **外部服务**：每个服务一个 `adapters/<svc>.py`，只负责“拉数据 + 统一内部格式”；服务字段名不出 `adapters/`（[0001](decisions/0001-architecture.md)、[0005](decisions/0005-internal-vs-public.md)、[0007](decisions/0007-search-tools.md)）。
- **单点降级**：任一适配器失败只少一条数据，不让整页 500（`AGENTS.md` 硬规则 3；`snapshot.collect_results()` 内部接异常）。
- **测试隔离**：`tests/conftest.py` 隔离 `.data`、用户库、凭据库，并禁用真实外部服务，CI 不需要任何服务凭据。

## 2. 代码分层

| 层 | 路径 | 职责 | 相关 ADR |
|---|---|---|---|
| 装配 | `src/seven_deck/main.py`、`__main__.py` | 只做 `create_app()` + lifespan、router 装配、静态挂载、中间件顺序 | 0001、0085、0087 |
| HTTP | `api/*.py` | 8 个业务 router、`deps`、`contracts`、`middleware`、`mcp`；每个 router 可独立挂载 | 0085、0087 |
| 契约 | `schemas/*.py` | Pydantic `RequestModel` / 具名 `ResponseModel` / 错误信封 | 0087 |
| 服务 | `services/*.py` | 账号、SSO、首页规则、维护循环；向下调用旧业务模块/repository/adapters | 0087 |
| 基础 | `core/*.py` | config、security、errors、logging、db re-export（不含 SQL 实现） | 0085、0087 |
| 配置与模型 | `config.py`、`models.py` | 环境 / URL 分离、内部数据模型 | 0001、0003、0005 |
| 简报与快照 | `brief.py`、`snapshot.py`、`probe.py`、`inprogress.py` | 规则简报、TTL 快照、健康探测、进行中 | 0002、0003、0045、0052 |
| MCP / 问答 | `mcp_http.py`、`mcp_server.py`、`mcp_tools.py`、`mcp_family.py`、`ask.py`、`llm.py`、`family.py`、`chatlog.py` | MCP HTTP/stdio、管理员/家庭工具层、意图路由、LLM 兜底、对话记忆 | 0006、0007、0009、0010、0020–0024、0033、0034、0036、0037、0096、0097、0098 |
| 家庭媒体目录 | `catalog_sync.py`、`family_tokens.py`、`repository/media_catalog.py`、`services/media_catalog.py`、`services/media_sync.py`、`services/family_tokens.py` | 家庭层 Catalog/同步/查询、个人层隔离、家庭 MCP 令牌 | 0098 |
| 个人书架 / 阅读 | `api/bookshelf.py`、`services/bookshelf.py`、`schemas/bookshelf.py`、`repository/media_catalog.py` | 6 个书架路由、阅读状态/进度/备注、按人隔离、reader handoff 视图 | 0099 |
| 适配器 | `adapters/<svc>.py` | 每个外部服务一个，拉数据并统一内部格式 | 0001、0005、0007 |
| 账号 / SSO | `users.py`、`vault.py`、`sso.py`、`handoff.py`、`registry.py`、`bindcheck.py`、`book_session.py` | 多用户、凭据、一站式登录、服务卡、绑定核对 | 0011、0012、0014、0016–0019、0030–0032、0053 |
| 写操作 / 发布 | `writes.py`、`audit.py`、`bookmarks.py`、`summaries.py`、`pages.py`、`publish_tokens.py` | 预览 / 复查 / 留痕、收藏、发布页与令牌 | 0008、0015、0027、0047–0049、0052 |
| 播放器 / 音乐 | `player.py`、`plays.py`、`resumes.py`、`music_playlists.py`、`favorites.py`、`library.py`、`search.py` | 页内播放、歌词、队列、续播、歌单、搜索 | 0020、0021、0039–0044、0050、0072–0078 |
| 前端 | `web/` | 原生 HTML/CSS/JS、PWA、静态页 | 0022、0025、0045、0055、0057–0062、0071 |
| 部署辅助 | `infra/`、`compose.yaml`、`services.yaml` | nginx、容器、服务清单 | 0004、0013、0014、0016、0019、0082 |
| 测试 | `tests/` | 880 条 pytest（基线 534 + 分层/契约安全网 + 本需求书架/迁移/前端），`conftest.py` 隔离外部服务 | 0083、0084、0087 |

## 3. 数据与状态

| 文件 / 目录 | 写入者 | 读取者 | 说明 | 相关 ADR |
|---|---|---|---|---|
| `.data/deck.db`（SQLite WAL） | `db.py`、`repository/*` | 同左 | 账号、令牌哈希、收藏、批注、播放流水、审计等状态数据；`catalog_user_shelf` 含个人阅读状态/进度/备注（`added_at`/`last_read_at`），只写本站、不写 Calibre；迁移在 `migrations/` | 0084-sqlite、0099 |
| `.data/.backup/` | `backup.py` | `db_cli.py` | 每日状态库备份，保留 14 份 | 0084-sqlite |
| `.data/pages/<slug>/` | `pages.py` | `pages.py`、静态发布 | 发布页 HTML 与元数据 | 0048 |
| `.data/vault.json` / `.data/vault.key` | `vault.py` | `vault.py`、`handoff.py` | 应用凭据密文与密钥；不进 git | 0012、0017 |
| `.data/`（整体） | 多个模块 | 多个模块 | 受 `DECK_DATA_DIR` 覆盖；`.gitignore` 排除 | 0011、0044 |

> **简报快照不落盘**：`snapshot.py` 当前用进程内 `_state` 缓存（TTL 为 `settings.cache_ttl`），全仓没有 `.data/brief.json` 的读写代码。
> `AGENTS.md` 硬规则 4 里“落盘 `.data/brief.json`”的表述与代码不一致，留给维护者另开纯文档小修；本索引按实际代码写。

## 4. 工程质量

- CI 在 `.github/workflows/ci.yml`，PR / `main` push / 手动触发，三个 job：`test`、`lint`、`coverage`（[0084](decisions/0084-ci-quality-gates.md)）。
- `test` 执行 `uv sync --frozen` + `uv run pytest -q`；`lint` 执行 `uv run ruff check src tests`；两者作为 `main` 分支保护的必需检查（`enforce_admins=true`、strict、禁强推/删除，保护配置以 GitHub API 返回为准）。
- `coverage` 执行 `uv run coverage run -m pytest -q` + `uv run coverage report`，只记录 TOTAL，`fail_under = 0`，本轮不是必需检查。
- **覆盖率基线**：2026-12-05、基于 `ef45b98`（含本工作项 import-only 清理；父提交 `640c86f`）实测 **61%**（8364 statements / 3301 miss）；口径为 statement coverage、`branch = false`、`source = ["src/seven_deck"]`。数字与 [0084](decisions/0084-ci-quality-gates.md) 同源。
- 本地命令：`uv sync --frozen`、`TZ=UTC uv run pytest -q`、`uv run ruff check src tests`、`uv run coverage run -m pytest -q && uv run coverage report`。

## 5. ADR 总索引

现有 82 条 ADR（编号 0001–0083，缺 0035）+ 新增 0084（两条：CI 门禁与 SQLite 状态）、0085、0086、0087、0088、0089、0091、0092、0093、0094、0095、0096、0097、0098、0099 = **98 个文件 / 97 个编号**，每个文件只出现一次。编号 0084 历史上有两份记录（CI 与 SQLite），本表分别列示。状态照抄 ADR 原文的主状态；完整证据与例外以 ADR 正文为准。

### A 架构与部署边界（4 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0001](decisions/0001-architecture.md) | 单进程 BFF + 适配器 + 原生前端 | 已采纳 | FastAPI 一个进程同时提供 /api/* 与静态前端，无 Node 构建链；服务字段不出 adapters。 |
| [0004](decisions/0004-deploy.md) | 部署结构 | 已采纳 | 容器监听 9100、宿主映射 9100，Lucky 反代 deck.tinyseven.cc:7777。 |
| [0005](decisions/0005-internal-vs-public.md) | 取数走内网，输出走公网 | 已采纳 | 每个服务 *_URL 走内网取数、*_PUBLIC_URL 走公网输出，混用会打不开或绕公网。 |
| [0013](decisions/0013-emby-path-split.md) | 网页端前置分流代理：Lucky 只按域名分流，同域内按路径得自己分 | 已实施 | nginx 前置按路径把 /deck-go 交给 deck、其余转给应用，补 Lucky 只能按域名分流的缺口。 |

### B 简报 / 快照 / 续播（4 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0002](decisions/0002-brief-generation.md) | 简报由规则生成，LLM 仅可选润色 | 已采纳 | 简报事实由规则生成，LLM 只做可选润色；每个数字都带 evidence。 |
| [0003](decisions/0003-resume-contract.md) | 继续卡的数据格式 | 已采纳 | 所有适配器统一成 ResumeItem，前端只认这一种继续卡格式。 |
| [0028](decisions/0028-nba-brief.md) | NBA 今日赛程进简报 | 已实施 | 新适配器读 nba-live 的 /nba.m3u，把今日赛程作为 Signal 进简报。 |
| [0045](decisions/0045-ai-first-home.md) | AI 驾驶舱改版：问答为核，首页只剩一张「正在进行的」 | 已实施 | 继续卡退役，首页以问答和“正在进行的”为核心，保留快照/MCP 消费者。 |

### C MCP、搜索与 Agent（18 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0006](decisions/0006-mcp-readonly.md) | 只读 MCP 工具层（Phase 2 第一版） | 已采纳 | 同进程提供 MCP，工具复用 snapshot.get_snapshot()；MCP_TOKEN 为空时 /mcp 返回 404。 |
| [0007](decisions/0007-search-tools.md) | 跨库搜索工具 | 已采纳 | 新增 search_library 只读工具，走各适配器 search()，支持 emby/abs/calibre。 |
| [0009](decisions/0009-page-ask.md) | 页面上的提问入口 | 已采纳 | 页面加提问框，认不出意图就直说；写操作先预览、点确认才写。 |
| [0010](decisions/0010-llm-ask.md) | 页面的提问接上 LLM | 已采纳 | 接 OpenAI 兼容接口做可选润色，缺 key/401/超时都退回规则路由。 |
| [0020](decisions/0020-phase3-semantic-search.md) | Phase 3 跨库按意思搜：三库清单进 WeKnora 索引，搜索加语义层 | 已实施 | 三库清单同步进 WeKnora 的 deck-library，搜索加语义层。 |
| [0021](decisions/0021-semantic-hybrid-fast-path.md) | 语义检索换 hybrid-search 快路：6–18s → ~1.2s | 已上线 | semantic_search 改走单库 hybrid-search，延迟从 6–18s 降到约 1.2s。 |
| [0089](decisions/0089-media-catalog.md) | 媒体知识库接入：统一 Catalog、增量同步与只读问答（提案） | 提议（待拍板） | 统一三库 + 待定 Krea 的只读 Catalog，结构化/关键词/语义三层检索，按人 ACL；不碰写/下载。 |
| [0022](decisions/0022-chat-markdown-rendering.md) | 提问回复的富文本渲染（Markdown 子集） | 已实施 | 机器人回复按 Markdown 子集渲染，用户消息保持纯文本。 |
| [0023](decisions/0023-hermes-gateway-agent-chat.md) | 网页直接聊 Hermes 网关的 bot（先接 family） | 已实施 | deck 服务端直连 Hermes 网关，先接 family bot。 |
| [0024](decisions/0024-hermes-multi-bot.md) | Hermes 多 bot：family 与 plato | 已实施 | HERMES_AGENTS 改成 profile=显示名列表，支持 family 与 plato。 |
| [0033](decisions/0033-conversation-memory.md) | 对话记忆：追问能接上 | 已实施 | 每人一份 .data/chat.json 短记忆，最多 40 条，追问能接上。 |
| [0034](decisions/0034-long-term-preferences.md) | 长期偏好交给默认 agent，deck 不另建一套 | 已实施 | DEFAULT_AGENT 指定 plato 负责长期偏好，deck 不另建一套。 |
| [0036](decisions/0036-octop-agent.md) | 接入 Octop 专家：把「问谁」扩到第二个平台 | 已实施 | 用普通角色 deck 账号接 Octop 专家，只保存该账号凭据。 |
| [0037](decisions/0037-ask-agent-routing.md) | 开放问题交给 agent：可开关的对比实验 | 已实施 | 规则路由永远第一，只有认不出的问题才按 ASK_AGENT 开关交给 agent。 |
| [0041](decisions/0041-ask-play-music.md) | 一句话点歌：AI 入口直接用 Emby 歌库 | 已实施 | 两个工具：search_music / play_music，直接走 Emby 歌库，不写上游状态。 |
| [0046](decisions/0046-dockge-tools.md) | Dockge 工具：AI 读栈清单、只落新栈（启动永远在面板） | 已实施 | 读栈清单直接扫宿主 stacks 目录，只允许落新栈，启动仍在 Dockge 面板。 |
| [0096](decisions/0096-ask-nl-search-keywords.md) | 首页问答：自然语言搜索先剥外壳，零命中再按关键词搜 | 已实施（待主人验收） | 规则层提取短关键词；整句零命中才二次搜索；LLM 提示要求浓缩问句。 |
| [0097](decisions/0097-ask-search-media-type.md) | 首页问答：搜索带上媒体类型，结果按类型过滤 | 已实施（待主人验收） | 「二战的电影」同时带关键词与 media_type；按 source/kind 过滤，类型不对不凑数。 |
| [0098](decisions/0098-family-wiki.md) | 家庭百科：家庭媒体 Catalog + 个人层 + 每账号 MCP 专家 | 已实现（待主人验收） | 五类媒体统一 Catalog；`/mcp/family` + `fmcp_` 一人一专家；个人层按 user_id 隔离；WeKnora 只放家庭层。 |

### D 写操作、任务链与发布（7 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0008](decisions/0008-write-tools.md) | 写工具：先预览再执行 + 绝对值 + 留痕 | 已采纳 | 写工具只改状态、不删除；默认只预览，apply=true 才写，绝对值 + 重读核对 + 留痕。 |
| [0027](decisions/0027-task-chain.md) | 任务链：一次预览、一次确认、按序执行 | 已实施 | 待确认条目统一成 steps 链，一次预览、一次确认、按序执行。 |
| [0038](decisions/0038-moviepilot-download.md) | 一句话找片：搜资源 + 加下载（预览确认） | 已实施 | 两个工具：search_torrents 搜资源、add_torrent 加下载，都先预览确认。 |
| [0047](decisions/0047-go-launcher.md) | 外链启动页 /go：倒数 10 秒自动打开，人与 AI 同一条路 | 已实施 | 新增 /go 启动页，倒数 10 秒自动打开，可停住或立即打开。 |
| [0048](decisions/0048-page-publishing.md) | 发布页 /pub：外部 AI 把 HTML 传进来，deck 负责挂出去 | 已实施 | 发布页落 .data/pages/<slug>/，单文件 HTML 上限 2MB，sandbox 隔离。 |
| [0049](decisions/0049-publish-tokens.md) | 发布专用令牌：给外部 AI 一把只能传页面的钥匙 | 已实施 | pub_ 前缀的发布专用令牌，只认上传接口。 |
| [0052](decisions/0052-inprogress-download-cards.md) | 「正在进行的」第三份账一直是死的：导入写错 + 异常被静默吞掉 | 已实施 | 修 from .config 为 from ..config，并让异常降级出声，恢复“正在进行的”第三份账。 |

### E SSO、多用户与认证（16 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0011](decisions/0011-multi-user.md) | 多用户：家里每人一个 deck 账号，进度各看各的 | 已实施 | deck 自建账号存 .data/users.json，PBKDF2 密码 + HMAC 会话 cookie。 |
| [0012](decisions/0012-sso-handoff.md) | 跨应用免登录：点卡片直接进应用，不再见登录框 | 已实施 | ABS 与 deck 同域，服务端代登录后把会话交给页面，点卡片免登录。 |
| [0014](decisions/0014-calibre-sso.md) | Calibre-Web 也免登录：一份签名 session cookie 的配方 | 已实施 | Calibre 用服务端代登录 + 签名 session cookie 注入的免登录配方。 |
| [0016](decisions/0016-moviepilot-sso.md) | MoviePilot 也免登录：JWT 塞进 localStorage["auth"] | 已实施 | MoviePilot 代登录后把 JWT 塞进 localStorage["auth"]。 |
| [0017](decisions/0017-one-stop-login.md) | 一站式登录：一张表说清每个应用怎么登录、怎么注入 | 已实施 | sso.py 的 APPS 表统一定义主机名、地址、注入方式、落点白名单与登录函数。 |
| [0018](decisions/0018-dsm-photos-drive.md) | DSM 系全家进表：Synology Photos / Drive | 已实施 | Photos/Drive 只加 AppSpec 两行，复用 browser_login 与 SYNO 会话名。 |
| [0019](decisions/0019-sso-dockge-lucky-fixes-octop-weknora-hermes.md) | 一站式登录补全：Dockge / Lucky 配方勘误 + Octop / WeKnora / Hermes 入表 + dsh 明确不做 | 已实施 | 修 Dockge/Lucky 配方，补 Octop/WeKnora/Hermes 入表，明确 dsh 不做。 |
| [0030](decisions/0030-personal-tokens.md) | 个人令牌与自助改密码 | 已实施 | 个人令牌（deck_ 前缀）可自助创建/吊销，改密码后旧会话失效。 |
| [0031](decisions/0031-device-member-switch.md) | 谁在用：一台设备记住多个成员 | 已实施 | deck_saved cookie 记住本设备登录过的多个成员，可切换。 |
| [0032](decisions/0032-password-reset.md) | 管理员重置密码：换密码就登出旧设备 | 已实施 | 会话加 session_epoch，管理员重置密码即让旧设备全部登出。 |
| [0053](decisions/0053-abs-auth-error-taxonomy.md) | ABS 代登录的错误分类一直是 NameError：漏掉的导入，与被替身盖住的真函数 | 已实施 | 补全 base 导入并移除盖住真函数的替身，让六条错误路径按设计分类。 |
| [0075](decisions/0075-music-page-auth.md) | 音乐页与 deck 登录绑定：页面本身也要过门 | 已实施 | GET /music 与 /music.html 在服务端校验 deck 会话，页面本身也要过门。 |
| [0077](decisions/0077-music-per-emby-user.md) | 音乐页按 deck 登录人取 Emby 账号的视角 | 已实施 | 音乐浏览接口加 user_id，按 deck 登录人取对应 Emby 账号视角。 |
| [0079](decisions/0079-emby-web-sso-not-pursued.md) | Emby Web 免登：查到底，决定不做 | 结论性放弃 | 查到底后结论性放弃 Emby Web 免登，保留首次输本人密码的兜底。 |
| [0080](decisions/0080-oidc-sso-not-adopted.md) | Emby 免登走 OIDC（Authelia + bridge）：试过，不采用 | 已放弃并完全清理 | Authelia + bridge 方案试过不采用，容器/规则/nginx 中转全部撤除。 |
| [0085](decisions/0085-security-boundaries.md) | P0 安全边界整改：Cookie 拆分、ABS 鉴权、登录限流、TLS 默认与公开面收敛 | 已实施（待人工验收） | deck_session 改 host-only，ABS 代理要登录，登录限流，DECK_INSECURE 默认关，/dl/ 与 OpenAPI 收敛。 |

### F 收藏、阅读与批注（10 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0015](decisions/0015-bookmarks-ai-summary.md) | 外网收藏变成真收藏夹，每条配一句 AI 摘要 | 已实施 | 外网收藏 = 内置默认 + 各人自己的，每条可生成一句 AI 摘要。 |
| [0099](decisions/0099-bookshelf-reading-records.md) | 看书模块：免登录诊断 + 个人书架 / 阅读记录 | 已实现（待评审/人工验收） | 不放宽 configured；只补 missing_config/health hint/文案；扩展现有 catalog_user_shelf，6 个按人隔离的书架路由；个人数据只写本站 SQLite，不写 Calibre；深链默认回退 /reader/。 |
| [0063](decisions/0063-kavita-reading-sso.md) | Kavita 网页读书入表：服务卡 + 免登录 + 8410 前置 | 已实施 | services.yaml 加 Kavita 卡，配免登录与 8410 前置。 |
| [0064](decisions/0064-readest-web-reader.md) | Readest 自建上位：网页阅读器，无登录直达，Kavita 当日下线 | 已实施 | Readest client-only 上位，无登录直达，Kavita 当日下线。 |
| [0065](decisions/0065-readest-full-stack-sync.md) | Readest 完整栈：自建账号与云同步（gotrue + kong + MinIO 单域名接入） | 已实施 | 接 gotrue + kong + MinIO 完整栈做自建账号与云同步。 |
| [0066](decisions/0066-readest-webdav-lightweight.md) | Readest 瘦身：拆掉 supabase 六容器，同步改走 DSM 原生 WebDAV | 已实施 | 拆掉 supabase 六容器，同步改走 DSM 原生 WebDAV。 |
| [0067](decisions/0067-readest-setup-preseed.md) | 服务端预置 Readest 的 WebDAV 配置（同域一键配置页 /setup） | 已实施 | 同源 /setup 页预置 Readest 的 WebDAV 配置，密码不落服务端。 |
| [0068](decisions/0068-readest-calibre-binding.md) | Readest 与 Calibre 的关联做扎实（OPDS 同源 + 预置） | 已上线 | Calibre OPDS 同源挂到读域名下，并预置进 Readest 设置。 |
| [0069](decisions/0069-foliate-reader-for-calibre.md) | Calibre-Web 换成 Foliate 阅读引擎（/folio 阅读页） | 已上线 | Calibre-Web 前置换成 Foliate 静态阅读页 /folio/，同源取书并注入入口按钮。 |
| [0070](decisions/0070-annotations-on-nas.md) | 划线与批注存到 NAS（而不是 Calibre 的库） | 已上线 | 划线与批注写 .data/annotations.json，经 Calibre 会话鉴权的 /folio-api/，不写 Calibre 库。 |

### G 音乐与播放器（12 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0039](decisions/0039-inpage-player.md) | 页面内播放器：音乐与有声书在首页原地听 | 已实施 | 底部极简播放条，有声书按轨连播、音乐单文件，不引前端构建链。 |
| [0040](decisions/0040-page-player-queue.md) | 页内播放器升级：队列 + 上一/下一条 + 出队面板 | 已实施 | 点任一“听的”卡片自动组队，支持上/下一条与出队面板。 |
| [0042](decisions/0042-player-lyrics.md) | 播放器歌词：Emby 音源内嵌 LRC，播放条上逐行显示 | 已实施 | 歌词只认 Emby 音源内嵌 LRC，经字幕端点取回后逐行显示。 |
| [0043](decisions/0043-player-history.md) | 播放器历史：deck 自己记「最近在听」 | 已实施 | 播放历史写 .data/plays.log，一行一条，只留最近 200 条。 |
| [0044](decisions/0044-player-resume.md) | 播放器续播：刷新页面 / 下次进来从上次的地方接着来 | 已实施 | 续播位置写 .data/resume.json，按 (src, ref, ep) 记录，最多 200 条。 |
| [0050](decisions/0050-player-response-shape.md) | 播放器解析接口的出门形状：上游地址与令牌不再交给浏览器 | 已实施 | player.resolve() 出门前用 _public_item() 白名单挑字段，上游令牌与内网地址不出门。 |
| [0051](decisions/0051-go-href-escaping.md) | `/go` 启动页的 href 要转义：deck 源上唯一的反射型注入口 | 已实施 | /go 的 href 用 html_escape 转义，堵住 deck 源上唯一的反射型注入口。 |
| [0072](decisions/0072-music-page.md) | 独立音乐页 `/music`：库浏览 + 复用既有播放器 | 已实施 | 新增独立 /music 页，库浏览并复用既有播放器，不改首页。 |
| [0073](decisions/0073-music-playlists.md) | 音乐页歌单：只读磁盘 m3u | 已实施 | 只读扫描 MUSIC_PLAYLIST_DIR 下的 m3u/m3u8，不建不改不删。 |
| [0074](decisions/0074-favorites-recent.md) | 收藏与最近播放：只写 deck 本地账 | 已实施 | 收藏与最近播放只写 .data/favorites.json，按 user 分开，不写 Emby。 |
| [0076](decisions/0076-homepage-music-card.md) | 首页加「音乐」卡片 | 已实施 | services.yaml 新增 music 卡片，指向 /music。 |
| [0078](decisions/0078-karaoke-lyrics.md) | 全屏歌词「神火模式」+ 修歌词读不到 | 已实施 | 前端改用后端 r.lines 渲染全屏歌词，修歌词读不到。 |

### H 前端、PWA、版式与安全出口（16 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0025](decisions/0025-pwa.md) | PWA：手机加到主屏，当全家的入口 | 已实施 | 加 manifest 与 Service Worker，手机可把 deck 加到主屏，scope 限定 /。 |
| [0054](decisions/0054-token-panel-id-collision.md) | 两个令牌面板撞了同一对 id：发布令牌那一格从来没工作过 | 已实施 | 两个令牌面板各自改 id，消除从未工作的发布令牌面板。 |
| [0055](decisions/0055-security-headers.md) | 安全响应头、`/api/sso-apps` 的登录门、cookie 的 `Secure`，以及内联事件属性里的 JS 串转义 | 已实施并部署 | 统一发 CSP/HSTS 等安全头，/api/sso-apps 要登录，cookie 加 Secure，内联 JS 串用 jsq 转义。 |
| [0056](decisions/0056-https-detection.md) | 公网请求怎么算「走了 TLS」：按公网域名认，不按 `X-Forwarded-Proto` 认 | 已实施并部署 | _is_https() 按公网 Host 认 TLS，不单独信 X-Forwarded-Proto。 |
| [0057](decisions/0057-magazine-frontend.md) | 前端改版：浅色杂志感（纸 + 墨 + 一条藏青），深色跟着重做 | 已实施并部署 | 前端改浅色杂志感，CSS 变量名不改只换值，深色做覆盖层。 |
| [0058](decisions/0058-mobile-layout.md) | 窄屏版式：问句框换行、播放条两行、弹层竖排 | 已实施并部署 | 窄屏下问句框换行、播放条两行、弹层竖排。 |
| [0059](decisions/0059-brief-at-page-end.md) | 今日简报收在页尾（问候留在报头） | 已部署 | 今日简报移到服务区之后、页脚之前，问候留在报头。 |
| [0060](decisions/0060-hide-sources-from-home.md) | 数据源面板撤出首页 | 已部署 | 数据源面板及其 JS/CSS 从首页撤出。 |
| [0061](decisions/0061-mobile-services-two-up.md) | 手机上的服务改两列 | 已部署 | ≤680px 服务目录改两列，只压服务目录。 |
| [0062](decisions/0062-mobile-three-up.md) | 手机上的服务与外网收藏改一行三个 | 已部署 | ≤680px 服务与外网收藏改一行三个竖排小格。 |
| [0071](decisions/0071-public-only-external-cards.md) | 公网入口只下发对外放开的服务卡片 | 已上线 | services.yaml 用 external: true 标记对外应用，公网入口只下发这些卡片。 |
| [0081](decisions/0081-subpath-app-host-matching.md) | 子路径应用被父应用吞掉：appOf 的域名匹配坑 | 已修 | appOf() 改为按完整主机名匹配，避免子路径应用被父应用吞掉。 |
| [0082](decisions/0082-service-address-policy.md) | 服务地址规则：内容走公网，管理走 Tailscale | 已生效 | 内容类走公网地址，管理类走 Tailscale 地址，services.yaml 统一。 |
| [0086](decisions/0086-frontend-es-modules.md) | 首页拆原生 ES modules，首屏合并为一次 bootstrap | 已实施 | index.html 拆出 web/js 模块，内联 onclick 改事件委托，首屏只打一次 /api/deck。 |
| [0088](decisions/0088-account-menu.md) | 账号菜单归个人，用户管理回后台 | 已实施 | #accMenu 移进 .pal；账号菜单只留个人操作，管理员走页头 #btnAdmin。 |
| [0094](decisions/0094-home-ask-deck-only-chat-frame.md) | 首页提问只由 Deck 回答，对话区改固定高度的两档滚动框 | 已实施（待主人验收） | 删 #askTarget 与 agent 署名，doAsk 固定 engine=deck；#chat 在 224px/448px 两档框内滚动，展开覆盖不顶走下方内容。 |

### I 通知与提醒（2 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0026](decisions/0026-notification-center.md) | 页面内通知中心（主动巡检，不往站外推） | 已实施 | lifespan 里跑主动巡检，事件写 .data/notifications.json，页面铃铛展示与已读。 |
| [0029](decisions/0029-reminders.md) | 提醒：一句话定个点，到点进铃铛 | 已实施 | 一句话定时间，存 .data/reminders.json，到点进铃铛。 |

### J 工程质量（8 条）

| 编号 | 标题 | 状态 | 一句话 |
|---|---|---|---|
| [0083](decisions/0083-normalization-cleanup.md) | 规范化整修：把「明显破的」修掉，并把测试基线拉回绿 | 已实施 | 修 24 个失败与九项不合规，测试基线回到绿；不改历史决策。 |
| [0084](decisions/0084-ci-quality-gates.md) | CI 质量门禁：pytest + ruff + 覆盖率记录 | 已采纳 | GitHub Actions 跑 pytest + ruff，覆盖率只记录；main 要求 PR 且 test/lint 必绿。 |
| [0084](decisions/0084-sqlite-state.md) | 状态文件迁移到 SQLite WAL | 已实施 | `.data/` 的 JSON/日志收进 SQLite，BEGIN IMMEDIATE 写事务、迁移/备份恢复。 |
| [0087](decisions/0087-api-layering.md) | API 分层：routers / services / Pydantic 契约 / 统一错误信封 | 实施中（待人工验收） | main.py 只装配；api→services→repository/adapters→core；写请求模型、具名响应模型、统一错误信封与 OpenAPI 登录门。 |
| [0091](decisions/0091-unified-account-mapping.md) | 统一账号映射：一张表、状态机与能力矩阵 | 实施中（待人工验收） | 复用 bindings 表加 4 列；绑定写齐 remote_id/token_user_id；账号中心 5 行 + 状态/能力/共享/审计；移除 internal_url；真实验证并发。 |
| [0092](decisions/0092-reader-krea-alias.md) | 看书（Krea）与 reader 的别名边界 | 实施中（待人工验收） | Krea 暂等于 reader/七小书；账号沿用 calibre、展示 key=reader；独立 Krea 需 URL/认证/源码，否则 R3 UI 阻塞。 |
| [0093](decisions/0093-service-endpoint-config.md) | 服务地址配置：Settings 与 services.yaml 的职责 | 实施中（待人工验收） | 必需服务地址从 Settings 解析；新增 READER/KREA/TING/POD/QB_PUBLIC 键；删 bindcheck/reader/ting/CW 硬编码；健康状态结构化。 |
| [0095](decisions/0095-node-test-input-type.md) | 前端 Node 测试改用 `--input-type=module` | 已实施（待主人验收） | Node 26 移除 `--experimental-default-type`；5 个前端测试文件改用 Node 22+ 都支持的 `--input-type=module`。 |

## 6. 维护规则

- 新增 / 移动 ADR、改变分层或数据文件时，同一次改动更新本索引；不允许索引与 ADR 脱节。
- 新 ADR 用下一个未占用编号；`0035` 空缺，不复用、不补号。
- 本文件只做导航；与 ADR 冲突时以 ADR 为准。

## 7. 链接检查

提交前在仓库根执行（或放进后续独立工作项做成测试）：

```bash
uv run python - <<'PY'
import re
import sys
from pathlib import Path

spec = Path("spec")
arch = (spec / "architecture.md").read_text(encoding="utf-8")
links = [x.split("#", 1)[0] for x in re.findall(r"\]\(([^)]+)\)", arch)]
missing = []
for link in links:
    if not link or link.startswith(("http://", "https://", "mailto:")):
        continue
    if not ((spec / link).exists() or Path(link).exists()):
        missing.append(link)
adrs = {p.name for p in (spec / "decisions").glob("*.md")}
indexed = {Path(x).name for x in links if "decisions/" in x}
not_indexed = sorted(adrs - indexed)
print("missing links:", missing)
print("ADRs not indexed:", not_indexed)
sys.exit(1 if missing or not_indexed else 0)
PY
```

期望输出：`missing links: []`、`ADRs not indexed: []`。
