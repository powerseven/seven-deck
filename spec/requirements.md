# 当前需求 · Phase 2：只读 MCP 工具层

> 状态：**进行中**。本文件只描述「现在要做什么」，不放历史。
>
> **当前优先级**：P0 安全边界整改（`spec/decisions/0085-security-boundaries.md`）优先于
> 任何功能开发。整改包含 Cookie 拆分、ABS 代理鉴权、登录限流、TLS 默认校验、
> CSRF 同源校验与公开面收敛；功能开发在 P0 人工验收通过后再继续。
> Phase 1（每日简报 + 继续卡）已上线，公网可用：`https://deck.tinyseven.cc:7777/`。
> 简报与继续卡的规则分别归 `decisions/0002`、`decisions/0003`。
>
> **当前 P1 架构工作项**：`create_app()` 拆分、routers/services、Pydantic 契约与统一错误信封，
> 见 `spec/decisions/0087-api-layering.md`；验收以 `main.py < 200`、路由冒烟与 592 条全量测试为准。

## 问题

Phase 1 的首页只服务人眼。agent（OpenCode / Claude 等）想知道「NAS 现在什么状态」「上次看到哪」，
只能抓 HTML 或自己重写四个适配器；前者随页面结构漂移，后者会把「把字段统一成同一种格式」的规则实现第二遍。

首页已经掌握了这些事实，需要用一套固定的格式把它们交给 agent——但这一期**只允许读**。

## Phase 2 目标（第一版：只读 MCP）

1. 在同一进程内提供 MCP 服务，复用首页快照与缓存，不另建数据通道。
2. 提供 5 个只读工具：`get_brief`、`list_resume`、`list_services`、`check_health`、`get_deck`。
3. 两种入口：公网 Streamable HTTP `/mcp`（Bearer token），本机 stdio 子进程。
4. `MCP_TOKEN` 未配置时 `/mcp` 必须不存在（404），不允许匿名访问。

## Phase 2 目标（第二版：跨库搜索）

1. 第 6 个只读工具 `search_library(query, limit, source)`。
2. 搜索功能放进适配器：Emby `SearchTerm`、ABS 按库 `?q=`、Calibre 直查 `metadata.db`。
3. 统一的结果格式 `SearchHit`，与 `ResumeItem` 分开（搜索结果没有进度）。
4. 某个库失败只进 `errors`，其余库照常返回。

## Phase 2 目标（第三版：写工具）

1. 四个只改状态、不删东西的写工具：`set_emby_progress`、`mark_emby_watched`、
   `mark_emby_favorite`、`set_torrent_paused`。
2. 默认只预览：所有写工具都要带 `apply=true` 才真的写；预览要给出「现在 → 会变成什么样」。
3. 写绝对值（重复执行结果一样），写完复查，不一致就报错。
4. 每次真写入记一行 `.data/writes.log`；`recent_writes` 能查。
5. 搜索结果带上条目 `id`，写工具才有东西可写。
6. 不做删除类写操作。

## Phase 2 目标（第四版：页面上的提问入口）

1. 首页那个输入框能真的提问：`POST /api/ask`，回答直接显示在页面里。
2. 这一版不依赖 LLM：规则认意图 → 调工具；认不出就直说，不猜。
3. 写操作在页面上也要人点头：先给预览 + 「确认执行 / 算了」按钮，令牌一次性、10 分钟过期。
4. 提问要口令（`MCP_TOKEN`）：没配 → 404，口令不对 → 401，页面填一次记住。

## Phase 2 目标（第五版：接上 LLM）

1. `.env` 配 `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` 就能开自由问答。
2. 工具定义只有一份：MCP 的工具列表转成 OpenAI function 格式，模型点的还是同一个 MCP server。
3. 写操作仍然只预览：模型调写工具拿不到执行权，页面照旧要人点「确认执行」。
4. LLM 没配 / 401 / 超时 → 自动退回规则路由，页面永远有答案。

## 非目标（本期明确不做）

- 写工具：改播放进度、删种子、刷新元数据、触发扫描（需要确认、重复执行结果一样、留痕审计，另开记录）
- 意图条的自然语言执行、任务流（依赖写工具）
- OAuth / 对外第三方授权（家里人自绑应用账号见 decisions/0012，不涉及对外 IDP）
- 音乐秒级续播（**服务端不支持**，Emby 音频 `PlaybackPositionTicks` 恒 0，见 `recon/emby.md` 坑 5）
- Calibre 阅读百分比（**服务端无数据**，`book_read_link` 只有已读/未读，见 `recon/calibre.md`）

## 已知事实（来自 `spec/recon/`，不是假设）

| 服务 | 可提供的续播数据 | 关键约束 |
|---|---|---|
| Emby | 24 条视频续播点，含秒级进度 | 必须显式 `EMBY_USER_ID`（`/Users/Me` 500） |
| Audiobookshelf | root 的 7 条 `mediaProgress` | 只能走 `GET /api/users/{id}`，`/api/me/*` 读不到 |
| qBittorrent | 307 个种子，**全部完成做种，无下载任务** | 「卡在 99%」在本库不存在，简报不得虚构 |
| Calibre-Web | 223 本 / 158 本有 ISBN / 77 已读 | **无阅读进度**，只能给统计 |

## 验收标准

每一条都必须能被一条命令或一次客户端操作证伪。

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| B1 | 未带 token 请求 `/mcp` 返回 401，带错误 token 也 401 | 身份校验 | `curl -si -X POST https://deck.tinyseven.cc:7777/mcp` |
| B2 | 带正确 token 能完成 MCP initialize，`tools/list` 列出全部只读工具（当前 6 个），且全部 `readOnlyHint=true` | 协议 | MCP 客户端 `list_tools()` |
| B3 | `get_deck` 的 `brief` / `resume` / `services` 与 `/api/deck` 同源同结果，`meta.cached` 正确反映缓存 | 格式 | 同一时刻对比两个入口 |
| B4 | 故意把 ABS 的 key 改错，`get_deck` 仍返回 `ok=true`，ABS 出现在 `brief.degraded`，`meta.sources` 里 `ok=false` | 降级 | 改 `.env` 后重启再调用 |
| B5 | `MCP_TOKEN` 为空时 `/mcp` 返回 404（不落到静态目录的 405，也不匿名放行） | 安全 | 清空 env 后重启请求 |
| B6 | `uv run python -m seven_deck.mcp_server` 能被 stdio 客户端拉起并列出同样的工具集 | 入口 | stdio 客户端 `list_tools()` |
| B7 | 读工具全部 `readOnlyHint=true`；写工具全部 `readOnlyHint=false` + `destructiveHint=true`；所有工具失败时返回 `{"ok": false, "error": ...}` 而不是断开连接 | 含义 | 读 `tools/list` + 注入故障 |

## 验收标准（第二版：搜索）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| C1 | `search_library("三体")` 命中 Calibre 的《三体全集》，`deep_link` 落到 `/book/44` | 格式 | MCP 客户端调用 + 打开链接 |
| C2 | `search_library("黑客帝国")` 命中 Emby 的电影，`deep_link` 是 `?appstart=item-{id}_{serverId}` | 格式 | 同上，逐个打开比对标题 |
| C3 | `search_library("存在")` 同时命中 ABS 有声书与 Calibre 电子书，两类 `kind` 不同 | 含义 | 看返回的 `source` / `kind` |
| C4 | 搜不到的词返回 `count=0` 而不是报错；`source` 传错时返回 `ok=false` 并说明 | 含义 | 传 `"不存在的东西"` 与 `source="qbittorrent"` |
| C5 | 把 ABS 的 key 改错后搜索仍返回 Emby 与 Calibre 的结果，ABS 出现在 `errors` | 降级 | 改 `.env` 后重启再调用 |

## 验收标准（第三版：写工具）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| D1 | 不带 `apply=true` 调用写工具，只返回预览，`before` / `after` 给出现值与目标值，服务端状态**没有**变化 | 语义 | 预览后重新读状态比对 |
| D2 | 带 `apply=true` 调用后，Emby 条目的播放位置/已看/收藏确实变了，重读能对上 | 契约 | 写前写后各读一次 |
| D3 | 同一个写调用执行两次，结果与执行一次相同（写的是绝对值） | 语义 | 连写两次再读 |
| D4 | 写完状态对不上时报错（不报成功），并能看到原因 | 降级 | 故意写超出时长的进度 |
| D5 | 每次真写入在 `.data/writes.log` 留一行：时间、工具、参数、结果；`recent_writes` 能读到 | 审计 | 读日志文件 + 调 `recent_writes` |
| D6 | 暂停一个做种后再恢复，状态回到原样；库里的种子数量不变 | 契约 | 暂停→读→恢复→读 |

## 验收标准（第四版：页面提问）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| E1 | 页面上能问出简报、继续卡、搜索结果，答案里的链接能直接打开 | 体验 | 页面上问一句，抄下链接打开 |
| E2 | 不带口令调 `/api/ask` 返回 401；`MCP_TOKEN` 未配置时返回 404 | 安全 | `curl` 两个入口 |
| E3 | 说「把 X 标记为已看」时**不会**直接写：先回预览，页面出现「确认执行」按钮 | 语义 | 问一句后查条目状态没变 |
| E4 | 点「确认执行」后状态才变，且 `.data/writes.log` 有一行 | 契约 | 确认前后各读一次 + 读日志 |
| E5 | 目标不唯一时不猜，列出候选让人选 | 语义 | 说「把 黑客帝国 标记为已看」 |
| E6 | 认不出的说法直接说没听懂，不瞎执行 | 语义 | 说一句无关的话 |

## 验收标准（第五版：LLM）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| F1 | 页面上问「NAS 现在什么状态」，模型自己调 `get_brief` 后回答，答案里的数字与服务原始响应一致 | 契约 | 页面上问一句 + 读 `.data`/服务响应核对 |
| F2 | 问「我有没有《三体》」，模型调 `search_library` 并给出可打开的链接 | 契约 | 页面上问一句，打开链接 |
| F3 | 问「把 X 标记为已看」，**状态没变**，页面出现「确认执行」 | 语义 | 问一句后读条目状态 + 看审计日志没有新行 |
| F4 | 点「确认执行」后才变，审计日志多一行 | 契约 | 确认前后各读一次 + 读日志 |
| F5 | 故意把 `LLM_API_KEY` 改错，页面仍能回答（退回规则版并说明） | 降级 | 改 `.env` 重启后提问 |
| F6 | 没配 `LLM_API_KEY` 时行为与 0009 完全一致（规则版） | 语义 | 清空 env 后提问 |

## 验收标准（第六版：多用户，decisions/0011）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| G1 | 第一次打开只有「创建管理员」；创建后即登录 | 行为 | 清掉 `.data/users.json` 打开 /login |
| G2 | 管理员能添加成员、重设密码、删除成员；成员进不了成员管理（403） | 契约 | 测试 test_users.py |
| G3 | 成员绑定自己的 Emby 用户后，`/api/deck` 返回的续播就是这个人的；未绑定退回管理员缺省 | 契约 | curl 两个账号各拉一次 /api/deck 对比 resume |
| G4 | 页面上不再出现「填口令」；登录过期回到 /login | 行为 | 浏览器实操 + 401 断言 |
| G5 | 未登录访问 `/api/deck`、`/api/ask` 一律 401；页面 HTML 本身公开 | 边界 | curl 无 cookie 打一发 |
| G6 | 写操作留痕带 `user` 字段（页面上是谁发起的）；MCP 路径留痕不变 | 契约 | 真写一次读 `.data/writes.log` |
| G7 | MCP 工具行为与实施前一致（管理员缺省视角，binding 不外泄到协议） | 语义 | tests/test_mcp.py 全绿 |

## 下一轮候补：跨应用免登录（已兑现为 decisions/0012）

Emby / ABS 的登录态存在它们各自域名的 localStorage 里。上一版评估的两个方向：
ABS「同居代理」（官方 `routerBasePath` 支持，已做）与 Emby「改写代理」（绝对路径易碎，
未做——Emby 改走一次性票据 + `/deck-go` 帮手页）。见 `spec/decisions/0012-sso-handoff.md`。

## 验收标准（第七版：跨应用免登录，decisions/0012）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H1 | 管理员登录 deck 后，点 Emby / ABS 卡片直接进入应用且已是 tinyseven 的登录态，全程不见登录框 | 体验 | 公网页面真点一次 |
| H2 | 没绑定的成员点卡，行为与从前一致（直接打开应用，见到应用自己的登录框） | 边界 | 新成员点卡对比 |
| H3 | 成员在「应用绑定」里填错密码：401、不落库；填对后 `/api/me` 的 `vault` 位变 true，重开卡片免登录 | 契约 | `curl /api/bind` + 页面操作 |
| H4 | `/deck-go` 的票据 30 秒后失效、用过一次即作废、换域名/换应用都拒 | 安全 | tests/test_sso.py + 过期票手验 |
| H5 | `deck 域/audiobookshelf/…` 与原生 `audiobook.tinyseven.cc/audiobookshelf/…` 返回一致（同路径同响应），封面图不受影响 | 行为 | 两边各拉一个 API 与封面比对 |
| H6 | ABS 整个挂掉时，deck 首页正常、代理路径返回 502 文本，MCP 快照无恙 | 降级 | 停 ABS 容器后请求比对 |
| H7 | `.data/vault.json` / `vault.key` 不进 git 且权限收紧（0600）；vault.json 里 grep 不到明文密码 | 留痕 | `git status --porcelain` + `ls -l .data/` + grep |
| H8 | 解绑只清 deck 侧记录，不动应用；`writes.log` 有 `vault.bind` / `vault.unbind` 两类行且无秘密 | 审计 | 绑定→解绑→读日志 |
| H9 | Emby 域名经前置分流：`/deck-go` 到 deck、其余到 Emby；`Range` 请求回 206、Emby 主页与 API 不受影响 | 契约 | `curl -H "Range: bytes=0-99"` 看 206 + 比对改前 |
| H10 | 免登录全链路在公网成立：换票 → 应用域帮手页 → 注入的 token 能过应用的身份校验；票据重放被拒 | 端到端 | 容器内跑 E2E（cookie/token 不出机器） |
| H11 | Calibre-Web 绑定一次后点书卡免登录：帮手页在 book 域写入签名 session cookie，随后访问 `/` 不再跳 `/login` | 端到端 | 换票 → 帮手页 → 带 cookie 访问 Calibre-Web |
| H12 | Calibre-Web 的目的地校验：`/book…` 与应用根放行，`/admin` 等一律拒绝 | 安全 | `curl /api/handoff/calibre` 越界路径返回 400 |

## 验收标准（第八版：外网收藏 + AI 摘要，decisions/0015）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H13 | 内置默认（services.yaml 的「外网」组）照旧出现在外网区，且**删不掉** | 契约 | 页面看一眼 + `DELETE /api/bookmarks/builtin:*` 返回 404 |
| H14 | 每人能加/改/删自己的收藏；别人的收藏我看不到（按人隔离） | 契约 | 两个账号各加一条，互相 `/api/bookmarks` 比对 |
| H15 | 每条收藏有一句摘要：来自网站自己的标题/描述，经模型改写；模型不可用时退回原文 | 契约 | 断掉模型后看卡片文字 |
| H16 | 摘要只抓公网：填内网/回环/链路本地地址一律不抓，连接都不开 | 安全 | `POST /api/summary` 填 `http://192.168.31.231:8396/` → 502 且不发出请求 |
| H17 | 写操作先预览：`add_bookmark`/`edit_bookmark`/`delete_bookmark` 不带 `apply=true` 时不落库；带了才写并留痕 | 语义 | 先预览再读，再 apply 再读 + 看 `.data/writes.log` |
| H18 | 收藏与摘要的文件是 0600，且不进 git | 留痕 | `ls -l .data/` + `git status --porcelain` |

## 验收标准（第九版：MoviePilot 免登录，decisions/0016）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H19 | 绑定 MoviePilot 后点卡片直接进（不再见登录页），且是绑定那个人的身份 | 端到端 | 浏览器点卡片 + 读 `localStorage["auth"]` 里的 token 验身份 |
| H20 | MoviePilot 的落点只许 hash 路由（`/#/...`），`/api/v1/...` 一律拒 | 安全 | `POST /api/handoff/moviepilot` 越界路径返回 400 |
| H21 | 开了二次验证的账号不被硬试：报「要二次验证」而不是反复试密码 | 语义 | 用带 `X-MFA-Required` 的假响应测 |
| H22 | 令牌过期后 deck 静默重登一次（用存的密码），不打扰人 | 契约 | 令牌失效后点卡片仍能进 |

## 验收标准（第十版：一站式登录，decisions/0017）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H23 | 加一个应用的免登录只需要「一个适配器 + 表里一行」：页面绑定行、卡片识别、票据白名单、凭据库全部自动跟上 | 契约 | `GET /api/sso-apps` 的清单与页面绑定行一致；改表后无需改前端 |
| H24 | qBittorrent 绑定后点卡片直接进 WebUI（带 SID cookie），不见登录框 | 端到端 | 浏览器点卡片 + 读 `document.cookie` |
| H25 | File Station（DSM 系）绑定后点卡片直接看到文件（浏览器侧登录拿到会话） | 端到端 | 浏览器点卡片看文件列表 |
| H26 | MoviePilot 注入令牌的同时也注入用户档案，界面显示的是绑定那个人 | 端到端 | 读 `localStorage["user"]` 的 `userName`/`superUser` |
| H27 | 七个应用域的 `/deck-go` 都落到 deck（分流前置生效） | 契约 | 逐个域请求 `/deck-go?ticket=x`，都出 deck 的「票据不存在」 |
| H28 | DSM 系全家（File Station/Photos/Drive）同一套口令绑定后各自点卡片直达、绑定面板不因应用多而截断 | 端到端 | 浏览器点 photos/drive 卡片看内容；面板列表可滚动且底部提示可见 |

## 验收标准（第十一版：0019 补全，decisions/0019）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H29 | Dockge 的登录事件第一个参数是对象 `{username,password,token}`（帮手页 JS 与服务端代登同形状），真服务哑凭据回 `authIncorrectCreds` 而不是形状错 | 契约 | `tests/test_sso_apps.py` 形状断言 + 容器内哑凭据烟雾 |
| H30 | Lucky 代登录请求体是 `Account/Password/TwoFA`（大写），成功回 `ret=0,token`；验会话走 `Lucky-Admin-Token` 头 | 契约 | 测试回放断言字段名 |
| H31 | Octop / WeKnora / Hermes 绑定后点卡片直达：`auth_token` / `weknora_token` / `hermes_api_key` 注入、令牌来源与回包形状来自实测（拨号+前端拆包记录） | 契约 | `GET /api/sso-apps` 列 14 个 + MockTransport 回放各适配器 |
| H32 | WeKnora 登录名必须是邮箱：400（邮箱格式校验）与 401（凭据错）都给出明确人话报错，不硬试 | 语义 | 哑凭据烟雾：非邮箱户名报「登录名必须是邮箱」 |
| H33 | dsh 不在免登录清单里（Basic 认证门，浏览器原生框代不了），原因留档 | 契约 | `/api/sso-apps` 无 dsh + decisions/0019 |
| H34 | Octop 被滑块验证码拦下时报「deck 代不了」而不是静默失败或反复硬试 | 语义 | 适配器对 CAPTCHA 类错误码的映射（单元可测） |

## 验收标准（第十二版：跨库按意思搜，decisions/0020）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H35 | `sync_library_index` 默认只预览：回报「现在 → 会变成什么样」但不建库不写一个字节；`apply=true` 才建/改/删，且是绝对值（重跑一遍 created/updated/deleted 全 0） | 契约 | MockTransport 上预览回包 `applied:false` 且知识库列表未变；apply 后重复执行计数为 0 |
| H36 | 同步只动 `deck-item::` 前缀的文档与 deck 专属知识库，用户在 WeKnora 里的其他库（现有「生技配电」）一个字节不碰 | 安全 | diff 断言非前缀文档永不进 deletes；`ensure_deck_kb` 只按名字处理 `deck-library` |
| H37 | 语义检索命中能回到「是什么、点开是哪条」：命中（只有 `knowledge_id`+`score`，无 title）→ 反查文档拿三段式标题 → `SearchHit` 与字面命中同形状、deep_link 同规则（emby 带 serverId） | 契约 | `tests/test_library_semantic.py` 全链路回放（实测形状：knowledge-search / knowledge/batch） |
| H38 | `search_library` 的 `mode` 三态：`auto`（默认，语义没命中/不可用 → 退回字面搜并把原因写 `mode_note`）、`rule`、`semantic`；响应带 `mode` 说明实际用了哪种；响应缺 key 时 `auto` 行为与 0007 完全一致 | 契约 | 三种模式的单测 + 语义不可用回退断言 |
| H39 | 索引滞后是已知特性：文档说明语义搜的是上次同步时的状态，字面搜永远实时；同步幂等可随时重跑补齐 | 文档 | decisions/0020 后果段 + requirements 本行 |
| H40 | 建知识库必须显式带 `embedding_model_id`（从 `/api/v1/models` 挑第一个 Embedding 型），否则文档解析必挂 EMBEDDING_PROVIDER_FAIL | 契约 | 实测回执（recon/weknora.md）+ `ensure_deck_kb` 单测断言创建体带模型 id |

## 验收标准（第十三版：网页聊 Hermes 网关的 bot，decisions/0023）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H41 | 配了 `HERMES_GATEWAY_URL` / `HERMES_API_KEY` / `HERMES_AGENT` 时，`/api/deck` 的 `agents` 带一项 `{key,label}`；没配时为空数组，页面不出现「问谁」下拉 | 契约 | `tests/test_agents.py` 的 describe 两态断言 |
| H42 | `/api/agents/chat` 流式回 SSE：增量帧 `{"t": …}`、结束帧 `{"done":true}`、出错帧 `{"error":…}`；网关 404/401 映射成一句人话，不外泄地址与钥匙 | 契约 | MockTransport 回放（SSE 形状含 reasoning_content/[DONE]）+ 端点测试 |
| H43 | 会话隔离：请求带 `X-Hermes-Session-Key: deck:<用户>:<bot>`，与飞书链路的历史互不串台 | 契约 | 单测断言请求头；NAS 实测同一键第二句能答出第一句记的数字 |
| H44 | 网关钥匙只在服务端使用：页面/回包/日志里不出现 `API_SERVER_KEY`，网关不加宿主端口（deck 走 `hermes_default` 网络） | 安全 | 部署后公网页面 grep 无钥匙；`docker port hermes-agent` 为空 |

## 验收标准（第十四版：Hermes 多 bot，decisions/0023、0024）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H45 | `HERMES_AGENTS=family=家庭理财,plato=柏拉图` 解析成两项，`/api/deck` 的 `agents` 全量下发；旧单值配置仍能退化使用 | 契约 | `tests/test_agents.py` 的列表/兼容两态断言 |
| H46 | `/api/agents/chat` 只接受配置里的 profile，其他返回 400 `unknown_agent`；会话键为 `deck:<用户>:<agent>`，两个 bot 互不串台 | 安全 | 单测断言 400 与请求头；NAS 实测 plato 能回答 |

## 验收标准（第十五版：PWA，decisions/0025）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H47 | `GET /manifest.webmanifest` 返回 `application/manifest+json` 且 no-cache；`name/display/start_url/scope` 齐全，icons 含 192/512 与 maskable | 契约 | `tests/test_pwa.py` 断言 MIME、缓存头与字段 |
| H48 | 四张图标真实存在且为对应尺寸的 PNG（192/512/maskable512/apple 180） | 契约 | 单测读 PNG 头校验宽高 |
| H49 | SW 只预缓存 manifest 与图标，**不接管页面与 `/api/*`**——HTML 不缓存的硬规则不因 PWA 破例；SW 与 manifest 路由都 no-cache | 安全 | 单测断言 fetch 段不含页面/API 路径，缓存清单与 manifest 交叉校验 |
| H50 | 页面头部含 manifest/theme-color/apple-touch-icon/viewport-fit，`.wrap` 用 `env(safe-area-inset-*)` 让开刘海 | 契约 | 单测断言 head 与安全区 CSS |

## 验收标准（第十六版：页面内通知，decisions/0026）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H51 | 巡检是**边沿触发 + 防抖**：服务连续两轮失败才报、单轮抖动不报、恢复立刻报；磁盘跌破/回升各一次；新种子完成各一次；第一轮只建基线（老种子不刷屏），同一 key 6 小时内不重复 | 契约 | `tests/test_notify.py` 的状态机断言（含 blip 与两轮失败） |
| H52 | 单条检查失败不连坐：探测或 qB 抛异常时，本轮其余检查照跑、循环不退出、不写脏事件 | 韧性 | `test_run_checks_survives_broken_source` |
| H53 | `GET /api/notifications` / `POST /api/notifications/read` 认成员 cookie 或 `MCP_TOKEN`；已读按人存，甲读了乙仍有红点 | 安全 | 单测断言 401 与 token 路径、已读后 unread=0 |
| H54 | 页面顶栏有铃铛与未读红点，面板打开即标已读，每 60s 轮询且 `document.hidden` 时跳过；不往站外推送 | 契约 | 单测断言页面元素与轮询条件；公网页面 grep |

## 验收标准（第十七版：任务链，decisions/0027）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H55 | 一次请求里的多个写操作合成**一个**待确认令牌：预览阶段一次都不写，确认后按 steps 顺序执行，单步与多步走同一路径 | 契约 | `test_llm_multiple_writes_merge_into_one_confirm`、`test_chain_confirm_runs_steps_in_order` |
| H56 | 链中某步失败即停：回复说清第几步失败、哪些已生效、后面不执行，`ok=false`；令牌一次性、仅发起人可确认 | 契约 | `test_chain_stops_at_failure_and_reports_partial` + 原有令牌/发起人断言 |
| H57 | `writes.log` 每步带同一 `chain`、递增 `step`；普通单次写入不写这两个字段（形状兼容） | 契约 | `test_chain_fields_in_writes_log` |

## 验收标准（第十八版：NBA 赛程，decisions/0028）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H58 | 从 `nba-live` 的 m3u 解析对阵与状态（直播/开赛时间），不直接请求上游站点；没有比赛时简报**不添条目** | 契约 | `tests/test_nba.py` 用真实 m3u 样本断言三种情况 |
| H59 | 有直播说直播（含场次数与对阵），只有未开赛说最早一场；服务挂了只降级这一条 | 契约 | 单测断言文案与 `down()` 路径 |
| H60 | 适配器注册进快照；测试套件不打真网（NBA 的兜底地址在单测里被钉成离线） | 契约 | `test_nba_adapter_registered` + conftest 的 `no_real_adapters` |

## 验收标准（第十九版：提醒，decisions/0029）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H61 | 规则层认得「N 分钟/小时/天后」「今天/明天/后天 H:MM」「早上/下午/晚上 H 点」；没说哪天且已过点算明天；认不出就反问，不瞎猜 | 契约 | `tests/test_reminders.py` 的时间解析断言 |
| H62 | 提醒落盘 `.data/reminders.json`；到点由巡检产出 `kind=reminder` 事件（走 0026 铃铛）并标记已触发，**只响一次** | 契约 | `test_watcher_emits_reminder_once` |
| H63 | `add_reminder` 注解为 `LOCAL_WRITE`（read_only=false / destructive=false / idempotent=false），不要求预览确认；`list_reminders` 只列本人 | 契约 | `tests/test_mcp.py` 的注解断言 + 单测 |

## 验收标准（第二十版：个人令牌，decisions/0030）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H64 | 个人令牌明文只发一次、存 SHA-256；只认 `deck_` 前缀；撤销只影响本人那一枚 | 安全 | `tests/test_tokens.py` 的签发/列表/撤销断言 |
| H65 | 带个人令牌的请求等价于该成员登录：`/api/me`、`/api/deck` 都认；撤销后立刻 401 | 安全 | `test_api_token_works_as_login` |
| H66 | 自助改密码要旧密码、新密码至少 8 位；改完旧密码失效 | 契约 | `test_change_password` + `test_api_change_password` |

## 验收标准（第二十一版：谁在用，decisions/0031）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H67 | 同一台设备登录多人后，`/api/sessions` 列出全部并标出当前；切换只接受设备上登录过的人（其他人 404） | 契约 | `tests/test_switch.py` |
| H68 | 退出当前只移除这个人，其他人仍可无密码切回；「全部退出」清空名单且切换 404 | 契约 | `test_logout_keeps_others_switchable` |
| H69 | 登录页出现本设备登录过的账号快捷入口；顶栏「谁在用」面板可切换；两处都不需要重新输密码 | 契约 | 页面 grep + 单测；NAS 上人工点一次 |

## 验收标准（第二十二版：重置密码，decisions/0032）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H70 | 管理员重置某人密码后，该成员所有旧会话立刻 401；新密码可登录、旧密码失效 | 安全 | `tests/test_reset.py::test_reset_kills_old_sessions_and_new_password_works` |
| H71 | 重置仅管理员可用（成员 403）、新密码至少 8 位；自助改密码不踢自己 | 安全 | `test_reset_requires_admin_and_length`、`test_self_change_keeps_own_session` |
| H72 | 老格式三段会话按代数 0 继续有效（升级当次不踢人）；设备切换同时校验代数 | 兼容 | `test_legacy_three_part_session_still_valid` + `session_ok` 断言 |

## 验收标准（第二十三版：对话记忆，decisions/0033）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H73 | LLM 消息 = 系统提示 + 最近 8 轮 + 当前问题；按人隔离，换成员看不到别人的历史 | 契约 | `test_llm_sees_history`、`test_llm_does_not_see_other_user_history` |
| H74 | 每人最多 40 条、正文截断 400 字；「新话题」立即清空自己的记忆 | 契约 | `test_recent_and_cap`、`test_reset_topic_clears_memory` |
| H75 | 规则层问答也入记忆；记忆读写失败不影响回答 | 韧性 | `test_ask_remembers_rule_answers` + try/except 路径 |

## 验收标准（第二十四版：长期偏好，decisions/0034）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H76 | 「记住 …」转发给 `DEFAULT_AGENT` 的 bot（会话键 `deck:<成员>:memory`），指令里带成员姓名；deck 不落自己的偏好存储 | 契约 | `tests/test_preferences.py::test_remember_forwards_to_agent` |
| H77 | 「我的偏好」只问这个成员的偏好；没配 `DEFAULT_AGENT` 或 agent 报错时，页面**如实说明**，不假装记住 | 韧性 | `test_no_default_agent_is_explained`、`test_agent_failure_does_not_break_page` |
| H78 | 偏好确实进 agent 自己的记忆文件（`memories/USER.md`），跨会话可读回 | 集成 | NAS 上对 plato 说「记住」后检查 `USER.md`，再问「我的偏好」 |

## 验收标准（第二十五版：Octop 专家，decisions/0036）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H79 | Octop 专家以 `octop:<id>` 出现在 `/api/deck` 的 `agents`；登录/列专家失败只少这几项，不影响 Hermes 与页面 | 契约 | `tests/test_octop_chat.py::test_agents_mapping`、`test_agents_swallow_errors` |
| H80 | 对话只取 `token` 帧正文；`done` 记住 `thread_id`，下一轮续聊同一条线程；错误帧转成一句人话 | 契约 | `test_chat_stream_parses_tokens_and_keeps_thread`、`test_error_frame_raises` |
| H81 | Octop 用专用普通账号（非管理员）+ 自己名下专家；`octop:` 前缀按账号可见范围做白名单 | 安全 | 公网实测 `/api/agents/chat` 带 `octop:<id>` 能答；非法 id 400 |

## 验收标准（第二十六版：开放问题路由，decisions/0037）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H82 | 配了 `ASK_AGENT` 后，只有规则认不出的问题走 agent；规则/提醒/写操作永不走 agent | 契约 | `tests/test_ask_agent.py::test_rules_never_go_to_agent` |
| H83 | agent 失败/空回复自动退回 deck LLM，再不行退回规则；页面不空 | 韧性 | `test_agent_failure_falls_back_to_llm` |
| H84 | `/api/ask` 的 `engine=auto|deck|agent` 可对比两条路，非法值按 auto；默认行为不变 | 契约 | `test_engine_deck_skips_agent` + 公网 A/B 实测 |

## 验收标准（第二十七版：一句话找片，decisions/0038）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H85 | `search_downloads` 只读，候选带序号/体积/做种/站点/分辨率/免费，最多 8 条 | 契约 | `tests/test_moviepilot_dl.py::test_normalize_parses_size_and_resolution` |
| H86 | `add_download` 默认只预览、不发请求；`apply=true` 才 POST 并写 `writes.log`；候选过期/越界明确报错 | 安全 | `test_add_preview_does_not_call_network`、`test_add_apply_posts_and_logs`、`test_expired_results_are_rejected` |
| H87 | 带「下载/片源」的句子不走库内搜索、也不交给 agent；没绑 MoviePilot 凭据时说清怎么绑 | 契约 | 单测 + 公网实测（搜片列出候选，加下载出预览） |

## 验收标准（第二十八版：页面内播放器，decisions/0039）

| # | 陈述 | 证据层 | 取证方式 |
|---|---|---|---|
| H88 | `/api/player/{source}/{ref}` 出轨道表（序号、每轨起点、总长、继续卡同一个人的进度起点），`can_sync` 如实反映 `ABS_ROOT_API_KEY` | 契约 | `tests/test_player.py::test_abs_audio_item_builds_tracks_and_current` |
| H89 | 音频流经 deck 代理：上游令牌不出后端（`api_key` 不进 URL、走 `X-Emby-Token` 头）；Range 照搬；未登录 401 | 安全 | `test_stream_forwards_range_and_copy_headers`、`test_emby_audio_item_native_passthrough` |
| H90 | 进度只写回「继续卡那个人」；没配 key 就只听不记；Emby 音乐不写进度（与卡片口径一致） | 安全 | `test_abs_save_progress_uses_continue_user`、`test_abs_save_progress_needs_root_key`、`test_save_validation_and_dispatch` |
| H91 | 播放队列：点 ▶ 自动按卡片顺序组队；⏭/⏮ 切条（⏮ 超过 3 秒回条首）；≡ 面板可跳任意条；切换前先上报旧条进度 | 体验 | 公网实测（队列面板切条，进度不丢）；后端零改动（`test_player.py` 全绿） |
| H92 | 一句话点歌：`play_music` 搜 Emby 歌库（歌名/歌手两路），命中即返回带 `player.items` 的载荷并进队列开播；不写任何外部状态、不走预览确认 | 契约 | `test_intent_recognizes_song_phrases`、`test_play_music_tool_payload`、`test_music_search_title_then_artist` + 公网实测 |
| H93 | 播放器歌词：Emby 歌有内嵌 LRC 轨时，`GET /api/player/emby/{ref}/lyrics` 返回解析好的 `[秒,一句]` 行；当前句嵌在播放条副行滚动，点副行浮全词、面板可关、「词」为总开关；无歌词/ABS 不显示 | 体验 | `test_parse_lrc_multi_tags_and_skip_metadata`、`test_music_lyrics_uses_subtitle_stream` + 公网实测 |
| H94 | 播放历史：开播即记 `.data/plays.log`（同类 60s 内去重、上限 200），播放条 ⏱ 出「最近在听」面板可点回放；不写任何外部状态 | 体验 | `test_player_history_record_and_dedupe`、`test_player_history_and_lyrics_routes_gate` + 公网实测 |
| H95 | 播放器续播：位置快照 `.data/resume.json`（15s/暂停/页面隐藏三条上报路），自然播完清零；刷新回来播放条摆好「上次听到 X」，▶ 点一下接上；不写外部状态 | 体验 | `test_resume_upsert_top_and_done`、`test_resume_spot_glue_validates`、`test_resume_and_position_routes_gate` + 公网实测 |
| H96 | AI 驾驶舱（0045）：继续卡不再上页；`GET /api/now` 合并页内快照+服务正账（同键补封面/直达）+下载中任务，一行 4-6 张；「继续上次的」直接回 `player.items`（含 pos）组队继播；规则回答带 `kind` 供前端长下一步芯片 | 体验 | `test_inprogress_merges_and_dedupes`、`test_ask_resume_gives_player`、`test_now_route_gate` + 公网实测 |
| H97 | Dockge 工具（0046）：`list_stacks` 扫栈目录读出栈名/服务/镜像（0041 同款只读；页面回复不带 env 值）；`add_stack` 只落**新**栈 compose.yaml（重名拒、>60KB 拒、无 services 拒），默认预览、确认落盘、写完进 writes.log；不启动容器、不删不改已有栈——启动去 Dockge 面板点 | 核心能力 | `test_list_stacks_parses_compose`、`test_add_stack_writes_only_new`、`test_tool_preview_then_apply`、`test_intent_and_rule_reply`、`test_run_tool_add_stack_previews` |
| H98 | 外链启动页（0047）：`GET /go?url=…` 倒数 10 秒自动打开目标站，可停住/立即去；外网收藏与外网服务卡点开全走它；只放行外部 http(s)——内网 IP/localhost/伪协议 400（防内网跳板）；AI 与人共用同一页 | 体验 | `test_go_renders_countdown`、`test_go_rejects_private_and_bad_scheme`、`test_go_public_ip_is_rejected_but_domain_ok` + 公网实测 |
| H99 | 「打开 X」意图（0047 勘误）：规则层对收藏（内置外网组）精确名/子串匹配，命中回 /go 启动页 Markdown 链接；认不出直说不猜；Hermes agents 的系统提示补「开外站给 /go 链接，不说装 Chromium」 | 体验 | `test_intent_open_and_reply`、`test_style_hint_tells_bots_the_launcher` |
| H100 | 一句话加容器（0046 勘误）：规则层识别「加一个 X 容器」→ 贴了 compose 就直接用（名字从「叫 xxx」抠），否则 LLM 按 `STACK_DRAFT_PROMPT` 起草 JSON {name, compose}；`stacks.validate()` + 预览链 → 页面确认才落盘；只新建不启动，启动仍在 Dockge 面板 | 核心能力 | `test_add_stack_intent`、`test_add_stack_flow_with_pasted_compose`、`test_add_stack_flow_needs_name`、`test_add_stack_llm_draft`、`test_add_stack_llm_off` |
| H101 | 发布页（0048）：`POST /api/publish`（JSON 或 multipart `file`）接收单文件 HTML，Bearer `MCP_TOKEN` 或登录即可；落 `.data/pages/<slug>/`（2MB 上限、同 slug 覆盖、不删除）；`/pub/<slug>/` 访问，默认登录可见、`public=true` 任何人可看；响应带 CSP `sandbox`（无 allow-same-origin）隔离源；首页「我的页面」+ 发布弹层；MCP `list_pages`/`publish_page` | 核心能力 | `test_publish_and_serve_public`、`test_private_page_needs_login`、`test_publish_multipart_file_upload`、`test_publish_with_token_header`、`test_publish_bad_content_type_and_empty` + 公网实测 |
| H102 | 发布专用令牌（0049）：`pub_` 前缀，明文只出现一次、库存 SHA-256；只对 `POST /api/publish` 有效（ask/pages/MCP 一律不认）；页面「令牌」弹层可生成/吊销，显示最近使用；吊销即刻失效 | 安全 | `test_publish_token_scope`、`test_publish_token_revoke_and_verify` + 公网实测 |


## P1 数据层：JSON 状态文件 → SQLite（decisions/0084）

目标：`.data/` 的 17 个状态文件迁到 `.data/deck.db`（SQLite WAL），消除三个写者
（Web / MCP stdio / 巡检）共用 JSON 的丢写与批注不隔离问题。

- [x] `PRAGMA user_version` + `migrations/000N_*.sql` 启动幂等执行；失败拒绝启动。
- [x] repository 层替换直接文件读写；表集含 users/tokens/bindings/bookmarks/favorites/
      annotations/reminders/pages/notifications/notification_reads/plays/audit/jobs/
      snapshots/pending_confirms/handoff_jti。
- [x] 旧 JSON 自动迁移 + 条数/抽样校验 + 备份/回滚；迁移前 `.backup`。
- [x] 批注主键 `(user_id, book_id)`，两用户同一本书互不可见。
- [x] `tokens.json` 及其余敏感 legacy 文件 0600；DB/WAL/SHM 0600。
- [x] 确认令牌、票据 jti、探测缓存落库。
- [x] 每日 `.backup` + 保留 14 天；`spec/runbooks/db-restore.md` 恢复演练。
- [x] 审计查询走 `(ts DESC, id DESC)` 索引，分页无重复/遗漏。
- [x] 全量 `uv run pytest -q` 全绿（含新增用例）。

以下为**待人工验收**项（本地无法替代，未打勾）：

- [ ] 真实 NAS `.data` 的 dry-run → migrate → `verify --legacy` → 备份 → restore 演练
      （必须在停 Web/MCP stdio/巡检的窗口执行）。
- [ ] `seven-deck-test` 官方镜像复跑全量；`uv build` 后确认
      `seven_deck/migrations/0001_init.sql` 打进 wheel。

验收证据见 `tests/test_db_migrations.py`、`test_db_concurrency.py`、
`test_json_migration.py`、`test_audit_query.py`、`test_backup_restore.py`、
`test_pending_shared.py`、`test_storage_degrade.py`，以及实现节点的 `implementation.md`。

## 本期完成定义

B1–B7、C1–C5、D1–D6、E1–E6、F1–F6、G1–G7 全部有直接证据；
`decisions/0006`–`0014` 与实现一致；`uv run pytest -q` 全绿；
公网 `/mcp` 与 `/api/ask` 在 NAS 上实测可用；页面上能用一个家用账号登录并看到自己的进度；
免登录（0012/0013/0014）的 H1–H12 有直接证据（其中 H5/H6/H9/H10/H11 在 NAS 本机与公网取证）；
外网收藏与摘要（0015）的 H13–H18 有直接证据；
一站式登录与其余入表应用（0017/0018/0019）的 H23–H34 有直接证据；
跨库按意思搜（0020）的 H35–H40 有直接证据（其中 H37/H38 在 NAS 上用真实 WeKnora 取证）；
网页聊 Hermes 网关 bot（0023）的 H41–H44 有直接证据（H43/H44 在 NAS 上取）；
Hermes 多 bot（0024）的 H45–H46 有直接证据；PWA（0025）的 H47–H50 有直接证据
（「加到主屏实际长什么样」在 iOS/Android 上人工验一次）；页面内通知（0026）的
H51–H54 有直接证据（铃铛红点的实际观感在手机上人工看一眼）；任务链（0027）的
H55–H57 有直接证据（「两步一起办」的真实模型链路在部署后人工试一次）；NBA 赛程
（0028）的 H58–H60 有直接证据；提醒（0029）的 H61–H63 有直接证据
（「到点真的响」在 NAS 上等一个巡检间隔人工验一次）；个人令牌（0030）的
H64–H66 有直接证据（页面上生成一枚、用手机快捷指令调一次即可确认）；「谁在用」
（0031）的 H67–H69 有直接证据；重置密码（0032）的 H70–H72 有直接证据；对话记忆（0033）的 H73–H75 有直接证据
（公网连着问两句、第二句用「它」验证一次）；长期偏好（0034）的 H76–H78 有直接证据
（「记住」后查 plato 的 USER.md）；Octop（0036）的 H79–H81 有直接证据；开放问题路由（0037）的 H82–H84
有直接证据（公网同一问题两条路对比）；一句话找片（0038）与页面内播放器（0039，H88–H90）各有直接证据（公网实测播一条）。

## 家庭百科 AI 助手（2026-12-07，ADR 0098）

需求：在 Octop 上做“一人一个家庭百科专家”，以家庭媒体库为事实依据，区分家庭层与个人层。
不做七小站首页多专家入口。

| 需求 | 实现 | 直接证据 |
|---|---|---|
| R1 家庭层媒体知识库（书/影视/听书课程/音乐/播客） | `catalog_sync` + `media_sync` + 三个 `adapters.fetch_catalog()`；幂等 `metadata_hash`、软删除、旧 `deck-item::` 归并 | `tests/test_catalog_sync.py`、人工 M12/M14 |
| R2 结构化只读 MCP | `/mcp/family` 的 `search_family_media` / `get_family_media`；错误信封；无写/下载工具 | `tests/test_catalog_query.py`、`tests/test_family_mcp.py` |
| R3 个人层与隔离 | `catalog_user_shelf/notes`、`favorites`、ABS 本人进度；工具无身份参数，身份只来自 `fmcp_` | `tests/test_personal_isolation.py`、`tests/test_family_tokens.py` |
| R4 Octop 专家模板 | `spec/octop/family-wiki/`（SOUL、system-prompt、模板 JSON、README、verify） | `tests/test_octop_template.py`、人工 M1–M11 |
| R5 文档与测试 | ADR 0098、runbook、本表；全量 pytest/ruff/diff check | `implementation.md` |

跨账号边界：参数出现 `user_id/actor/owner/as_user/...` 直接 403 `forbidden_cross_account`；
A 查 B 的书架/备注返回空；家庭层对任意有效账号可见。

未执行：生产 Octop/WeKnora 真实端到端、生产全量入库、部署、cron；需主人授权后按
`spec/octop/family-wiki/verify.md` 人工验收。
