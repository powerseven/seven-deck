# 0089 · 媒体知识库接入：统一 Catalog、增量同步与只读问答（提案）

- 状态：**已被 [0098](0098-family-wiki.md) 修订（本文保留历史提案正文；实现与最终口径看 0098）**
- 日期：2026-12-06
- 分类：数据格式 / 检索 / 行为
- 交叉链接：[0001](0001-architecture.md)（分层与适配器隔离）、[0005](0005-internal-vs-public.md)（取数内网 / 输出公网）、[0007](0007-search-tools.md)（跨库搜索与 `SearchHit`）、[0008](0008-write-tools.md)（写操作预览确认）、[0011](0011-multi-user.md)（deck 多账号与绑定）、[0020](0020-phase3-semantic-search.md)（WeKnora 索引）、[0021](0021-semantic-hybrid-fast-path.md)（hybrid 快路）、[0037](0037-ask-agent-routing.md)（开放问题路由）、[0038](0038-moviepilot-download.md)（找片/下载）、[0045](0045-ai-first-home.md)（问答为核）、[0050](0050-player-response-shape.md)（上游令牌不出门）、[0077](0077-music-per-emby-user.md)（按人取 Emby 视角）、[0084](0084-sqlite-state.md)（SQLite 状态库）、[0085](0085-security-boundaries.md)（安全边界）、[0087](0087-api-layering.md)（API 分层）。

> 本文是**设计提案**，不是已采纳的决策。里面的表名、接口名、字段名都可在实现前调整；
> 但“只读、按人鉴权、不把上游字段/令牌带出去、单源失败不拖垮整页”四条边界不应调整。

## 1. 调研结论

### 1.1 首页 AI 助手入口与调用链

- 页面入口在 `web/index.html` 的 `#mod-ask`：输入框 `#ask`、可选的 `#askTarget`（问哪个 agent）、建议芯片 `#chips`、对话区 `#chat`。
- `web/js/ask.js` 的 `doAsk()`：
  - 默认走 deck 自己：`POST /api/ask`，body `{text}`；
  - 选了 agent 时走 `POST /api/agents/chat`（流式），这条是 Hermes / Octop 的 bot 对话，不经过 deck 的工具层。
- `src/seven_deck/api/deck.py` 的 `api_ask()`：认 deck session / 个人令牌，或认 `MCP_TOKEN`（只有 `MCP_TOKEN` 按管理员缺省处理），然后调 `services/deck.ask()`。
- `src/seven_deck/ask.py` 是三段式：
  1. `parse_intent()` 规则认意图；`ask_rules()` 直接调工具；
  2. 规则认不出、且配了 `ASK_AGENT`，先交给 Hermes / Octop；
  3. 再交给 deck 自己的 LLM（`ask_llm()`），工具定义来自 MCP server；
  4. LLM 没配、401、超时、报错，全部退回规则层。
- 当前助手**不是只读的**：它的工具集里同时有 `search_library`、`search_downloads`、`add_download`、`set_emby_progress`、`mark_emby_watched`、`mark_emby_favorite`、`set_torrent_paused`、`add_stack`、`publish_page`。写工具在页面上仍然走“先预览、点确认才写”（[0008](0008-write-tools.md)、[0009](0009-page-ask.md)）。
- `LLM_SYSTEM` 的系统提示目前明确教模型“找片/下载/改状态”怎么调工具，所以**不能靠改一句提示词就得到只读媒体助手**；必须用独立的工具白名单 / 独立入口。

### 1.2 已有媒体、检索与下载对接

| 能力 | 代码 | 配置 | 现状与约束 |
|---|---|---|---|
| Emby 影视 | `adapters/emby.py`：`run()` 续播、`search()` 关键词、`list_items()` 全库清单 | `EMBY_URL` / `EMBY_API_KEY` / `EMBY_USER_ID` / `EMBY_PUBLIC_URL` | `list_items()` 目前只取 `Movie,Series,Episode`，`Limit=2000`，字段只有 `Overview/Genres/ProductionYear`；没有演员、标签、评分、分页。音乐有 6010 首，若纳入必须分页。 |
| Audiobookshelf | `adapters/abs.py`：进度、`search()`、`list_items()` | `ABS_URL` / `ABS_API_KEY` / `ABS_USER_ID` / `ABS_ROOT_API_KEY` / `ABS_PUBLIC_URL` | `list_items()` 已拉全部库的条目，作者/丛书来自 `media.metadata`；搜索覆盖书与播客单集。读进度必须落到具体 ABS 用户（[0003](0003-resume-contract.md)、[0053](0053-abs-auth-error-taxonomy.md)）。 |
| Calibre | `adapters/calibre.py`：统计、`search()`、`list_items()` | `CALIBRE_METADATA_DB` / `CALIBRE_APP_DB` / `CALIBRE_URL` / `CALIBRE_PUBLIC_URL` | 直接只读 `metadata.db`；`list_items()` 只有书名+作者，简介留空；`/book/{id}` 需要 Calibre-Web 会话，封面也可能跳登录页（[0007](0007-search-tools.md)、[0014](0014-calibre-sso.md)）。 |
| 语义检索 | `search.py`、`library.py`、`adapters/weknora.py` | `WEKNORA_URL` / `WEKNORA_API_KEY` | 已把三库清单同步进 WeKnora 的 `deck-library`，用 `deck-item::来源::id::显示名` 做回指；`search_semantic()` 走单库 hybrid-search，阈值 0.60（[0020](0020-phase3-semantic-search.md)、[0021](0021-semantic-hybrid-fast-path.md)）。 |
| 找片/下载 | `adapters/moviepilot_dl.py`：`search()` / `add()`；`adapters/qbittorrent.py`：种子清单 / 暂停恢复 | `MP_URL` / `MP_USER` / `MP_PASSWORD`、`QB_URL` / `QB_USERNAME` / `QB_PASSWORD` | 找片是只读；`add_download`、`set_torrent_paused` 是写，默认只预览（[0038](0038-moviepilot-download.md)、[0008](0008-write-tools.md)）。下载器不是媒体元数据源，最多提供“是否已在下载/做种”的状态。 |
| 统一身份 | `users.py`、`services/accounts.py`、`vault.py` | deck 账号 + vault 中的应用凭据 | 每个 deck 账号有 `bindings.emby` / `bindings.abs`，以及 `visibility`（模块与服务白名单）。`/api/ask` 会把当前人的 binding 传下去；MCP 入口永远是管理员缺省视角（[0011](0011-multi-user.md)）。 |
| Krea | **仓库里没有** | **没有** | `services.yaml`、`.env.example`、`adapters/`、`spec/recon/` 里都没有 Krea 的痕迹。最接近的是已下线的 Kavita（[0063](0063-kavita-reading-sso.md)、[0064](0064-readest-web-reader.md)）和现在的 Readest / Calibre。 |

### 1.3 现状缺口

1. **没有统一 Catalog**：三库各有自己的 `list_items()` 形状，字段深度不同；Emby 没有演员/标签，Calibre 没有简介，ABS 没有统一的“主演”概念。做“谁演的/哪年/什么类型/类似什么”时只能各查各的。
2. **没有稳定主键与 ACL**：`source + id` 只在各自库里成立；没有“这个条目对哪个 deck 用户可见”的第一等表达。
3. **没有增量游标**：现在语义索引是一次性全量 diff；搜索是每次实时打三个库。量大后（尤其 6010 首歌）会拖慢。
4. **语义索引与权限脱节**：`deck-library` 是共享知识库；WeKnora 的 hybrid-search 不认 deck 用户。搜到条目后再过滤，可能过滤掉太多，也可能把无权内容的标题带进上下文。
5. **Krea 未确认**：不能替主人假设它的 API 形态。

## 2. 目标与非目标

### 目标

- 建一份**只读**的统一媒体目录（Catalog），覆盖 Emby、ABS、Calibre，并为 Krea 预留来源接口。
- 支持**增量同步**：日常只拉变化，定期做全量对账；单源失败保留旧数据并标出“过期”。
- 检索分三层：**结构化查询**答“有什么/在哪里/几部/谁演的/哪年”，**关键词/FTS**答“名字大概是什么”，**语义检索**答“类似/讲什么/推荐”。
- 站内资源问题返回**条目 + 可点的公网直达链接 + 封面**；通用问题走现有 LLM/agent 问答；媒体知识入口**不提供编程、下载、执行、写入**能力。
- 只返回当前 deck 用户有权访问的内容；权限与现有 deck 账号 / 应用绑定 / 服务可见性一致，不另建账号体系。
- 不引入新的外部依赖和付费服务；尽量复用现有适配器、SQLite 状态库和 WeKnora。

### 非目标（本提案明确不做）

- 不做媒体文件的下载、转码、刮削、删除、改名、刷新元数据。
- 不做编程、执行命令、起容器、发布页面等写动作。
- 不做新的账号 / 登录 / OAuth；继续用 deck 账号 + vault 绑定。
- 不替换现有 `/api/ask` 的写工具与下载流程；本提案只新增只读媒体知识能力。
- 不在本期做 front-end 大改版；最多在现有问句框加一个“找媒体”入口或芯片。
- 不保证“点开即播/即读”：链接只落到条目详情页，播放/阅读仍由各应用自己决定。

## 3. 统一 Catalog 数据结构

### 3.1 设计原则

1. **元数据共享，权限与个人状态分开存**。`catalog_items` 只存“这个东西是什么”；“谁能看”“我看过没有”放辅助表。否则同一部电影会因每个用户复制一份，同步立刻失控。
2. **来源字段只在适配器里出现**。`catalog_items` 使用统一字段名；Emby 的 `Overview`、ABS 的 `media.metadata.authorName`、Calibre 的 `books_authors_link` 都在 `adapters/` 内被翻译掉（硬规则 2）。
3. **稳定 ID**：`catalog_id = "<source>:<kind>:<source_item_id>"`，例如 `emby:movie:123`、`abs:book:8722dc33-...`、`calibre:book:44`。`source_item_id` 保留原值，便于回写/回链；对外的卡片只暴露 `catalog_id` 和链接，不暴露上游令牌或内网地址。
4. **软删除**：源里消失的条目标 `status=missing`，超过保留期再标 `deleted`；不硬删，避免历史链接、收藏、搜索结果突然断掉。
5. **可重放**：同一条目重复同步结果一致；`metadata_hash` 不变就不更新，也不重推 WeKnora。

### 3.2 `CatalogItem` 字段

| 字段 | 类型 | 说明 / 来源 |
|---|---|---|
| `catalog_id` | str | 稳定主键，`source:kind:source_item_id` |
| `source` | str | `emby` / `abs` / `calibre` / `krea`（待定）/ 未来来源 |
| `source_item_id` | str | 上游条目 id |
| `source_server_id` | str | Emby 的 `ServerId` 等；只用于拼深链，不单独暴露 |
| `kind` | str | `movie` / `series` / `episode` / `audiobook` / `podcast` / `podcast_episode` / `book` / `music` / `generated_asset` |
| `title` | str | 显示标题 |
| `original_title` | str | 原名（有则填） |
| `sort_title` | str | 排序名 |
| `subtitle` | str | 副题/系列/集号等展示用短句 |
| `year` | int/null | 年份 |
| `release_date` | str/null | ISO 日期；源没有就空 |
| `overview` | str | 简介；Emby `Overview`、ABS `description`、Calibre 当前留空（后续可读 `comments` 表，需实测） |
| `contributors` | list | `{role, name, source_person_id}`；role 至少 `actor` / `director` / `author` / `narrator` / `artist` / `composer` |
| `series` | object/null | `{name, sequence}`；剧集/丛书共用 |
| `genres` | list[str] | 类型，如科幻、纪录片 |
| `tags` | list[str] | 标签/关键词，如赛博朋克、4K、粤语 |
| `rating` | object | `{community, official, content}`；没有就空，不编 0 |
| `runtime_sec` | int/null | 时长；书可以空 |
| `language` | str | 语言 |
| `region` | str | 地区 |
| `publisher` | str | 出版社/厂牌/发行方 |
| `identifiers` | object | `isbn` / `imdb` / `tmdb` / `tvdb` / `asin` 等；用于跨源去重 |
| `cover_url` | str | 公网封面直链；Calibre 可能需会话，前端按现有方式降级 |
| `deep_link` | str | 公网直达条目详情页；规则见 §3.4 |
| `library_ids` | list[str] | 条目所属源库 id；权限过滤用，不直接给前端 |
| `availability` | str | `available` / `missing` / `deleted`；与软删除一致 |
| `source_rev` | str | 上游修订标识（如 `last_modified` / `updatedAt`）；没有就空 |
| `metadata_hash` | str | 统一字段的 SHA-256；用于幂等与增量 |
| `synced_at` | str | 本地最后同步时间（UTC） |
| `status` | str | `active` / `missing` / `deleted` |

对外返回的 `CatalogItemView` 只取展示需要的字段，并额外带：

- `visibility`：`shared` / `role` / `user` / `library`，表示**当前请求者为什么能看见**；不返回其他人的 ACL。
- `freshness`：`live` / `cached` / `stale`，让页面知道“这条可能不是最新”。
- `matched_by`：`exact` / `structured` / `keyword` / `semantic`，便于解释结果。

### 3.3 辅助表

```text
catalog_items           # 主表，字段见 §3.2
catalog_contributors    # catalog_id, role, name, source_person_id
catalog_tags            # catalog_id, tag, kind(genre|tag|keyword)
catalog_libraries       # catalog_id, source, library_id
catalog_acl             # catalog_id, principal_type, principal_id
catalog_user_libraries  # deck_user_id, source, library_id, source_user_id, refreshed_at
catalog_sync_state      # source, cursor, last_run_at, last_ok_at, last_error
catalog_user_state      # 可选：user_id, catalog_id, progress, finished, favorite, last_seen
catalog_fts             # FTS5 虚表；title/aliases/contributors/tags/overview
```

- `catalog_acl.principal_type`：`everyone` / `role` / `user` / `source_library`。
  `principal_id` 对应 `admin|member`、deck 用户 id、或 `emby:<library_id>`。
- `catalog_user_libraries` 是“当前用户在某来源能看哪些库”的短缓存；绑定变化或 TTL 到期就重取。不要把 ACL 算一次永久存死。
- `catalog_user_state` 不是本期必需。进度/收藏继续以各源为准，查询时按需叠加；目录本身不复制用户状态，避免和 Emby/ABS 的真账打架。

### 3.4 ID、链接与封面规则

- **ID**：`catalog_id` 只用于 deck 内部与搜索结果去重；写操作仍用各源原来的 `item_id`，不把 `catalog_id` 直接交给现有写工具（避免“目录 id”和“上游 id”混用）。
- **深链**：必须用 `*_PUBLIC_URL` / `services.yaml` 的对外地址，不能用内网地址（[0005](0005-internal-vs-public.md)）。
  - Emby：`/web/index.html#!/item?id=<id>&serverId=<server_id>`，落详情页，不自动开播；
  - ABS：`/audiobookshelf/item/<libraryItemId>`；
  - Calibre：`/book/<book_id>`，需要 Calibre-Web 会话，前端按 [0021](0021-semantic-hybrid-fast-path.md) 的 `onerror` 方式降级；
  - Krea：等主人确认来源后再定，不先编。
- **封面**：`cover_url` 只存公网直链；Emby/ABS 可直接取，Calibre 可能跳登录页。需要稳定封面时再加 deck 封面代理，本期不强制。
- **令牌/内网**：任何上游令牌、内网 IP、`X-Emby-Token` 都不进 `CatalogItem`、日志或模型上下文（[0050](0050-player-response-shape.md)、[0085](0085-security-boundaries.md)）。

## 4. 从 Emby、ABS、Krea 增量同步

### 4.1 通用流程

每条来源按同一顺序执行：

1. **取游标**：`catalog_sync_state.cursor`。首次为空，做全量。
2. **拉变化**：优先用来源自己的“自某时间后更新”参数；没有就拉全量或重叠窗口，再在本地按 `source_rev` / `metadata_hash` 去重。
3. **归一化**：适配器把上游字段翻译成 `CatalogItem`；未知字段丢弃，不把原始 JSON 塞进主表。
4. **算哈希**：`metadata_hash = sha256(规范化字段)`；相同就只更新 `synced_at`，不写业务字段，也不重推语义索引。
5. **写 ACL**：更新 `catalog_libraries` / `catalog_acl`；权限来源拿不到时**不猜**，默认按“不可见”处理（fail closed），并在同步状态里记原因。若某个来源（例如 ABS 用户对象不返回库清单）只能做“绑定即可见全部”的粗粒度，必须把它记为**显式例外**并在开放问题里让主人确认，不能冒充细粒度 ACL。
6. **对账删除**：日常增量不判断“消失”；每天做一次全量 ID 对账，源里没有的标 `missing`，保留期后标 `deleted`。
7. **语义索引**：只把 `metadata_hash` 变化的条目加入待更新队列；复用现有 `library.py` 的 diff 规则，只动 `deck-item::` 前缀，绝不碰 WeKnora 里其他知识库（[0020](0020-phase3-semantic-search.md)）。
8. **留状态**：`last_run_at` / `last_ok_at` / `last_error`；单源失败不改变其他源，也不把已有条目清空（硬规则 3）。

并发控制用状态库的 `jobs` 表或 `runtime_state` 做单飞锁；MCP stdio、Web、巡检三个写者已经在用 SQLite WAL（[0084](0084-sqlite-state.md)），不要再开一套。

### 4.2 Emby

- **全量**：`GET /Users/{uid}/Items`，`Recursive=true`，`IncludeItemTypes=Movie,Series,Episode`（音乐另开一档），`Fields=Overview,Genres,ProductionYear,People,Studios,OfficialRating,CommunityRating,RunTimeTicks,Tags,ProviderIds,ImageTags`；用 `StartIndex` + `Limit` 分页，不能用单次 `Limit=2000`。
- **增量**：优先用 Emby 的“自某时间后保存”参数（如 `MinDateLastSaved`，**需真机实测确认字段名与行为**）；不可用就按 `DateCreated` 取最近重叠窗口（例如 2 天）再本地去重，每天全量对账一次。
- **用户视角**：读目录时按当前用户绑定的 Emby user id 调 `/Users/{uid}/Items`，让 Emby 的库权限参与过滤；管理员/未绑定时才退回 `EMBY_USER_ID` 缺省视角，并在响应里标 `view=default`。
- **演员/导演**：来自 `People` 字段（`Type=Actor/Director/...`）；`People` 是否随列表接口返回需实测，若不行则对变化的条目补一次 `/Items/{id}` 详情。
- **音乐**：6010 首歌，建议 Phase B 再纳入；要纳入就必须分页 + 只取 `Audio`，不要和影视混在一个 2000 条请求里。

### 4.3 Audiobookshelf

- **全量**：`GET /api/libraries` → 每个库 `GET /api/libraries/{id}/items?limit=0&minified=1`；当前 179 本书，全量很便宜。
- **字段**：`media.metadata` 的 `title` / `subtitle` / `authors[]` / `authorName` / `narrators[]` / `series[]` / `genres[]` / `description` / `publishedYear` / `isbn`；封面统一用 `/api/items/{id}/cover`，不用本地 `coverPath`。
- **增量**：若条目对象带 `updatedAt` / `lastUpdate`，按它做游标；没有就全量拉（量小可接受），每天对账。不要用 `mediaProgress` 当元数据游标，它是用户状态。
- **权限**：ABS 的管理员 key 能看到所有库；成员可见性要用该成员自己的 ABS 用户信息（`libraries` / `permissions.accessAllLibraries`）计算。若当前版本的用户对象不返回库清单，Phase A 只能二选一：按 §10 的 Q5 接受“绑定即可见全部”的粗粒度，或对该源 fail closed（成员只看显式共享条目）。**不能假装已经做了细粒度 ACL**。
- **播客**：单集数量大（2925），Phase A 先不把单集铺进目录；播客节目可以先作为 `podcast` 条目，单集检索后续再开。

### 4.4 Calibre

- **全量/增量**：只读 `metadata.db`；`books` 表有 `last_modified` / `timestamp`，可用 `last_modified > cursor` 做增量，223 本书全量也不贵。
- **字段**：`books.title` / `sort` / `pubdate` / `series_index`；作者走 `books_authors_link` → `authors.name`；丛书走 `series.name`；标签走 `tags` 关联表；简介当前不读（`list_items` 已知留空），后续可试 `comments` 表，但必须先实测这台机器的 schema。
- **阅读状态**：`app.db` 的 `book_read_link` 是**某个 Calibre-Web 用户**的状态，不是目录元数据；不要混进 `catalog_items`。需要“我读没读过”时再按 deck 用户映射去查。
- **权限**：`metadata.db` 本身没有 deck 用户概念。Phase A 用 deck 的 `visibility`（是否能看 `reader` / `calibre` 服务）做粗门；如果 Calibre-Web 里有按用户/标签的限制，后续再从 `app.db` 或会话侧接，不能假设“书库全共享”。

### 4.5 Krea（待定来源）

仓库目前没有 Krea 的适配器、配置或侦察记录，所以本设计**不为它假设 API**。实现前先由主人确认它是哪一类系统：

- **如果是 Kavita / 另一个媒体库**：按 §4.1 的 `CatalogSource` 接口接，字段与 Emby/ABS 同构；Kavita 的旧接入见 [0063](0063-kavita-reading-sso.md)，但该线已在 [0064](0064-readest-web-reader.md) 下线，不能直接复用旧部署假设。
- **如果是 krea.ai 这类生成平台**：它更可能是“作品/资产”而不是“媒体库”。那就用 `kind=generated_asset`，只同步标题/提示词/模型/创建时间/缩略图/资产链接；不做播放、不做下载、不做写操作，也不和 Emby/ABS 的条目混排。
- **如果它根本没有只读 API**：不纳入 Catalog，最多保留一个外链卡片；不要用爬虫或浏览器自动化绕。

### 4.6 与 WeKnora 索引的关系

- 继续用 `deck-library`，不新建第二套向量库；文档标题仍用 `deck-item::<source>::<id>::<显示名>`，保证语义命中能回到 `catalog_id`。
- 文档正文从“标题 + 简介 + 年份/类型”扩成“标题 + 别名 + 作者/主演/旁白 + 类型 + 标签 + 简介 + 年份 + kind”；**不要**放用户进度、收藏、私人笔记。
- 只对 `metadata_hash` 变化的条目做 create/update；删除只处理 `deck-item::` 前缀的陈旧文档；沿用 [0020](0020-phase3-semantic-search.md) 的预览 / apply / 复查 / 审计四件套。
- 语义索引是“缓存”，不是事实源：索引没建好、同步失败、文档解析中，查询都要能退回结构化/FTS。

## 5. 检索分层

### 5.1 第一层：结构化查询（“有什么 / 在哪里”）

适合明确条件：

- 来源：`source=emby|abs|calibre|krea`
- 类型：`kind=movie|series|episode|audiobook|book|podcast|music`
- 年份/年代：`year>=2020`、`year between 1990 and 1999`
- 类型/标签：`genre=科幻`、`tag=赛博朋克`
- 人：`contributor=基努·里维斯`、`role=actor|director|author|narrator`
- 系列：`series=黑客帝国`
- 语言/地区/评分/可借状态
- 排序：最近添加、年份、标题、评分；分页与总数。

实现：白名单字段 → 参数化 SQL（绝不拼用户原始 SQL）。返回 `count`、`items`、`facets`（可选：类型分布、年份分布、来源分布）。这一层负责“库里到底有没有、有几部、在哪”。

### 5.2 第二层：关键词 / FTS（“名字大概是什么”）

- 对 `title` / `original_title` / `sort_title` / `contributors.name` / `tags` / `overview` 建 FTS5；中文优先用 `tokenize='trigram'`（SQLite 3.34+），不支持就退回 `LIKE` + 归一化。
- 精确标题/前缀命中优先；同分时按来源、年份、是否有封面排序。
- 这一层不依赖外部服务，永远可用；它也是语义检索失败时的兜底。

### 5.3 第三层：语义检索（“用自然语言找相关资料”）

- 复用 WeKnora 单库 `hybrid-search`（[0021](0021-semantic-hybrid-fast-path.md)），阈值沿用 0.60 左右；一次回 ~50 条候选，deck 侧再截断。
- 适合：“像《黑客帝国》那样的”“讲二战后重建的书”“有没有轻松一点的有声书”“关于量子力学的纪录片”。
- **权限后过滤**：语义层不认 deck 用户，所以 deck 必须多取（例如 3×limit），按 `catalog_acl` / `catalog_user_libraries` 过滤后再截断；如果过滤后不足，明确说“只找到这些”，不把被过滤条目的标题/简介带进回复。
- **失败降级**：索引未建、同步中、WeKnora 超时/未配置 → 退回 FTS，并在响应里给 `degraded` / `mode_note`，不假装语义命中。
- **不把语义分当事实**：分数只用于排序；回答里的事实（年份、作者、在哪）仍以 Catalog 字段为准。

### 5.4 合并与排序

建议顺序：

1. 精确标题 / 外部 id 命中；
2. 结构化条件命中；
3. FTS 关键词命中；
4. 语义命中。

按 `catalog_id` 去重；同一条目多路命中取最高优先级并保留 `matched_by`。默认每个来源最多 N 条，避免 Emby 621 部电影把 ABS/Calibre 挤没。返回 `mode`（`structured` / `keyword` / `semantic` / `mixed`）和 `degraded` 原因。

## 6. 用户提问的路由

### 6.1 入口选择

**推荐 Phase A 用独立只读入口**：`POST /api/catalog/ask`（或 `/api/ask` 加 `scope=media`，但服务端必须换成独立工具白名单）。原因：

- 现有 `/api/ask` 的 `LLM_SYSTEM` 明确包含写工具和下载工具；只改提示词不可靠；
- 独立入口可以在服务端硬性只挂 `search_catalog` / `get_catalog_item` / `catalog_facets` 三个只读工具，模型想调写工具也没有；
- 现有写操作/下载流程保持原样，不会被媒体知识改造误伤。

Phase B 若主人希望“一个框问所有”，再让前端按意图把媒体问题发给 `/api/catalog/ask`，其余问题仍走 `/api/ask`；不要为了统一入口把两套工具混进一个模型上下文。

### 6.2 路由表

| 用户说法 | 走哪条 | 返回 |
|---|---|---|
| “有没有《三体》”“三体在哪” | 精确/结构化 + FTS | 条目卡 + Calibre/ABS 链接 |
| “2020 年以后的科幻电影有哪些” | 结构化 | 列表/计数 + 链接 |
| “基努·里维斯演过什么” | 结构化（contributor=actor） | 列表 + 链接 |
| “像《黑客帝国》那样的片子” | 语义 | 语义候选 + 链接，标注“按意思找” |
| “这本书讲什么” | 先取 Catalog `overview`；没有就说没有 | 简介 + 链接；不编造 |
| “今天天气怎么样” | 通用问答（现有 LLM/agent） | 普通回答，不查 Catalog |
| “帮我下载这部片” | 媒体知识入口拒绝 | “我只做媒体库查询；下载请走现有找片流程” |
| “把这部标记为已看” | 媒体知识入口拒绝 | 指向现有 `/api/ask` 的预览确认流程，不自动执行 |
| “帮我写个脚本/执行命令” | 拒绝 | 明确说明不在能力范围 |

### 6.3 回答形状

建议返回：

```json
{
  "ok": true,
  "reply": "找到 3 条……",
  "mode": "semantic",
  "cards": [
    {
      "catalog_id": "emby:movie:123",
      "title": "黑客帝国",
      "subtitle": "1999 · 科幻",
      "deep_link": "https://emby.example/...",
      "image_url": "https://emby.example/...",
      "source": "emby",
      "matched_by": "semantic"
    }
  ],
  "citations": [
    {"source": "emby", "title": "黑客帝国", "deep_link": "..."}
  ],
  "degraded": [],
  "freshness": "cached"
}
```

- `reply` 只写工具/Catalog 给出的事实；不确定就说“库里没有/我不确定”。
- `cards` 可直接复用现有前端封面卡渲染；`deep_link` 必须是公网地址。
- `citations` 用于“这句话从哪条来”，不把上游原始 JSON 或字段名倒给用户。
- 没有命中就直说“库里没有”，可给“换个说法/去外站搜”的建议，但**不自动**发起外部搜索或下载。

### 6.4 明确不做写操作

- 媒体知识工具集里**没有** `add_download`、`set_emby_progress`、`mark_emby_watched`、`mark_emby_favorite`、`set_torrent_paused`、`add_stack`、`publish_page`。
- 服务端做**工具白名单**，不是靠系统提示；模型即使编出工具名也调不到。
- 现有 `/api/ask` 的写工具不删、不改；两条入口的边界在文档和测试里写清楚。
- 若未来合并入口，写意图仍必须走现有“预览 → 页面确认 → 审计”，并且媒体知识工具永远只读。

## 7. 权限：只返回当前用户能看的内容

### 7.1 身份来源

- **deck 账号**：`users` 表 + `deck_session`；管理员/成员角色；`visibility` 管模块与服务白名单。
- **应用绑定**：`bindings.emby` / `bindings.abs` 是源用户 id，不是密码；vault 里可能还有代登录令牌（[0011](0011-multi-user.md)、[0012](0012-sso-handoff.md)）。
- **MCP / token**：`/mcp` 协议入口只认 `MCP_TOKEN`，没有“某个成员”的上下文，沿用 [0011](0011-multi-user.md) 的“管理员缺省视角”（[0006](0006-mcp-readonly.md)）。页面 `/api/ask` 里的个人令牌（`deck_`）会先被 `current_user()` 解析成具体成员，因此仍按该成员的 binding 走；不要把两种情况混成一句“token 都是管理员”。

### 7.2 来源 ACL

| 来源 | 做法 | 未绑定/未知时 |
|---|---|---|
| Emby | 用绑定用户的 id 调 `/Users/{uid}/Items`，让 Emby 库权限参与；管理员可用缺省账号 | 成员未绑定 → 建议**不返回该源**（fail closed）；管理员 / MCP token → 缺省视角并标 `view=default` |
| ABS | 用当前用户的 ABS 用户信息算可见库；目录条目带 `library_ids` 过滤 | 成员未绑定 → 建议不返回；若 ABS 用户对象不提供库清单，Phase A 只能按 Q5 显式选择“绑定即可见全部”的粗粒度，或 fail closed；不能默认冒充细粒度 |
| Calibre | `metadata.db` 没有 deck 用户；Phase A 用 deck 的 `visibility` 粗门 | 不能假装有细粒度权限；若主人要求严格隔离，需另接 Calibre-Web 的用户/标签限制 |
| Krea | 未知；默认只做 `shared`，且需主人确认 | 未确认前不返回任何 Krea 内容 |

### 7.3 语义检索的 ACL

- 语义索引是共享的，查询结果必须在 deck 侧按 `catalog_acl` / `catalog_user_libraries` 再过滤。
- 多取候选（例如 3×limit），过滤后不足就如实说“只找到这些”；不要把被过滤条目的标题、简介、封面放进模型上下文。
- 如果过滤比例长期很高（说明索引里大部分内容对该用户不可见），应优先退回结构化/FTS，而不是继续用共享语义索引——这也是开放问题里“是否按角色拆 KB”的依据。

### 7.4 WeKnora 本身的可见性

`deck-library` 是 WeKnora 里一个真实知识库。WeKnora 已入 SSO 表（[0019](0019-sso-dockge-lucky-fixes-octop-weknora-hermes.md)），如果家庭成员能登录 WeKnora 并打开这个库，就能绕过 deck 看到全部文档。实现前必须二选一：

1. 把 `deck-library` 限制为 deck 服务账号可见（需要确认 WeKnora 是否支持库级权限）；
2. 不把“只对部分人可见”的条目放进共享 KB，或按角色拆 KB。

在这件事确认前，**不能把 WeKnora 共享库当成安全的权限边界**。

### 7.5 缓存

- 目录查询缓存 key 至少包含 `deck_user_id + role + binding_hash`；绑定/可见性变更后换 key。
- 语义候选缓存同样不能跨用户复用；FTS/SQL 结果可以按查询条件缓存，但返回前仍要过 ACL。
- 现有 `snapshot.binding_key()` 是同一思路；不要另造一套“全局缓存 + 查询时过滤”的默认路径。

## 8. 推荐的最小可行技术栈与扩展点

### 8.1 技术栈（不新增外部依赖）

- **Web/API**：现有 FastAPI + `api/` router + `schemas/` Pydantic 契约 + `services/`（[0087](0087-api-layering.md)）。
- **存储**：现有 SQLite WAL（`.data/deck.db`，[0084](0084-sqlite-state.md)）；新增 `migrations/0002_catalog.sql`。8k 级条目对 SQLite 很小，不需要独立数据库。
- **全文检索**：SQLite FTS5（优先 trigram；不可用则 `LIKE` 兜底），不引入 Elasticsearch/Meilisearch。
- **语义**：复用 WeKnora `deck-library` + BGE-M3 hybrid-search（[0020](0020-phase3-semantic-search.md)、[0021](0021-semantic-hybrid-fast-path.md)），不自建向量库、不在 deck 进程跑嵌入模型。
- **模型**：复用现有 OpenAI 兼容 `LLM_*`；只做“把检索结果说成人话”，事实仍以 Catalog 为准。LLM 不可用就退回规则/模板回答。
- **同步**：现有 `httpx` + 适配器；定时任务可复用现有 lifespan/巡检模式，不引入 Celery/Redis。
- **测试**：录制样本 + `MockTransport`，不打真网；沿用 `tests/conftest.py` 的外部服务隔离。

### 8.2 分期建议

**Phase A（只读 MVP，建议先做）**

1. `catalog_items` / `catalog_contributors` / `catalog_tags` / `catalog_libraries` / `catalog_acl` / `catalog_sync_state` + FTS。
2. 扩展现有 `list_items()`：补字段、补分页；新增可选 `list_items_since()`；不改变 `run()` / `search()` 的旧契约。
3. `services/catalog.py`：同步、查询、ACL、降级；`api/catalog.py`：`search` / `item` / `facets` / `ask`（只读工具白名单）。
4. 前端先在现有问句框加一个“找媒体”芯片/入口；结果复用封面卡。
5. 测试：同步幂等、单源故障、ACL、链接公网、无写工具。

**Phase B（语义与自然语言）**

1. 扩展 WeKnora 文档内容；增量更新；复用 `library.py` 的 diff/审计。
2. `mode=auto`：结构化/FTS 优先，语义在“类似/推荐/讲什么”或低命中时启用；ACL 后过滤。
3. LLM 只读工具调用 + 回答模板；`degraded`/`freshness` 展示。

**Phase C（扩展）**

1. Krea 确认后接适配器；音乐/播客单集按需纳入。
2. 跨源去重（同一部电影在 Emby/Plex、同一本书在 ABS/Calibre）与系列聚合。
3. 本地 rerank / 封面代理 / 推荐解释；仍不碰写操作。

### 8.3 扩展点

- `CatalogSource` 协议：`name`、`list_items(since)`、`get_item(id)`、`acl_for(user)`、`to_catalog_item(raw)`。新来源只加适配器 + 注册表，不改检索/路由。
- `CatalogHit` 与 `SearchHit` 分开：前者有 `catalog_id`、`source`、`matched_by`、`freshness`，后者保持 [0007](0007-search-tools.md) 的兼容形状。
- `search_catalog(query, mode, filters, limit)` / `get_catalog_item(catalog_id)` / `catalog_facets()` 作为唯一工具层；MCP、页面、LLM 都调这一层。
- `catalog_sync(source, apply=False)`：本地同步可自动跑；写 WeKnora 仍按 [0020](0020-phase3-semantic-search.md) 的预览/apply/审计。
- 开关：`CATALOG_ENABLED`（默认关）；关闭时 `/api/catalog/*` 不存在或 404，现有 `/api/ask` 行为不变。

### 8.4 明确不引入

- 不引 Elasticsearch / Meilisearch / Qdrant / pgvector；SQLite + WeKnora 够用。
- 不在 deck 进程里跑嵌入模型；不自建向量库（[0021](0021-semantic-hybrid-fast-path.md) 已评估过）。
- 不做爬虫、不绕应用登录、不把上游凭据交给浏览器。
- 不做删除、刮削、转码、下载、执行。

## 9. 备选方案与为什么没选它

**把 Emby 当统一目录，ABS/Calibre 也灌进去**
没选：破坏“每个服务一个适配器”，还要造副本与同步；“三体”在 Emby 是 0 命中（[0007](0007-search-tools.md) 已实测），统一到 Emby 会直接丢掉藏书。

**只建 WeKnora 索引，不建本地 Catalog**
没选：WeKnora 只能做语义/文本命中，做不了“有几部/按年份筛选/按演员过滤/稳定分页”，也没有 deck 用户 ACL；条目链接和权限仍要回到本地。索引可以当缓存，不能当事实源。

**本地自建向量库 + 自跑 embedding**
没选：要在 deck 进程里引入模型权重/推理依赖，违背“新依赖必须证明绕不开”；WeKnora 已经把文档 → 嵌入 → hybrid 检索管好（[0020](0020-phase3-semantic-search.md)、[0021](0021-semantic-hybrid-fast-path.md)）。除非 WeKnora 质量/延迟长期不行，再另开记录。

**让模型直接调 Emby/ABS/Calibre 原始 API**
没选：凭据要下发、上游字段名会泄漏、错误与权限要各写一遍；[0007](0007-search-tools.md)、[0010](0010-llm-ask.md) 已经否过。

**每次提问都实时打三个库，不做 Catalog**
没选：能答“有没有”，答不了“有几部/按条件筛/类似什么”，而且 6010 首歌和 2925 个播客单集会拖慢；也不利于按人 ACL 和统一链接。

**为每个用户建一个 WeKnora 知识库**
没选（至少不作为 MVP）：每加一个人就要复制/同步一份全库，运维和存储都翻倍；WeKnora 是否支持库级权限也还没确认。先用共享索引 + 严格后过滤；如果共享索引的过滤比例或隐私要求不可接受，再评估按角色拆库。

**把所有 6010 首歌、2925 个播客单集一次铺进 MVP**
没选：目录会变成“歌曲墙”，检索噪声大；Emby 当前 `Limit=2000` 还会截断。建议先影视 + 有声书 + 电子书，音乐/播客单集 Phase B/C。

**用 Calibre OPDS 代替 metadata.db**
没选：要 Basic 凭据 + Atom XML 解析，[0007](0007-search-tools.md) 已比较过；`metadata.db` 只读挂载更短更准。

**保留纯规则、不接 LLM**
没选：规则层仍要保留当兜底，但“自然语言找相关资料”超出规则词表；LLM 只做表达层，事实由 Catalog 工具给，失败就退回规则/模板。

## 10. 开放问题（需要主人拍板）

| # | 问题 | 选项 | 建议 | 影响 |
|---|---|---|---|---|
| Q1 | **Krea 到底是什么？** | (a) Kavita/另一个媒体库；(b) krea.ai 这类生成平台；(c) 其他知识库 | 先确认再设计；未确认前不纳入 Catalog | 决定适配器字段、是否有播放/阅读链接、是否要 ACL |
| Q2 | 是否先做**只读 MVP**？ | 先只读 / 直接做完整（含写） | 先只读；写操作继续走现有 `/api/ask` | 决定工期与风险；也是本提案的前提 |
| Q3 | 目录范围 | 影视+有声书+电子书 / 再加音乐 / 再加播客单集 / 全都要 | 先影视+有声书+电子书；音乐和播客单集后置 | 影响索引量、噪声、同步时长 |
| Q4 | 语义用哪个模型/嵌入？ | 复用 WeKnora BGE-M3 / 本地自建 / 第三方 embedding | 复用 WeKnora；不自建 | 影响依赖、费用、数据出不出 NAS |
| Q5 | 权限严格到什么程度？ | 家庭全共享 / 按源库 / 按用户 | 按源库 + 用户绑定；未知时 fail closed | 决定 ACL 复杂度；需要主人确认家里是否有“某些人不能看的库” |
| Q6 | WeKnora 的 `deck-library` 能否只给 deck 服务账号看？ | 能 / 不能 / 不确定 | 先确认库级权限；不能就拆 KB 或不索引受限内容 | 共享 KB 可能是当前最大的权限漏洞 |
| Q7 | 问答是否允许把媒体元数据/问题发给外部 LLM？ | 允许 / 只本地 / 不用 LLM | Phase A 不用 LLM 也能答；Phase B 再确认 | 影响隐私与回答质量 |
| Q8 | 同步频率 | 5/15/30 分钟 / 每天 / 手动 | 15 分钟增量 + 每天全量对账 | 影响新鲜度与 NAS 负载 |
| Q9 | 链接落到详情还是直接播放/阅读？ | 详情 / 播放 / 阅读 | 详情；不自动开播（与 [0021](0021-semantic-hybrid-fast-path.md) 一致） | 影响体验与“点开即用”的预期 |
| Q10 | 新入口还是合并进 `/api/ask`？ | 独立 `/api/catalog/ask` / 同一个框 | Phase A 独立；Phase B 再合并 UI | 决定工具白名单能否硬隔离 |
| Q11 | Calibre 是否需要按用户隔离？ | 全共享 / 按 Calibre-Web 用户 / 不做 | 先按 deck 服务可见性粗门；要严格再读 `app.db`/会话 | 影响“只返回有权内容”的承诺 |
| Q12 | 下载器状态要不要进目录？ | 不展示 / 只读展示“在下载/在做种” | 只读展示，且不提供加下载 | 影响目录字段与页面卡片 |

## 11. 未来实现时的验收草案

这些条目等主人拍板、真正实现时再写进 `spec/requirements.md`；现在只作为设计自检。

| # | 陈述 | 证据层 |
|---|---|---|
| M1 | 结构化查询“2020 年后的科幻电影”返回的每条都能对应到源条目，计数与源库一致 | 契约 |
| M2 | 关键词搜“三体”命中 Calibre 条目，`deep_link` 是公网 `/book/{id}`，不是内网地址 | 格式 |
| M3 | 语义搜“像黑客帝国那样的”返回语义候选；WeKnora 不可用时退回 FTS 并在响应里说明 | 韧性 |
| M4 | 成员 A 看不到只对成员 B 开放的库；语义结果同样过滤，回复里不出现被过滤条目的标题/简介 | 安全 |
| M5 | 同一来源连续同步两次，`created/updated/deleted` 全 0；源里删掉的条目变 `missing`，不硬删 | 契约 |
| M6 | 任一来源超时/401，其他来源照常返回，响应带 `degraded`，不整页 500 | 韧性 |
| M7 | 媒体知识工具列表里没有任何写工具；说“下载/标记已看/执行命令”时明确拒绝或指向既有流程 | 安全 |
| M8 | 通用问题不触发 Catalog 查询；媒体问题不把整段聊天历史或用户隐私写进语义索引 | 行为 |
| M9 | 未登录请求默认拿不到媒体目录；管理员/token 走缺省视角时有明确标注 | 安全 |
| M10 | 所有封面/深链都是公网地址；日志和响应里没有上游令牌、内网 IP、原始字段名 | 安全 |

## 12. 后果与风险

- **换来**：一个可解释的“库里有什么/在哪/类似什么”的只读目录；三库统一字段；按人 ACL；为 Krea 和新来源留了接口。
- **让渡**：多一份同步与索引状态要维护；语义检索仍有 1–3 秒延迟；Calibre 封面/链接仍可能要求登录；音乐/播客单集后置。
- **最大风险**：WeKnora 共享 KB 的可见性（§7.4）和 Calibre/未绑定用户的 ACL 粗糙度。两者都必须在实现前拍板，不能默认“家里人都能看全部”。
- **不改变现状**：本记录不新增接口、不改 `.env`、不改数据库、不动现有 `/api/ask` 的写/下载链路；实现时另开工作项。
