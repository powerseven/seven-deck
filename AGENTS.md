# AGENTS.md — seven-deck 仓库指令

本文件是本仓库的**权威入口**。任何改动前先读这里，再读它指向的决策记录。
架构总览、代码分层与完整 ADR 索引见 `spec/architecture.md`。

## 这个仓库是什么

七小站：NAS 的 AI 原生首页。把「导航页」从静态书签墙改造成一个**会自己写首页、卡片直达上次进度**的驾驶舱。

当前处于 **Phase 2（只读 MCP 工具层）**。简报与继续卡已上线；MCP 写工具、意图条任务流、跨库按意思搜**尚未实现**，见 `spec/requirements.md` 的非目标清单。

## 硬规则（别随手推翻）

1. **一个进程同时做后端和前端**。`FastAPI` 既提供 API 也提供静态页面，不引入 Node 构建链。前端是原生 HTML/CSS/JS。
2. **每个外部服务一个适配器**。服务各有一个 `adapters/<svc>.py`，只负责「拉数据 + 把字段统一成内部格式」。
   **服务返回的字段名不许出现在 `adapters/` 之外**。
3. **一个服务挂了不能拖垮整页**。任一服务不可用时，简报少一条、继续卡少一张，**绝不整页 500**。
   适配器要自己接住异常，把还能拿到的部分返回。
4. **简报是一次性快照，不是实时数据**。生成后落盘 `.data/brief.json`，页面读这份快照。
   只有健康点才做实时探测。
5. **没有 LLM 也能跑**。简报主体由规则生成；LLM 只做可选润色，缺 key 时静默跳过。
6. **取数地址和输出地址分开**。`*_URL` 用来发请求（部署在 NAS 上必须是内网），
   `*_PUBLIC_URL` 用来写直达链接和封面（必须是公网）。
   混用会让首页在外网点不开，或让取数绕一圈公网。见 `spec/decisions/0005`。
7. **MCP 和首页用同一份数据**。读快照的工具只调 `snapshot.get_snapshot()`；搜索工具走各适配器的 `search()`，
   同样不许直连服务 API。`MCP_TOKEN` 没配置时 `/mcp` 必须返回 404。见 `spec/decisions/0006`、`0007`。
8. **写操作要能预览、能复查、有记录**。写工具默认只返回「现在 → 会变成什么样」，
   加 `apply=true` 才真的写；写的是绝对值（重复执行结果一样）；写完要重读核对；
   每次真写入记一行到状态库 `audit` 表（原 `.data/writes.log`，见 `0084`）。**不做删除类操作。** 见 `spec/decisions/0008`。
9. **页面上提问也要人点头**。`/api/ask` 认不出意图就直说，别猜；
   写操作一律先预览、页面点「确认执行」才写；提问要口令（`MCP_TOKEN`）。
   见 `spec/decisions/0009`。
10. **LLM 只是多一层，规则层永远留着**。`LLM_*` 没配、401、超时、报错——任何一种都退回规则路由，
    页面不能因为外部服务挂了就变成砖。模型调写工具也只能拿到预览。
    见 `spec/decisions/0010`。

## 工程约定

- Python 环境一律 `uv` 管理：`uv sync`，执行入口 `uv run python -m seven_deck`。**禁止裸敲 `python3`**。
- 新增外部依赖必须在对应的决策记录里说明为什么不能自己写。
- 密钥走 `.env`（不入库）；`.env.example` 保持与代码可读字段同步。
- 测试：`uv run pytest -q`。涉及外部服务的适配器，测试用录制样本，不打真网。

## 决策记录规则

凡是改变**行为、数据格式、跨文件结构、部署方式、测试方式、存盘格式**的改动，
必须在同一次改动里新建或更新 `spec/decisions/` 下的一条记录。

纯格式、纯改名、纯注释的改动豁免。

- 写入前先搜：有没有已在管的记录？有就改它，别开平行的第二份。
- 一条记录只说一件事。
- 记录里必须写**真实的备选方案和它为什么没被选中**。编造的备选不算。
- 已在线上跑过的决策要改 → 新建记录并交叉链接，**不许改写历史**。

## 哪条记录说了算

| 内容 | 唯一出处 |
|---|---|
| 分层与进程边界 | `spec/decisions/0001-*.md` |
| 简报内容的规则 | `spec/decisions/0002-*.md` |
| 继续卡的数据格式 | `spec/decisions/0003-*.md` |
| 部署方式、域名、端口 | `spec/decisions/0004-*.md` |
| MCP 工具、身份校验、入口 | `spec/decisions/0006-*.md` |
| 跨库搜索工具与结果格式 | `spec/decisions/0007-*.md` |
| 写工具的范围与规矩 | `spec/decisions/0008-*.md` |
| 页面提问入口 | `spec/decisions/0009-*.md` |
| 页面接 LLM、兜底规则层 | `spec/decisions/0010-*.md` |
| deck 多账号、按人出进度 | `spec/decisions/0011-*.md` |
| 点卡片免登录进应用 | `spec/decisions/0012-*.md` |
| Emby 前置分流（/deck-go） | `spec/decisions/0013-*.md` |
| Calibre-Web 免登录配方 | `spec/decisions/0014-*.md` |
| 外网收藏 + AI 摘要 | `spec/decisions/0015-*.md` |
| MoviePilot 免登录配方 | `spec/decisions/0016-*.md` |
| 一站式登录（一张表驱动） | `spec/decisions/0017-*.md` |
| DSM 系全家（Photos/Drive 入表） | `spec/decisions/0018-*.md` |
| Dockge/Lucky 配方勘误、Octop/WeKnora/Hermes 入表、dsh 不做 | `spec/decisions/0019-*.md` |
| 跨库按意思搜（三库进 WeKnora 索引、sync_library_index、search mode） | `spec/decisions/0020-*.md` |
| 语义检索换 hybrid 快路（1.2s、自带标题、0.60 阈值） | `spec/decisions/0021-*.md` |
| 聊天回复的富文本渲染（Markdown 子集） | `spec/decisions/0022-*.md` |
| 网页直连 Hermes 网关的 bot 对话 | `spec/decisions/0023-*.md` |
| Hermes 多 bot 清单（family / plato） | `spec/decisions/0024-*.md` |
| PWA（manifest / 图标 / SW 边界） | `spec/decisions/0025-*.md` |
| 页面内通知中心（巡检、事件仓、已读） | `spec/decisions/0026-*.md` |
| 任务链（多步写操作一次确认） | `spec/decisions/0027-*.md` |
| NBA 赛程进简报 | `spec/decisions/0028-*.md` |
| 提醒（一句话定时间，到点进铃铛） | `spec/decisions/0029-*.md` |
| 个人令牌与自助改密码 | `spec/decisions/0030-*.md` |
| 一台设备多人切换（谁在用） | `spec/decisions/0031-*.md` |
| 管理员重置密码（会话代数） | `spec/decisions/0032-*.md` |
| 对话记忆（每人最近几轮） | `spec/decisions/0033-*.md` |
| 长期偏好归默认 agent | `spec/decisions/0034-*.md` |
| Octop 专家接入（问谁） | `spec/decisions/0036-*.md` |
| 开放问题路由（ASK_AGENT 开关） | `spec/decisions/0037-*.md` |
| 一句话找片（搜资源/加下载） | `spec/decisions/0038-*.md` |
| 页面内播放器（音乐/有声书原地听） | `spec/decisions/0039-*.md` |
| 播放队列（组队/切条/出队面板） | `spec/decisions/0040-*.md` |
| 一句话点歌（AI 入口直用 Emby 歌库） | `spec/decisions/0041-*.md` |
| 播放器歌词（Emby 内嵌 LRC） | `spec/decisions/0042-*.md` |
| 播放历史（最近在听、plays.log） | `spec/decisions/0043-*.md` |
| 播放器续播（刷新/再来接着放、resume.json） | `spec/decisions/0044-*.md` |
| AI 驾驶舱改版（继续卡退役、正在进行的） | `spec/decisions/0045-*.md` |
| Dockge 工具（list_stacks / add_stack，只落新栈） | `spec/decisions/0046-*.md` |
| 外链启动页 /go（倒数自动打开，外网收藏全走它） | `spec/decisions/0047-*.md` |
| 发布页 /pub（外部 AI 传 HTML、/api/publish、sandbox 隔离） | `spec/decisions/0048-*.md` |
| 发布专用令牌（pub_，只认上传接口） | `spec/decisions/0049-*.md` |
| 播放器解析接口的出门形状（上游令牌与内网地址不出门） | `spec/decisions/0050-*.md` |
| /go 启动页的 HTML 转义（0055 上了 CSP，但 `script-src` 留 `'unsafe-inline'`，转义仍是唯一防线） | `spec/decisions/0051-*.md` |
| 「正在进行的」下载卡（导入写错 + 异常静默，降级要出声） | `spec/decisions/0052-*.md` |
| ABS 代登录的错误分类（漏导入 → NameError；替身盖住真函数） | `spec/decisions/0053-*.md` |
| 单文件前端的 DOM 不变量（id 不许重复、令牌面板各用各的） | `spec/decisions/0054-*.md` |
| 安全响应头与出口转义（CSP/HSTS、`/api/sso-apps` 登录门、cookie `Secure`；HTML 位用 `esc`、内联事件属性里的 JS 串用 `jsq`） | `spec/decisions/0055-*.md` |
| 公网请求怎么算「走了 TLS」（认公网 Host，别只信 `X-Forwarded-Proto`） | `spec/decisions/0056-*.md` |
| 前端版式与色板（浅色杂志感、变量名不许改、服务色块的墨色写死） | `spec/decisions/0057-*.md` |
| 窄屏版式（问句框换行、播放条两行、弹层竖排；iframe 真视口量溢出） | `spec/decisions/0058-*.md` |
| 首页信息顺序（今日简报收页尾、问候留报头） | `spec/decisions/0059-*.md` |
| 首页不再显示数据源面板 | `spec/decisions/0060-*.md` |
| 手机上的服务两列（只压服务目录） | `spec/decisions/0061-*.md` |
| 手机上的服务与外网收藏一行三个（竖排小格） | `spec/decisions/0062-*.md` |
| Kavita 读书入表（卡片+免登录+extra 用户包+8410 前置） | `spec/decisions/0063-*.md` |
| Readest 自建上位（无登录直达、/fonts 字体透传、Kavita 当日下线） | `spec/decisions/0064-*.md` |
| Readest 完整栈（自建账号/云同步，单域名接 kong+MinIO） | `spec/decisions/0065-*.md` |
| Readest 瘦身（拆 supabase，同步走 DSM WebDAV 同域 /dav） | `spec/decisions/0066-*.md` |
| Readest 一键配置页 /setup（同源写 OPFS settings.json，密码不落服务端） | `spec/decisions/0067-*.md` |
| Calibre 关联（OPDS 同源 /opds + 预置目录条目、gzip；含「点开即读」为何做不到） | `spec/decisions/0068-*.md` |
| Calibre 换 Foliate 引擎：`/folio/` 阅读页 + sub_filter 注入按钮（MIT 引擎，同源取书） | `spec/decisions/0069-*.md` |
| 划线与批注存 NAS（`.data/annotations.json` + Calibre 会话鉴权的 `/folio-api/`；为什么不写 Calibre 库） | `spec/decisions/0070-*.md` |
| 公网只下发对外放开的服务卡 | `spec/decisions/0071-*.md` |
| 音乐页、歌单、收藏与最近播放、页面登录门、首页音乐卡 | `spec/decisions/0072-*.md` … `0078-*.md` |
| 规范化整修（测试基线、DOM/转义、落点白名单、服务卡去重、遗留页、凭据占位符） | `spec/decisions/0083-*.md` |
| P0 安全边界（Cookie 拆分、ABS 鉴权、登录限流、TLS 默认、CSRF、公开面） | `spec/decisions/0085-*.md` |
| 首页拆原生 ES modules、一次 bootstrap、now 12 秒 SWR、request id、首页严格 CSP | `spec/decisions/0086-*.md` |
| API 分层（routers/services/Pydantic 契约/统一错误信封/OpenAPI 登录门） | `spec/decisions/0087-*.md` |
| 账号菜单归个人、用户管理回后台（#accMenu 结构、#btnAdmin、切换账号入口） | `spec/decisions/0088-*.md` |
| 首页提问只由 Deck 回答、对话区两档固定高滚动框 | `spec/decisions/0094-*.md` |
| 前端 Node 测试的模块参数（Node 26 兼容） | `spec/decisions/0095-*.md` |
| 看书地址契约（内网根地址 vs 公网 origin、配置诊断） | `spec/decisions/0096-*.md` |
| 个人书架与阅读记录只存七小站（SQLite v3、只读 Calibre 元数据） | `spec/decisions/0097-*.md` |
| Emby Web 免登 / OIDC / 子路径识别 / 服务地址规则（2026-11-05 的 SSO 线，已顺延编号） | `spec/decisions/0079-*.md` … `0082-*.md` |
| Octop 的接口与实测事实 | `spec/recon/octop.md` |
| 各服务 API 的实测事实 | `spec/recon/*.md` |
| 状态存储（SQLite/WAL、迁移、备份恢复） | `spec/decisions/0084-sqlite-state.md`、`spec/runbooks/db-restore.md` |
| 当前该做什么 | `spec/requirements.md` |
| 怎么跑、怎么改 | 本文件 |

## 交付前的四条硬门槛

**「容器起来了」不算交付。** 每一轮改动都必须走完这四步，任何一步红都不许说"完成"：

1. `docker ps` → `Up (healthy)`
2. 宿主内网 200：`curl http://127.0.0.1:9100/api/health`
3. Lucky 反代存在且启用（`GET /api/webservice/rules` 里搜到 `Remark`）
4. **公网 200 且内容正确**：`curl -sk https://deck.tinyseven.cc:7777/` 里能搜到 `七小站`

第 4 步是唯一能证明「用户在外面能用」的证据。只做到第 2 步等于把活丢回给用户。

Lucky 的具体 API 与加规则的正确姿势见 `spec/decisions/0004-deploy.md`。

## 已验证的运行命令

```bash
uv sync
uv run python -m seven_deck            # 默认 :9100
uv run python -m seven_deck.mcp_server # MCP stdio 入口（客户端拉起）
uv run pytest -q
uv run python -m seven_deck.db_cli verify          # 状态库健康检查
uv run python -m seven_deck.db_cli migrate --dry-run  # 旧 JSON 迁移预演
# 状态库/备份/恢复见 spec/decisions/0084-sqlite-state.md、spec/runbooks/db-restore.md
```

### MCP 接入（Phase 2）

`.env` 配置 `MCP_TOKEN=<随机串>` 后重启，才会挂载 `/mcp`；留空时 `/mcp` 返回 404。

- 远端（Streamable HTTP）：`https://deck.tinyseven.cc:7777/mcp`
  请求头 `Authorization: Bearer <MCP_TOKEN>`。
- 本机（stdio）：命令 `uv`，参数 `run python -m seven_deck.mcp_server`，工作目录为本仓库。

工具分两类：

- **只读**：`get_brief` / `list_resume` / `list_services` / `check_health` / `get_deck` /
  `search_library` / `recent_writes`
- **写**（只改状态，不删东西）：`set_emby_progress` / `mark_emby_watched` /
  `mark_emby_favorite` / `set_torrent_paused`
  —— 默认只预览，加 `apply=true` 才真的写，写完会重读核对，每次写入记进 `audit` 表。

冷调用要等适配器（单请求超时 8s），客户端读取超时不要低于 30s。

### 页面上怎么问

首页的输入框直接能问（`POST /api/ask`）。要口令（就是 `MCP_TOKEN`），第一次填一次会记在这台设备上。
写操作会先给预览，页面上点「确认执行」才真的写。

部署：`compose.yaml`，dockge stack，Lucky 反代 `deck.tinyseven.cc:7777`。

栈里有两个容器：`seven-deck`（FastAPI，9100）与 `seven-deck-web-front`（nginx，
8397–8409）——后者只做一件事：把 `<应用域>/deck-go` 交给 deck，其余原样转给应用
（Lucky 只能按域名分流，同域按路径得自己分，见 `spec/decisions/0013`、`0014`、`0016`）。
Lucky 里对应的规则分别指这些端口（emby 8397、book 8398、mp 8399、qb 8401、
pdf 8402、file 8403、docker 8404、photo 8405、drive 8406、octop 8407、
weknora 8408、hermes 8409、readest 8411）。

**加一个应用的免登录，只写两处**（`spec/decisions/0017`）：

1. `src/seven_deck/adapters/<应用>.py`：`authenticate`（服务端代登录）与
   `check`/`check_token`（验会话还活着吗）；
2. `src/seven_deck/sso.py` 的 `APPS` 表里加一条：主机名片段、公网/内网地址、
   注入方式（`localstorage` / `cookie` / `browser_login`）、落点白名单、注入 JS。

票据、凭据库、绑定接口、帮手页、页面绑定行与卡片识别都从那张表读，**不用改**。
（另外还要：`.env` 加该应用的内网地址、前置加一段 server block、Lucky 规则改指
那个端口——这三样是部署动作，不是代码。）

```bash
# 推送到 NAS（必须比对 md5；不要用 base64 管道，会静默截断）
# 打包与推送（必须比对 md5；不要用 base64 管道，会静默截断）
# 排除 .data：NAS 上那份是真数据，本地的是测试留下的
# 排除 __pycache__：容器 import 出来的 .pyc 属 root，解包时会被 Permission denied 打断
tar --no-xattrs --no-mac-metadata -czf /tmp/sd.tar.gz \
  --exclude=.venv --exclude=.env --exclude=.data --exclude=.pytest_cache \
  --exclude=__pycache__ --exclude='*.pyc' --exclude=.DS_Store .
md5 -q /tmp/sd.tar.gz
cat /tmp/sd.tar.gz | ssh nas 'cat > /tmp/sd.tar.gz && md5sum /tmp/sd.tar.gz'
ssh nas 'cd /volume5/docker/dockge/stacks/seven-deck && tar xzf /tmp/sd.tar.gz && rm /tmp/sd.tar.gz'
ssh nas 'cd /volume5/docker/dockge/stacks/seven-deck && /usr/local/bin/docker-compose -f compose.yaml -p seven-deck up -d --force-recreate'
```
