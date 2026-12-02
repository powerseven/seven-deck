# `src/seven_deck` 分层结构评估报告

| 项 | 值 |
|---|---|
| 平台工作项 | `issue-1796119423168335664` |
| 提出者 | 七小家 |
| 决策级别 | `review`（需人工验收） |
| 仓库 | `seven-deck`（github `powerseven/seven-deck`） |
| 基线 commit | `05349a20a4441f0630d2bac3e177b0299c1483d5` |
| 工作分支 | `feature/requirement-11-20261202-0654` |
| 评估日期 | 2026-12-02 |
| 评估对象 | `src/seven_deck/**/*.py`，共 61 个 |
| 报告性质 | **只读架构盘点。本工作项不移动、拆分、重命名、删除任何源码，不改测试/前端/配置** |

> **陈述分类约定**：本报告每条结论都尽量标成 **事实**（命令或 `file:line` 可证）、**推断**（基于事实的判断，带置信度）、**建议**（目标分层与迁移，尚未执行）。建议不等于现状。
>
> **证据基线**：所有行号以 `05349a2` 为准。若分支前进，必须重跑附录 B 的命令并更新行号；不能把旧行号套到新代码上。

---

## 0. 一页结论

**事实**

1. 当前不是“61 个文件平铺在 `seven_deck/` 下”。实际是 **42 个顶层 `.py` + `adapters/` 下 19 个 `.py` = 61**；`src/seven_deck` 下只有两个目录：包根与 `adapters/`。不存在 `api/`、`web/` Python 子包（`web/` 在仓库根，是静态前端）。基线检出 `._*` 为 **0** 个。
2. `adapters/` 是当前唯一被物理隔离、且边界基本成立的层：19 个文件按服务/协议拆分（MoviePilot 按 0016/0038 拆成 `moviepilot.py` 与 `moviepilot_dl.py` 两个文件）；其中 15 个服务适配器复用 `adapters/base.py` 的统一契约（`Adapter` 基类、`make_client`、`AuthError`/`WriteError`），`hermes_agents.py`/`octop_chat.py` 是 AI 协议适配，`base.py` 本身是契约、`__init__.py` 是空包标记。
3. 其余 42 个顶层文件没有物理分层，但可按职责读出 **入口/传输、领域编排、身份与安全、状态与持久化、配置与契约、AI、横切** 七类（第 2.3 节）。其中 **“展示/静态资源”没有独立文件**，职责寄居在 `main.py` 的多个 handler 与 `app.mount` 里。
4. `main.py` 3140 行、111 条 HTTP 路由装饰器（108 个唯一 handler 函数，因 `published_page`/`api_publish_page`/`music_page` 各挂两条路径）、1 个 `@app.middleware("http")` + 4 个 `add_middleware`（McpHttp/NoCacheHtml/MusicGate/SecurityHeaders）、33 条包内模块出边，同时承担应用组装、身份/SSO、发布页、音乐/播放器、收藏、通知、静态文件响应与展示拼装。这是当前最大的结构风险。
5. 静态 import 图中存在 **唯一一个大小 > 1 的强连通分量**：`users ↔ vault`。两个方向的边都在函数体内（`src/seven_deck/users.py:239`、`src/seven_deck/vault.py:234`、`src/seven_deck/vault.py:285`），运行时靠延迟导入避免真正的 import 环；只算模块级 import 时无环。
6. 有 11 处边界问题/候选（第 3 节），其中证据最硬的两条是：
   - `main.py` 的入口层直接做身份/SSO 编排与外部 HTTP 调用（`main.py:224`、`277`、`2183`、`232`、`245` 等）；
   - `adapters/moviepilot_dl.py` 作为适配器反向依赖 `users`/`vault`/`audit`（`:20-21`、`:41-46`、`:56`、`:172`），直接触碰身份与审计。
7. 另有 6 处“看似越界、但不应判为越界”的刻意设计（第 3.3 节），包括 `adapters/base.py` 的统一客户端/异常契约、`sso.py` 的 `APPS` 单表、单进程同时供前端、`models.py` 的跨层契约、`main.py` 的启动/降级顺序。

**推断（置信度：中高）**

8. 当前代码不是“没有分层”，而是 **分层只落在 `adapters/` 一处，其余层只存在于命名和习惯里**。新人判断“新代码放哪”缺少可执行判据，确实会出现同一职责散落多处（写编排、外部 HTTP、持久化、鉴权中间件都能找到两到三处实现）。

**建议（本工作项不执行）**

9. 目标形态建议 `api/`（传输）+ `domain/`（用例）+ `identity/`（身份/凭据）+ `adapters/`（外部 I/O）+ `infra/`（配置/审计/存储/探测），保留 `models.py` 作为跨层契约、保留入口文件。依赖方向固定为 `api → domain/identity → adapters → infra`，适配器不得反向依赖 `api`/`domain`/`identity`。
10. 迁移分 5 步，**第一步只补分层文档 + 依赖方向测试，不动物理文件**；之后依次收敛静态资源出口、按路由域分批迁出 `main.py`、把外部 I/O 归位到适配器、最后处理领域/持久化归位与 `users ↔ vault` 环。每步可单独合并、单独回滚、单独验证（第 6 节）。
11. 有 7 项明确“不建议动”（第 7 节），首要的是 `adapters/base.py`、`sso.py` 的 `APPS` 单表、`main.py` 的单进程静态服务与启动顺序、`models.py` 契约。为了目录整洁去动它们，风险大于收益。

---

## 1. 方法与范围

### 1.1 基线与环境

| 项 | 实测值 | 说明 |
|---|---|---|
| 工作目录 | 仓库根（`seven-deck/`） | 所有命令在此执行 |
| 基线 commit | `05349a20a4441f0630d2bac3e177b0299c1483d5` | `git rev-parse HEAD` |
| 分支 | `feature/requirement-11-20261202-0654` | `git branch --show-current` |
| `python3` | 3.11.2（`PATH`） | **未用于 AST**：`ask.py:290` 的 3.12 f-string 在 3.11 下解析失败（已实测） |
| Python 3.12 | `/app/python/bin/python3.12` | 仅用于只读 AST/统计脚本，不用于启动应用或跑测试 |
| `uv` | **不在 `PATH`**（`command -v uv` 为空） | 因此本报告**没有运行** `uv run pytest`，也不声称测试通过 |
| `node` / 浏览器 | 未使用 | 本任务不涉及版式，未做 375px 验证 |
| 外部服务 / 凭据 | 未访问 | 未读取 `.env`，未连接 Emby/ABS/Calibre/WeKnora 等 |
| 决策记录 | 82 个文件（`spec/decisions/`） | 仅作为“合理例外”的依据 |
| 测试文件 | 44 个（`tests/`） | 仅用于判断模块被谁使用，未运行 |

> **关于 `uv` 的如实记录**：`AGENTS.md` 要求 Python 环境一律 `uv`。本环境 `uv` 缺失，报告阶段也不需要 pytest 作为分层结论的证据（见 1.6），因此没有用裸 `python3` 冒充项目命令。AST 分析用 3.12 解释器执行，属于只读静态分析，不启动应用。

`git` 在本沙箱需要先清掉畸形的 `GIT_CONFIG_*` 变量，否则报 `missing config key GIT_CONFIG_KEY_0`。本报告后续 `git` 命令均使用：

```bash
env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT \
    -u GIT_CONFIG_KEY_0 -u GIT_CONFIG_VALUE_0 git status --porcelain
```

### 1.2 检索范围与排除项

**范围内**

- `src/seven_deck/**/*.py` 全部 61 个文件（42 顶层 + 19 `adapters/`）。
- 只读参考：`AGENTS.md`、`spec/decisions/*.md`、`web/`（判断静态边界）、`tests/`（判断模块被谁使用）、`services.yaml`、`compose.yaml`、`pyproject.toml`。

**排除项**

- `.git/`、`.data/`、`__pycache__/`、`._*`（macOS 元数据；基线检出 0 个）。
- `web/` 的内部结构不评估（只在“后端是否越过静态页边界”时作为参照）。
- 真实外部服务、`.env`、宿主机路径、运行时数据。

### 1.3 判定口径（可执行，不只用形容词）

**层的判据**

| 代码 | 层 | 文件里出现什么才算 | 不该出现什么 |
|---|---|---|---|
| T | 入口 / 传输 | `@app.*`、`APIRouter`、ASGI middleware、协议转换（MCP/CLI/stdio） | 业务规则、直接读写 `.data`、直接调外部服务 |
| A | 适配器 / 外部 I/O | 位于 `adapters/`，导入 `adapters.base.make_client`，返回 `AdapterResult`/`ResumeHit` 等内部模型，自己吞服务异常 | 导入 `main`/`ask`/`mcp_tools`/`users`/`vault`，做身份解析或审计 |
| D | 领域编排 | 组合多个适配器/持久化/身份，函数名是业务动作（`build_brief`、`search_all`、`ask`、`sync_index`） | HTTP 状态码、路由装饰器、直接拼 HTML |
| P | 状态与持久化 | 经 `audit.data_dir()` 定位，负责 JSON/日志的读写与原子性 | 业务规则、外部 HTTP |
| I | 身份与安全 | 会话、凭据、令牌、绑定、SSO 表；导入 `users`/`vault`/`sso`/`handoff`/`publish_tokens` | 直接注册路由（应在 T）、直接调外部服务（应在 A） |
| AI | AI / 对话 | LLM 客户端、意图/对话适配（`llm`、`ask` 的 LLM 部分、`hermes_agents`、`octop_chat`） | 用 LLM 结果直接写库 |
| C | 配置与注册表 / 契约 | `config.py`、`registry.py`、`models.py`、`audit.py` 等被多层复用的锚点 | 拥有业务状态、发外部请求 |
| V | 展示 / 静态资源边界 | 读 `web/` 文件、`FileResponse`/`HTMLResponse`、produce HTML | 出现在领域/适配器层 |
| X | 横切工具 | 被多层复用且不拥有业务状态（包元信息、健康探测） | 持有用户数据 |

**“越界”的判据**（三条同时成立才判）

1. 某文件/函数的主职责属于层 A，但它**直接实现**了层 B 的职责；
2. 该实现不是“上层调用下层接口”（依赖方向允许 `api → domain → adapters → infra`），而是绕过了下层接口；
3. 无法用现有决策记录或 `AGENTS.md` 硬规则解释为刻意设计。

只“跨层调用”不自动等于越界。每条例外都必须引用 `AGENTS.md` 行号或 `spec/decisions/NNNN`，不能凭“看起来合理”。

### 1.4 与任务书叙述不一致的三处前提（P1–P3）

| # | 任务书叙述 | 基线实测 | 证据命令 | 本报告处理 |
|---|---|---|---|---|
| P1 | 有 `adapters`、`api`、`web` 等子目录 | `src/seven_deck` 下**只有 `adapters/` 一个子目录**；不存在 `api/`、`web/` Python 子包；仓库根 `web/` 是静态前端 | `find src/seven_deck -type d`；`find src/seven_deck -mindepth 1 -maxdepth 1 -type d` | 按真实目录写；**不虚构** `api/`/`web/` 层；“静态/展示职责堆在 `main.py`”作为现状事实分析 |
| P2 | 另有 54 个 macOS `._*` 元数据文件 | 基线检出 **0 个**；`.gitignore` 的 `._*` 规则已生效 | `find src/seven_deck -name '._*' \| wc -l` → `0` | 不计入 61；只写“基线检出为 0” |
| P3 | 61 个真实源码平铺在 `seven_deck/` 下 | 61 = **42 顶层** + **19 `adapters/`**（含两个 `__init__.py`） | 三条 `find ... \| wc -l` 分别为 61/42/19 | “平铺”只对顶层 42 个成立；报告区分两层，不把 61 个说成同一层 |

### 1.5 陈述分类与写作规则

- **事实**：代码行、命令输出、决策记录原文可直接复核。
- **推断**：基于事实的判断，标注置信度；不写成“已证明”。
- **建议**：目标分层、迁移步骤、改进项；明确“本工作项不执行”。
- 每个“职责归属/越界/依赖”结论至少满足其一：`file:line`、可复现命令 + 真实输出、决策记录编号。没有证据的写“待确认”。

### 1.6 限制

1. **静态分析不等于运行时**：AST 只看 import 语句，看不到 `importlib.import_module`、`sso.APPS` 里的字符串引用、FastAPI 依赖注入、测试对内部函数的直接调用。
2. **没有跑测试**：本工作项是纯文档，pytest 不是分层结论的证据；`uv` 也不在 `PATH`。报告不声称“行为不变”，只说“源码零改动”。
3. **没有做前端/版式验证**：本任务不需要，未使用浏览器。
4. **行号会漂移**：所有证据以 `05349a2` 为准；分支前进必须重跑附录 B。
5. **未评估 `web/` 内部结构**，只把“后端是否直接读 `web/` 文件”作为展示边界证据。

---

## 2. 当前实际分层

### 2.1 目录树（由命令生成，排除 `.git`/`.data`/`__pycache__`/`._*`）

```text
src/seven_deck/                        42 个 .py
├── __init__.py  __main__.py  annotations.py  ask.py  audit.py
├── bindcheck.py  book_session.py  bookmarks.py  brief.py  chatlog.py
├── cli.py  config.py  family.py  favorites.py  handoff.py  inprogress.py
├── library.py  llm.py  main.py  mcp_http.py  mcp_server.py  mcp_tools.py
├── models.py  music_playlists.py  pages.py  player.py  plays.py  probe.py
├── proxy.py  publish_tokens.py  registry.py  reminders.py  resumes.py
├── search.py  snapshot.py  sso.py  stacks.py  summaries.py  users.py
├── vault.py  watcher.py  writes.py
└── adapters/                          19 个 .py
    ├── __init__.py  abs.py  base.py  calibre.py  dockge.py  dsm.py
    ├── emby.py  hermes.py  hermes_agents.py  kavita.py  lucky.py
    ├── moviepilot.py  moviepilot_dl.py  nba.py  octop.py  octop_chat.py
    ├── qbittorrent.py  stirling.py  weknora.py
```

**事实**：`find src/seven_deck -type d` 只返回两行——`src/seven_deck` 与 `src/seven_deck/adapters`。树中**没有** `api/`、`web/` 子目录；也没有第三层。

### 2.2 61 的构成

```text
61 = 42（包根 .py，含 __init__.py、__main__.py）
   + 19（adapters/*.py，含 adapters/__init__.py、adapters/base.py）
```

两个 `__init__.py` 都是包标记：包根 3 行（docstring + `__version__`），`adapters/__init__.py` 0 行。它们仍计入 61，因为验收口径是“所有 `.py` 文件”；附录 A 逐个列出。

### 2.3 分层表（当前实际，共 61 个文件）

| 层 | 文件数 | 代表文件（不是全部） | 判据与证据 |
|---|---:|---|---|
| T 入口/传输 | 7 | `main.py`、`__main__.py`、`cli.py`、`mcp_http.py`、`mcp_server.py`、`mcp_tools.py`、`proxy.py` | `main.py:163` `create_app()`、111 条路由装饰器 + 1 条 `@app.middleware`（另有 4 个 `add_middleware`）；`proxy.py:160-172` 4 条路由；`mcp_http.py:12` 中间件 |
| A 适配器/外部 I/O | 21 | `adapters/` 19 个 + `stacks.py`、`music_playlists.py` | 15 个服务适配器导入 `adapters/base.py` 的契约（子类化 `Adapter` 或复用 `make_client`/异常类）；`hermes_agents`/`octop_chat` 走各自 AI 协议；`stacks.py:29` 读 Dockge 栈目录；`music_playlists.py:20` 扫本地 `.m3u` |
| D 领域编排 | 13 | `brief.py`、`snapshot.py`、`search.py`、`inprogress.py`、`player.py`、`pages.py`、`writes.py`、`library.py`、`ask.py`、`bookmarks.py`、`reminders.py`、`watcher.py`、`summaries.py` | `snapshot.py:95` 组合 5 个适配器；`search.py:102` 组合 3 个；`writes.py:54` 写编排；`library.py:104` 索引编排 |
| P 状态与持久化 | 5 | `chatlog.py`、`favorites.py`、`plays.py`、`resumes.py`、`annotations.py` | 均 `from .audit import data_dir`，各自 `_load/_save`（如 `chatlog.py:24`、`favorites.py:19`、`plays.py:24`、`resumes.py:24`、`annotations.py:25`） |
| I 身份与安全 | 8 | `users.py`、`vault.py`、`sso.py`、`handoff.py`、`publish_tokens.py`、`family.py`、`book_session.py`、`bindcheck.py` | `users.py:31` 账号文件；`vault.py:37` 凭据；`sso.py:214` `APPS` 单表；`handoff.py:99` 票据；`publish_tokens.py:57` 令牌 |
| AI / 对话 | 1（主层） | `llm.py` | `llm.py:1` 外部 LLM 客户端；另有 `ask.py`、`adapters/hermes_agents.py`、`adapters/octop_chat.py` 兼 AI 职责 |
| C 配置与契约 | 5 | `config.py`、`registry.py`、`models.py`、`audit.py`、`probe.py` | `config.py:33` `Settings`；`registry.py:13` 读 `services.yaml`；`models.py:8` 数据契约；`audit.py:12` `data_dir()`；`probe.py:22` 健康探测 |
| V 展示/静态资源 | **0 个独立文件** | 职责在 `main.py` | `main.py:893` 读 `web/index.html`、`:1078` 读 `admin.html`、`:1538`/`:1547`/`:2577` `FileResponse`、`:3127` `app.mount("/", StaticFiles(...))` |
| X 横切工具 | 1 | `__init__.py` | 包版本唯一源（`__init__.py:1`，decisions/0083） |

合计：7 + 21 + 13 + 5 + 8 + 1 + 5 + 0 + 1 = **61**。

> **事实**：V 层是“0 个独立文件”。静态页不是由某个 Python 模块拥有，而是散在入口层的多个 handler 与一次 `app.mount` 里。这是“展示职责进入 Python”的直接证据，也是第 3.2 节 B3 的对象；但 `app.mount` 本身是硬规则 1 要求的合理设计（见 3.3 E3）。

### 2.4 观测到的依赖方向

按“谁 import 谁”统计（含函数内延迟导入；口径见第 4.1 节）：

| 观测 | 事实 |
|---|---|
| 被最多模块依赖的底层锚点 | `config` 入度 26、`adapters.base` 入度 25、`audit` 入度 20、`models` 入度 10、`registry` 入度 8 |
| 出度最大的模块 | `main` 33、`ask` 17、`mcp_tools` 16、`snapshot` 9、`library` 8 |
| 正常方向 | 领域模块 import 适配器：`snapshot`、`search`、`player`、`writes`、`library`、`watcher`、`ask` 等 |
| 反向依赖（越界候选） | `adapters/moviepilot_dl.py:20-21` import `users`、`vault`、`audit`；`adapters/calibre.py:8`、`adapters/nba.py:21` import `registry` |
| 身份/领域直接外部 I/O | `family.py:28`、`inprogress.py:22`、`summaries.py:29` 直接 `import httpx`；`book_session.py:14-16`、`bindcheck.py:8-9` 直接 `urllib` |

**推断（置信度：高）**：底层锚点（`config`/`base`/`audit`/`models`）的入度集中，说明“共享基础设施”事实上已经存在，只是没有归入一个 `infra/` 目录；顶层模块的出度集中（`main`/`ask`/`mcp_tools`）说明这三个是“上帝模块”，也是迁移应优先拆的对象。

### 2.5 体量分布（前 10，`wc -l`）

| 文件 | 行数 | 备注 |
|---|---:|---|
| `src/seven_deck/main.py` | 3140 | 111 条路由 + 中间件 + 静态 + 应用组装 |
| `src/seven_deck/ask.py` | 1411 | 意图解析 + 工具分发 + LLM + 待确认状态 |
| `src/seven_deck/adapters/emby.py` | 1043 | 单服务适配器，体量大但职责单一 |
| `src/seven_deck/mcp_tools.py` | 823 | MCP 工具注册 + 部分写编排 |
| `src/seven_deck/users.py` | 576 | 账号/会话/令牌 |
| `src/seven_deck/adapters/abs.py` | 470 | 单服务适配器 |
| `src/seven_deck/inprogress.py` | 401 | 五泳道聚合，含 3 处直连 HTTP |
| `src/seven_deck/vault.py` | 377 | 凭据保险柜 + 播种 |
| `src/seven_deck/sso.py` | 367 | `APPS` 单表 + 注入模板 |
| `src/seven_deck/family.py` | 339 | 一处建号，含 6 处直连 HTTP |

> **推断（置信度：中）**：体量本身不是越界证据。`adapters/emby.py` 1043 行仍是单一适配器，不应因为“太长”就拆；`main.py`、`ask.py`、`mcp_tools.py` 的问题不是长度，而是**同一文件里混了多个层**（第 3 节给证据）。

---

## 3. 职责越界

### 3.1 汇总表

| 编号 | 现象 | 关键证据 | 现在在哪层 | 本该在哪层 | 影响 | 置信度 |
|---|---|---|---|---|---|---|
| B1 | `main.py` 入口层直接做身份/SSO/授权编排 | `main.py:224`、`:277`、`:1555`、`:2183`、`:3096` | T | I / D | 身份规则难单测、难复用；改 SSO 要动 3140 行入口文件 | 高 |
| B2 | `main.py` 入口层直接发外部 HTTP | `main.py:232`/`:245`、`:299`/`:303`、`:357`/`:361`、`:409`/`:414`、`:2162`/`:2165`、`:2910`/`:2928` | T | A | 绕过 `make_client`/`AuthError` 契约，超时/TLS/异常口径不统一 | 高 |
| B3 | 入口 handler 各自读 `web/` 文件/拼 HTML | `main.py:893`、`:1078`、`:1538`、`:1547`、`:2577`、`:3125` | T（兼 V） | V / `api/static` | 静态资源出口分散；改缓存/安全头要逐处找 | 中 |
| B4 | 适配器反向依赖身份/审计 | `adapters/moviepilot_dl.py:20-21`、`:41-46`、`:56`、`:172` | A | D / I | 适配器不可独立测试；身份解析与审计耦合进外部 I/O | 高 |
| B5 | 外部 HTTP 散落在顶层领域/身份模块 | `family.py:75`、`:112`、`:133`、`:164`、`:176`、`:185`；`inprogress.py:81`、`:153`、`:195`；`summaries.py:176`；`book_session.py:39`、`:91`；`bindcheck.py:21`、`:52` | D / I | A | 每处自带超时/证书/错误处理，硬规则 2/3 的“适配器统一兜底”被绕过 | 高 |
| B6 | 路由定义散落三处 | `main.py` 111 条；`proxy.py:160-172` 4 条；`mcp_http.py:12`/`:34` 拦截 `/mcp` | T（分散） | T（统一出口） | “路由全在 main.py”是假象；改入口协议要搜多处 | 高 |
| B7 | 持久化按域分散，审计只覆盖部分写操作 | 13 个模块各自用 `data_dir()` 定义存储位置：`users.py:31`、`vault.py:37`、`bookmarks.py:25`、`annotations.py:25`、`favorites.py:20`、`plays.py:25`、`resumes.py:25`、`chatlog.py:25`、`reminders.py:30`、`publish_tokens.py:29`、`pages.py:34`、`watcher.py:43`、`summaries.py:31`/`:34` | P（分散） | P（`infra/store`） | 原子写/权限/迁移逻辑重复；没有统一仓储入口 | 中 |
| B8 | 写路径的“预览/确认”语义不一致：MCP 有 `apply`，HTTP 收藏路由直接写 | `main.py:2303-2364`；`mcp_tools.py:367-440`、`:460`；`writes.py:40-52` | T / T / D | D（一处写审计入口） | 三处都写入并调 `audit.record`，但只有 MCP 与 `writes.py` 支持预览；按“同一规则三套实现”合并会改变 HTTP 契约 | 高（事实） |
| B9 | 命名假边界：同一文件里 `sso` 指两个模块 | `main.py:29` `handoff as sso`；`main.py:233` `sso as _sso` | T | I（命名） | 新人误读；搜索 `sso.` 得到两种语义 | 高（事实） |
| B10 | 配置字面量散落（内网地址/域名） | `book_session.py:23`、`:58`；`bindcheck.py:52`；`main.py:300` | D / I / T | C（`config.py`） | 地址策略（0082）被绕过；换环境要改代码；具体值本报告不复述 | 高 |
| B11 | 适配器用 `registry.service_url` 取地址 | `adapters/calibre.py:8`、`:266`；`adapters/nba.py:21`、`:81` | A | A（地址由 config 注入） | 适配器依赖“卡片注册表”；`calibre` 用于输出链接属可接受，`nba` 用作取数兜底属语义混用 | 中（calibre 推翻，nba 保留） |

> 说明：B1–B10 是“越界/边界问题”，B11 是“候选经核实后部分推翻、部分保留”。每条至少一个 `file:line`，均可 `sed -n` 复核。

### 3.2 逐条证据

#### B1 · `main.py` 入口层直接做身份/SSO/授权编排

**事实**

- `main.py:276` 注册 HTTP 中间件，`:277` 定义 `_sso_from_calibre`；函数体内包含“读 Cookie 头 → 判断 deck/CW 会话 → 调 reader 验会话 → 比对用户名 → 重种 cookie”的完整身份决策树（`main.py:277-340` 起）。
- `main.py:224` 定义 `_cw_silent_login`，用 vault 里的 Calibre 账密在服务端登一次并返回 session（`:232-260`）。
- `main.py:1555` 定义 `api_login`、`:2183` 定义 `api_bind_post`；后者在 handler 内完成参数校验、`sso.get/resolve` 代登录、`vault.set_credential`、Emby server_id 兜底、`audit.record`（`main.py:2183-2241`）。
- `main.py:3096` 定义 `_MusicGate` ASGI 中间件，直接做“音乐接口必须有 Emby 身份”的授权判断（`:3096-3121`）。

**推断（置信度：高）**：这些是身份/安全层的规则，不是协议转换。放在入口层导致：
- 无法在不启动 FastAPI 的情况下单测 SSO 决策；
- `users`/`vault`/`sso` 的规则与 HTTP 细节（Cookie、状态码、重定向）焊死；
- 任何身份规则变更都要改最大的文件。

**建议**：把“会话判定、登录、绑定、授权门”迁到 `identity/`（或 `domain/identity`），入口只保留“解析请求 → 调身份服务 → 映射响应”。

#### B2 · `main.py` 入口层直接发外部 HTTP

**事实**：以下位置在 handler/中间件函数体内 `import httpx` 并新建 `AsyncClient`：

| 行 | 上下文 |
|---|---|
| `main.py:232` / `:245` | `_cw_silent_login` 登 Calibre-Web |
| `main.py:299` / `:303` | `_sso_from_calibre` 调 reader 验会话 |
| `main.py:357` / `:361` | 同一中间件的另一条验会话路径 |
| `main.py:409` / `:414` | 同一中间件的会话/用户核对 |
| `main.py:2162` / `:2165` | `api_handoff` 调 reader |
| `main.py:2910` / `:2928` | 音乐流/播放接口 |

**推断（置信度：高）**：这些调用没有走 `adapters/base.make_client`，因此拿不到统一的 TLS 校验、超时、重试与 `AuthError`/`WriteError` 分类。硬规则 3 要求“一个服务挂了不能拖垮整页”，而入口层的裸 `httpx` 只能各自 try/except，降级行为不一致。

**建议**：把外部调用收进对应适配器（Calibre-Web、reader、Emby），入口只调领域/适配器接口；至少统一走 `make_client`。

#### B3 · 入口 handler 各自读 `web/` 文件/拼 HTML

**事实**

- `main.py:893`：`api_version` 直接 `read_bytes()` 读 `web/index.html` 算 md5。
- `main.py:1078`：`admin_users_page` 直接读 `web/admin.html` 并 `HTMLResponse`。
- `main.py:1538`、`:1547`：`webmanifest`/`service_worker` 直接 `FileResponse(ROOT / "web" / ...)`。
- `main.py:2577`：`music_page` 直接 `FileResponse(ROOT / "web" / "music.html")`。
- `main.py:3125`/`:3127`：`web_dir = ROOT / "web"` 后 `app.mount("/", StaticFiles(...))`。

**判断**：`app.mount` 是**合理例外**（硬规则 1：一个进程同时做前后端，见 3.3 E3）。本条只针对“每个 handler 自己找文件、自己拼 HTML/响应头”的分散实现：它让静态出口没有单一位置，缓存策略（`main.py:1549-1552`）与安全头（`:3068`）只能靠约定。

**建议**：入口内部收敛到一个 `api/static.py`（或等价小模块）统一读文件/设头，`main.py` 只挂载；**不必**拆成独立前端服务。

#### B4 · 适配器反向依赖身份/审计

**事实**：`adapters/moviepilot_dl.py` 顶部：

```python
from .. import users, vault          # :20
from ..audit import record           # :21
```

函数体内：

- `:41` `users.find_user(actor)`、`:42`/`:46` `vault.has(...)`、`:44` `users.list_users()`；
- `:56` `vault.get_credential(uid, "moviepilot")`；
- `:172` `record(...)` 写审计。

**推断（置信度：高）**：这违反硬规则 2“适配器只负责拉数据 + 统一字段”和 0001 的分层。适配器现在承担了“用谁的账号、凭据够不够、写不写审计”的领域/身份决策，导致：
- `moviepilot_dl` 无法独立于 `users`/`vault` 测试；
- 身份查找失败会以 `WriteError` 从适配器抛出，错误语义跨层；
- 换账号/凭据模型会改适配器。

**建议**：适配器只接受显式的 `uid`/token/凭据参数；由 `domain/`（或 `mcp_tools` 的调用方）解析身份、决定审计。迁移步骤 4 单独处理。

#### B5 · 外部 HTTP 散落在顶层领域/身份模块

**事实**（`import httpx` 的位置与调用点）：

| 模块 | 证据 | 对外服务 |
|---|---|---|
| `family.py` | `:28` import；`:75`、`:112`、`:133`、`:164`、`:176`、`:185` 新建 `AsyncClient` | Emby / ABS / reader 建号与删号 |
| `inprogress.py` | `:22` import；`:81`、`:153`、`:195` | ABS / reader / Emby 取“正在进行的” |
| `summaries.py` | `:29` import；`:176` | 抓取外部网页做摘要 |
| `book_session.py` | `:14-16` import `urllib`；`:39`、`:91` | Calibre-Web 会话验证/登录 |
| `bindcheck.py` | `:8-9` import `urllib`；`:21`、`:52` | 各服务绑定有效性探测 |

**推断（置信度：高）**：这是“同一职责（外部 I/O）散落多处”的主要来源。尤其 `book_session.py` 的 CW 登录与 `adapters/calibre.py` 的 `authenticate` 是同一件事的两套实现；`family.py` 一边 import 适配器（`:31`），一边自己写 HTTP，等于绕过适配器。

**建议**：按服务归位到 `adapters/`，领域模块只编排；对“抓任意网页”的 `summaries`，抽一个明确的 fetch 适配器，保留 SSRF 防护（`summaries.py:82` 起有公网 IP 校验）。

#### B6 · 路由定义散落三处

**事实**

- `main.py`：111 条 `@app.(get|post|put|delete|patch)`；`grep -c` 实测 111。
- `proxy.py:160`、`:164` 定义 2 条 `@app.api_route`；`:168`、`:172` 定义 2 条 `@app.websocket`。
- `mcp_http.py:12` 的 `McpHttpMiddleware` 在 `:34` 判断 `path.rstrip("/") != MCP_PATH`（`:9` 定义 `MCP_PATH = "/mcp"`），自行接管 `/mcp`；`main.py:3043` 安装。

**推断（置信度：高）**：因此“入口只有 `main.py`”不成立。对评审的影响：新增/排查路由时只搜 `main.py` 会漏掉 ABS 代理与 MCP。迁移时若只快照 `main.py` 的装饰器数量，也会漏。

**建议**：不要求把所有路由塞回 `main.py`；而是明确“传输层可以有多个模块”，并在迁移步骤 2/3 用**完整 `app.routes` 快照**（不是 grep `@app`）验证。

#### B7 · 持久化按域分散，审计只覆盖部分写操作

**事实**

13 个模块各自定义存储路径：

```text
users.py:31        _USERS_FILE = data_dir() / "users.json"
vault.py:37        _VAULT_FILE = data_dir() / "vault.json"
bookmarks.py:25    _FILE = data_dir() / "bookmarks.json"
annotations.py:25  _FILE = data_dir() / "annotations.json"
favorites.py:20    return data_dir() / "favorites.json"
plays.py:25        return data_dir() / "plays.log"
resumes.py:25      return data_dir() / "resume.json"
chatlog.py:25      return data_dir() / "chat.json"
reminders.py:30    return data_dir() / "reminders.json"
publish_tokens.py:29  return data_dir() / _FILE
pages.py:34        d = data_dir() / "pages"
watcher.py:43      return data_dir() / "notifications.json"
summaries.py:31    from .audit import data_dir；:34  _FILE = data_dir() / "summaries.json"
```

`audit.record()` 只写 `.data/writes.log`，被 `cli.py:54`、`main.py:2240`/`:2253`/`:2324`/`:2348`/`:2362`、`mcp_tools.py:463`、`library.py:198`、`pages.py:135` 调用；它**不是**通用仓储，也不覆盖 `users`/`vault`/`favorites` 等日常写入。

**判断**：这是“持久化职责分散”，不是明确的错误。所有模块都通过 `audit.data_dir()` 定位，方向是对的；问题是没有统一的原子写/权限/迁移工具，13 个模块各自实现读写（`users`/`vault`/`bookmarks`/`annotations`/`favorites`/`chatlog`/`reminders`/`publish_tokens`/`summaries` 用 `_load/_save`，`plays` 是追加日志，`pages` 是目录，`watcher` 还另有状态/已读文件）。`summaries.py:65-71` 用临时文件 + `chmod(0o600)` 落盘，是同一个模式的又一实现。

**建议**：先抽 `infra/store`（原子 JSON 读写 + 0600 权限），不改变各文件格式与路径；迁移步骤 5 做，优先级低于 `main.py` 拆分。

#### B8 · 写路径的“预览/确认”语义不一致，写 + 审计重复

**事实**

- `writes.py:40-52`：`_preview()` 返回 `{ok, applied:false, tool, before, after, note}`（`note` 为“只是预览”提示；有 `item` 时再带上）；`:54` 起 `set_emby_progress` 等在 `apply=true` 后写入、`_poll` 复查、再 `record(...)`。这是完整执行硬规则 8 的实现，但对象是播放进度/已看/暂停等，不是收藏。
- `mcp_tools.py:367-440`：`tool_add_bookmark`/`tool_edit_bookmark`/`tool_delete_bookmark` 各自实现 `if not apply: return {"preview": True, ...}`，确认后写 `bookmarks.*` 并调 `record_write`（`:460`）；没有像 `writes.py` 那样写后复查。
- `main.py:2303-2364`：`/api/bookmarks` 的 POST/PATCH/DELETE 路由**没有** `apply`/预览参数，直接 `bm.add`/`bm.update`/`bm.delete`，随后调 `audit.record`（`:2324`/`:2348`/`:2362`）。

**推断（置信度：高）**：三处的共同点是“改状态 + 写审计”，所以写审计入口确实重复；但预览/确认并不是同一套规则：`writes.py` 是“预览 → apply → 写 → 复查 → 留痕”，MCP 收藏工具是“预览 → apply → 写 → 留痕”，HTTP 收藏路由是“直接写 → 留痕”。把它们都描述成“同一规则三套实现”会把 HTTP 契约误读成缺了 `apply` 参数，进而按错误前提合并。

**建议**：先抽一个只负责“写后审计”的共享入口（不改变三条路径的对外契约）；是否给 HTTP 收藏路由增加预览/确认，属于行为变更，应另开决策记录再定。迁移步骤 3/5 只做审计入口收敛，不强行把 HTTP 路由改成 MCP 的 `apply` 语义。

#### B9 · 命名假边界：`main.py` 里 `sso` 指两个模块

**事实**

```python
main.py:29    from . import users, vault, handoff as sso
main.py:233   from . import sso as _sso
main.py:695   from . import sso
...
```

`handoff` 是“一次性票据”，`sso` 是“应用登录配方表”；两者被同一个名字 `sso` 覆盖。`main.py:29` 之后，`sso.issue/consume` 实际指 handoff；`:233` 之后局部 `_sso` 才指真正的 `sso`。

**推断（置信度：高）**：这是命名造成的假边界，不是行为缺陷。但它会让新人误以为 `sso` 模块负责票据，或以为 handoff 是 SSO 表。**建议**：迁移时把 `handoff` 明确命名为 `handoff`/`ticket`，禁止再用 `as sso` 别名。

#### B10 · 配置字面量散落（内网地址/域名）

**事实**（具体值不在本报告复述，避免泄露内网地址）

- `book_session.py:23`：`CW_BASE = "http://<内网地址>:<端口>"` 字面量；`:58` `CW_HOST = "<域名>"` 字面量。
- `bindcheck.py:52`：探测 URL 直接拼 `http://<内网地址>:<端口>/`。
- `main.py:300`：`os.environ.get("READER_URL") or "http://<内网地址>:<端口>"` 兜底字面量。

**推断（置信度：高）**：这些值本应只在 `config.py`/`.env`。硬编码导致：
- 换环境（测试/生产）必须改代码；
- 0082 的“内容走公网、管理走 Tailscale”地址策略被绕过；
- 测试无法用环境变量隔离真实地址。

**建议**：全部收进 `Settings`（`config.py:33`），保留环境变量覆盖；迁移步骤 4 顺手做，风险低。

#### B11 · 适配器用 `registry.service_url` 取地址（部分推翻）

**候选 1：`adapters/calibre.py:8` / `:266`**

```python
from ..registry import service_url      # :8
...
base = service_url("calibre")           # :266
deep_link=f"{base}/book/{book_id}"      # :278
image_url=f"{base}/cover/{book_id}"     # :280
```

**判断：推翻“取数地址越界”**。这里 `service_url` 只用于生成 `deep_link`/`image_url` 这类**输出地址**，符合硬规则 6“`*_PUBLIC_URL` 用于写直达链接和封面”。它仍是“适配器 → 注册表”的依赖，但方向是向下（配置/基础设施），且没有用公网地址发请求。**建议**：改为由 `Settings` 注入 `calibre_public_url`，去掉对 `registry` 的 import；**不是**安全/正确性问题。

**候选 2：`adapters/nba.py:21` / `:81`**

```python
from ..registry import service_url      # :21
...
url = getattr(st, "nba_url", "") or service_url("nba")   # :81
...
text = (await get_retry(client, url)).text               # :86
```

**判断：部分保留**。`service_url` 的 docstring 是“取服务的对外地址”，这里却被当作**取数地址的兜底**。按 0082，`nba` 属管理类、`url` 是 Tailscale 内网地址，所以“当前能工作”；但语义上把“输出地址”当“取数地址”用，一旦 `services.yaml` 的 `url` 改成公网就会触发硬规则 6 的反模式（取数绕公网）。**建议**：兜底只用 `Settings.nba_url`，或显式区分 `internal`/`public` 两个 getter；优先级低。

### 3.3 合理例外 / 不建议判为越界

| 编号 | 候选 | 为什么不判越界 | 依据 |
|---|---|---|---|
| E1 | `adapters/base.py` 提供统一 `make_client`/`AuthError`/`WriteError`（`:11` 起，25 个模块引用） | 这是硬规则 2/3 的实现基础：统一超时、TLS、异常分类，让每个适配器自己吞异常。拆掉它会让 15 个服务适配器各写一套 | `AGENTS.md:14-16`；`spec/decisions/0001-architecture.md`；`spec/decisions/0053-abs-auth-error-taxonomy.md` |
| E2 | `sso.py:214` 的 `APPS` 单表 + `:336` 的 `resolve` 字符串引用 | 0017 明确要求“加一个应用只写两处（适配器 + 表一行）”；`auth="calibre:authenticate"` 的字符串引用是表驱动的一部分，改成静态 import 会把表变回 if/elif，且可能引入环 | `AGENTS.md:14`；`spec/decisions/0017-one-stop-login.md` |
| E3 | `main.py:3127` 单进程 `app.mount("/", StaticFiles(...))` | 硬规则 1 要求 `FastAPI` 同时供 API 与静态页，不引入 Node 构建链。为“分层纯净”拆独立前端服务会改变部署与运维模型 | `AGENTS.md:13`；`spec/decisions/0001-architecture.md`；`spec/decisions/0025-pwa.md` |
| E4 | `models.py` 被适配器与领域共用（`:8` 起 5 个 dataclass，入度 10） | 0001 把 `models.py` 定义为跨层数据契约；适配器与领域共用 `AdapterResult`/`ResumeItem` 是设计，不是泄漏。真正的红线是“服务原始字段名不得出 `adapters/`”，不是“模型不能共用” | `AGENTS.md:14-15`；`spec/decisions/0001-architecture.md` |
| E5 | `main.py:177-202` 的 `lifespan`（vault 播种 → watcher 启动 → MCP manager → ABS 连接池收摊） | 启动/降级顺序是部署行为：播种失败不能挡整站、watcher 挂了只影响铃铛、MCP 未配置不阻塞。把这些拆到多个模块会改变异常边界与启动时序，收益低、风险高 | `AGENTS.md:16-20`、`:32`；`spec/decisions/0001`、`0026`、`0006` |
| E6 | `proxy.py` 把 ABS 反向代理放在 `src/seven_deck` 而不是 `adapters/` | 它是字节流转发 + WebSocket，不是“拉数据 + 统一字段”，且刻意不做鉴权（docstring `:14-17`）。放 `adapters/` 会误导为服务适配器；放 `api/` 更合适，但不是越界 | `spec/decisions/0012`；`proxy.py:14-17` |

> **E1–E6 与 B1–B11 不矛盾**：E1–E6 是“跨层共用/刻意集中”，B1–B11 是“绕过下层接口直接实现另一层职责”。判据见 1.3。

### 3.4 结构风险（不是越界，但值得记录）

| 风险 | 证据 | 说明 |
|---|---|---|
| `ask.py` 是“上帝模块” | 1411 行；`parse_intent`（`:296`）、`ask_rules`（`:747`）、`confirm`（`:1025`）、`_run_tool`（`:1219`）、`ask_llm`（`:1331`） | 意图解析、工具分发、待确认状态、任务链、LLM 五件事在一个文件。不是层错，是单一职责问题；拆分优先级低于 `main.py` |
| `mcp_tools.py` 工具层兼写编排 | 823 行；`:367-440` 收藏写；`:460` `record_write` | MCP 工具是“传输契约 + 业务编排”的混合体；与 B8 同源 |
| `main.py` 内部闭包过多 | 153 个 `def`；108 个唯一路由 handler（3 个双路径函数，共 111 条路由装饰器）+ 1 个 `@app.middleware` 全部嵌套在 `create_app()` 内 | 难拆分、难测试；任何路由迁移都要处理闭包捕获的局部状态（如 `_cal_sess_cache`） |
| 测试直接 import 内部实现 | `tests/conftest.py:5` `from seven_deck import users, vault`；`tests/test_annotations.py:16` `from seven_deck import main as deck_main` | 迁移时必须保留 re-export 或同步改测试；这是步骤 3 的主要兼容成本 |

---

## 4. 循环依赖

### 4.1 方法与口径

- 用 `ast.parse` 解析全部 61 个 `.py`，不用正则。
- 同时处理 `ast.Import` 与 `ast.ImportFrom`；相对导入按 `level` 回退：
  - `from . import x` 的 `module is None`，解析为“当前包 + `x`”；
  - `__init__.py` 的模块名归并为包名（`seven_deck.adapters`）。
- 只保留落在 `seven_deck.*` 内的目标；标准库/第三方不计入图。
- 节点 = 61；**绑定数** = 每条 `Import`/`ImportFrom` 的 alias 计数；**唯一边** = 去重后的“模块 → 模块”有向边。
- SCC 用 Tarjan；只列出大小 > 1 的分量。
- 同时跑两种口径：
  - **全量 AST**：包含函数体内的延迟导入（回答“静态 import 图上有没有环”）；
  - **仅模块级**：只取 `tree.body` 的 import（回答“正常 import 时会不会真的成环”）。

### 4.2 命令与真实输出

本环境实测命令（Python 3.12 只读 AST）：

```bash
/app/python/bin/python3.12 /tmp/recon/deps.py
```

真实输出（关键行，完整脚本见附录 B）：

```text
nodes 61
bindings 647          # 所有 Import/ImportFrom 的 alias，含标准库；其中包内绑定 311
unique_pairs 201      # 去重后的模块边（含指向包 __init__ 的边）
SCC>1:
  ['seven_deck.users', 'seven_deck.vault']
  seven_deck.users -> seven_deck.vault @ src/seven_deck/users.py lines [239]
  seven_deck.vault -> seven_deck.users @ src/seven_deck/vault.py lines [234, 285]
```

只算模块级 import 时：

```text
[module] nodes=61 bindings=531 unique_edges=162
[module] SCC>1: none
```

> **口径说明**：647 是“所有 import 绑定”，311 是“包内绑定”（`from . import x` / `from .x import y` 的 alias）。设计阶段预检写的是 311 bindings / 193 unique_pairs；311 与本报告“包内绑定”一致，193 与本报告 201 属于不同脚本的展开口径差异（例如 `from . import x` 是否同时记“包节点 + 子模块”、`from .adapters import a, b` 是否展开到每个子模块）；两边都只用于 SCC 判定，结论一致。**结论不受影响：唯一大小 > 1 的 SCC 仍是 `users ↔ vault`**；报告以本脚本的可复现输出为准。

### 4.3 环路径与运行时解释

**环路径（全量 AST）**

```text
seven_deck.users  →  seven_deck.vault  →  seven_deck.users
        ↑                                      │
        └────────── 同一个环 ───────────────────┘
```

| 边 | 触发位置 | 代码 | 层级 |
|---|---|---|---|
| `users → vault` | `src/seven_deck/users.py:239` | `from . import vault`（在 `public_view()` 内） | 函数内延迟导入 |
| `vault → users`（1） | `src/seven_deck/vault.py:234` | `from . import users as users_mod`（在 `seed_from_env` 内） | 函数内延迟导入 |
| `vault → users`（2） | `src/seven_deck/vault.py:285` | `from . import users as users_mod`（在 `_seed_with_password` 内） | 函数内延迟导入 |

`users.py:238` 的注释直接说明了原因：

```python
# 局部导入：vault 只在函数里反查 users，模块级互相引会成环
from . import vault
```

**事实**：三条边都在函数体内，模块加载时不会执行；因此**运行时没有 import 死锁**，只算模块级 import 也没有 SCC。

**推断（置信度：高）**：

- 这是“用延迟导入掩盖的静态环”，不是“无环”。它仍然有维护成本：
  - 两个模块的测试必须同时准备对方的存储状态；
  - 任何一方把延迟导入提到模块级，就会立刻变成真正的 import 环；
  - `public_view()` 每次调用都做一次 `import`（Python 有缓存，开销可忽略，但语义上把依赖藏起来了）。
- 处理优先级：**低**。不要为了消环先动 `users`/`vault`；等 `identity/` 迁移时再抽共享纯函数（步骤 5）。

### 4.4 非 import 环但值得记录的耦合

这些不构成静态 import 环，但会让“看 import 图以为解耦”的判断失真：

| 耦合 | 证据 | 为什么不是 import 环 | 风险 |
|---|---|---|---|
| `vault` 表驱动动态导入适配器 | `vault.py:283` `from importlib import import_module`；`:289` `import_module(f".adapters.{svc}", package=__package__)` | 目标模块名是运行时字符串，AST 看不到 | 新增服务时静态图不会变；拼错服务名只在运行时暴露 |
| `sso.APPS` 的字符串函数引用 | `sso.py:214` `APPS`；`:316` `BY_KEY`；`resolve` 解析 `"calibre:authenticate"` | 引用是字符串，AST 不建边 | 表里写错函数名只在调用时暴露；`vault`/`handoff`/`main` 都依赖这张表 |
| `main.py` 函数内 import 适配器 | `main.py:696`、`:713`、`:722`、`:2206`、`:2213`、`:2231`、`:2381` | 都在函数体内，模块加载时不执行 | 入口层与适配器的依赖被隐藏；拆分路由时容易漏 |
| `tests/` 直接 import 内部 | `tests/conftest.py:5`、`tests/test_annotations.py:16` | 测试不是包内模块，未计入 61 节点图 | 迁移时改模块路径会破坏测试；必须保留 re-export |
| `main.py` 的 `_cal_sess_cache` 等闭包状态 | `main.py:2369` 的阅读会话缓存 | 是运行时 dict，不是 import | 路由迁出时要一并搬走，否则缓存失效/串号 |

### 4.5 静态分析的盲区

1. **函数内延迟导入**：本仓库的 `users ↔ vault` 正是这种；全量 AST 能看到，但“模块级无环”不代表“可以随便循环”。
2. **`importlib.import_module` / `__import__`**：`vault.py:289`；字符串拼出来的目标不在图里。
3. **字符串反射**：`sso.APPS` 的 `auth`/`check` 字段；测试里 `getattr`/`monkeypatch` 也可能绕过。
4. **FastAPI 依赖注入 / 装饰器注册**：路由表、中间件顺序不是 import 边。
5. **测试对内部函数的直接引用**：`tests/` 不在 61 节点图内，但它是迁移的真实兼容面。

> 结论：**“未发现模块级 import 环；全量静态图存在 `users ↔ vault` 一个函数级延迟导入环；运行时未观察到死锁”**。不声称“运行时绝对无环”。

---

## 5. 目标分层建议

> **本节全部是建议，不是本工作项要执行的改动。** 目标树里的目录当前都不存在；迁移步骤见第 6 节。

### 5.1 两个选项与取舍

| 选项 | 形态 | 优点 | 代价 | 适用 |
|---|---|---|---|---|
| **A（推荐，长期）** | `api/` + `domain/` + `identity/` + `adapters/` + `infra/`，保留 `models.py` 顶层 | 边界可执行；新人能按“新增一个接口/用例/服务/存储”找到位置；`main.py` 回归组装 | 61 个文件里约 30 个要移动；路由需分批迁；测试 import 要兼容 | 仍要继续加功能（当前明显如此） |
| **B（保守，短期）** | 不动物理文件；只新增 `services/` 放新用例，并在 `spec/` 写边界规则 | diff 最小；风险最低；先止血 | 旧文件仍在顶层；`services/` 会与顶层旧模块并存，需要纪律 | 只想先统一“新代码放哪”，暂不迁移 |

**建议**：先做 A 的**步骤 1**（文档 + 依赖测试），不立即移动文件；评审认可后再按步骤 2–5 推进。若评审只想要低风险，选 B，但必须同时写“新代码只进 `services/`”的规则，否则边界会继续烂。

### 5.2 目标树（选项 A）

```text
seven_deck/
├── main.py                 # 只做 create_app：挂路由、中间件、静态、lifespan
├── __main__.py             # 进程入口（保留）
├── cli.py                  # CLI 入口（保留）
├── mcp_server.py           # MCP stdio 入口（保留）
├── models.py               # 跨层数据契约（保留）
├── api/                    # 传输层
│   ├── auth.py             # 登录/登出/会话/绑定/管理
│   ├── bookmarks.py
│   ├── music.py
│   ├── player.py
│   ├── pages.py
│   ├── ask.py
│   ├── agents.py
│   ├── notifications.py
│   ├── static.py           # 静态文件出口（唯一读 web/ 的地方）
│   ├── mcp_http.py
│   ├── mcp_tools.py
│   └── proxy.py
├── domain/                 # 用例编排
│   ├── brief.py  snapshot.py  search.py  inprogress.py
│   ├── player.py  pages.py  writes.py  library.py
│   ├── ask.py  bookmarks.py  reminders.py  watcher.py  summaries.py
│   └── ...
├── identity/               # 身份与安全
│   ├── users.py  vault.py  sso.py  handoff.py
│   ├── publish_tokens.py  family.py  book_session.py  bindcheck.py
├── adapters/               # 外部服务 I/O（按服务/协议，保留）
│   ├── base.py  abs.py  calibre.py  emby.py  ...
│   ├── stacks.py           # 从顶层移入（Dockge 栈目录）
│   └── music_playlists.py  # 从顶层移入（本地歌单扫描）
└── infra/                  # 配置/审计/存储/探测/LLM
    ├── config.py  registry.py  audit.py  probe.py  llm.py
    └── store/
        ├── chatlog.py  favorites.py  plays.py  resumes.py  annotations.py
```

### 5.3 依赖方向规则（可写成测试）

1. `api → domain`、`api → identity`、`domain → identity`、`domain → adapters`、`identity → adapters`、`adapters → infra`。
2. **`adapters/` 不得 import** `main`、`ask`、`mcp_tools`、`api/`、`domain/`、`identity/` 中的任何模块；也不得 import `users`/`vault`/`audit.record`（B4）。
3. **`identity/` 不得 import** `api/`、`domain/`；不得反向依赖展示/静态。
4. **持久化只经** `infra/store/` 或 `audit.data_dir()`；`api/` 不得直接 `Path.write_text`/`read_text` 读写 `.data`。
5. **展示只经** `api/static.py`（或 `main.py` 的 `app.mount`）；`domain/` 返回数据，不返回 HTML。
6. **同层兄弟模块**之间不新增互相 import；需要共享时下沉到 `infra/` 或抽纯函数。
7. `models.py` 可被所有层 import；它不得 import 任何业务模块（保持叶子）。

### 5.4 旧 → 新映射（分组；逐文件见附录 A）

| 当前 | 目标（建议） | 动作 |
|---|---|---|
| `main.py` | `api/*` + 保留 `main.py` 组装 | **拆分**（路由按域迁出） |
| `adapters/*`（19） | `adapters/*` | **保留**（仅 `moviepilot_dl` 去身份依赖、`calibre`/`nba` 去 `registry` 依赖） |
| `users`/`vault`/`sso`/`handoff`/`publish_tokens`/`family`/`book_session`/`bindcheck`（8） | `identity/` | 移动（`family`/`book_session` 改用适配器） |
| `brief`/`snapshot`/`search`/`inprogress`/`player`/`pages`/`writes`/`library`/`ask`/`bookmarks`/`reminders`/`watcher`/`summaries`（13） | `domain/` | 移动（`inprogress`/`summaries` 去直连 HTTP） |
| `chatlog`/`favorites`/`plays`/`resumes`/`annotations`（5） | `infra/store/` | 移动（格式/路径不变） |
| `config`/`registry`/`audit`/`probe`/`llm`（5） | `infra/` | 移动 |
| `stacks`/`music_playlists`（2） | `adapters/` | 移动 |
| `models.py` | 保留顶层 | **保留** |
| `__init__.py`/`__main__.py`/`cli.py`/`mcp_server.py` | 保留 | **保留** |

**约束**：移动文件时**不得改变** `.data/` 下的文件名、路径、JSON 结构（`users.json`、`vault.json`、`session.key` 等）。`data_dir()` 的返回值必须保持一致，否则会丢账号/会话（见第 7 节 N6）。

### 5.5 与 `AGENTS.md` 硬规则 1–10 的兼容性检查

| 硬规则 | 目标分层是否冲突 | 说明 |
|---|---|---|
| 1 单进程前后端 | **不冲突** | 保留 `main.py` + `app.mount`，不引入 Node/独立前端服务 |
| 2 每服务一适配器、字段不外泄 | **更严格** | 适配器去掉 `users`/`vault`/`audit` 依赖；展示层不碰服务字段 |
| 3 一个服务挂不拖垮整页 | **不冲突** | 迁移每步保留旧入口与降级路径；不改变 `Adapter` 异常契约 |
| 4 简报快照 | **不冲突** | `snapshot.py`/`brief.py` 只移动，不改数据格式 |
| 5 没 LLM 也能跑 | **不冲突** | `llm.py` 只移动；`ask.py` 的规则路由不动 |
| 6 取数/输出地址分开 | **更严格** | 地址集中到 `config.py`，去掉 `nba` 的 `service_url` 兜底；`calibre` 输出链接显式用 public 字段 |
| 7 MCP 与首页同源 | **不冲突** | `mcp_tools`/`mcp_http` 保留，MCP 仍走同一份 `snapshot`/适配器 |
| 8 写操作预览/复查/留痕 | **需分步决策** | MCP/`writes.py` 已有预览、复查、留痕；HTTP 收藏路由是直接写 + 审计。先统一审计入口并保留两条对外契约；是否给 HTTP 加预览属于行为变更，需另开决策记录 |
| 9 页面提问要人点头 | **不冲突** | `ask.py` 的 `confirm` 语义不变 |
| 10 LLM 只是多一层 | **不冲突** | 规则层保留；只移动文件，不改兜底逻辑 |

**若某步要改测试方式（例如新增 `tests/test_architecture.py`）**：按 `AGENTS.md` 的决策记录规则，属于“测试方式”变更，执行时必须同时新增 `spec/decisions/NNNN`。**本工作项不新增决策记录，也不执行该测试**。

### 5.6 明确声明

> 以上目标树、依赖规则、映射都是**建议**，不是当前代码事实。本工作项**没有创建** `api/`、`domain/`、`identity/`、`infra/` 任何目录，也没有移动任何文件。评审可以先只接受第 6 节的步骤 1。

---

## 6. 迁移路径（5 步，每步可独立验证）

> **执行状态声明**：以下命令都是**未来执行时**的命令。本工作项只出报告，`uv` 不在 `PATH`，**没有运行**任何一条迁移/测试命令。不要把本节当作“已验证”。

### 步骤 1 · 分层文档 + 依赖方向检查（最低风险，先做）

| 项 | 内容 |
|---|---|
| 目标与范围 | 合并本报告；新增 `tests/test_architecture.py`（未来执行时），把 5.3 的规则 2/3/5/6 写成静态断言。**不动任何 `src/` 文件** |
| 前置条件 | 报告经评审；确认 5.1 选 A 还是 B |
| 风险 | 低 |
| 验证命令 | `uv run pytest -q tests/test_architecture.py`；再加一条 AST 断言“包内 SCC 只有已知的 `users↔vault`，或为空” |
| 回滚 | `git revert` 该测试提交；报告保留 |
| 退出条件 | 基线全量测试已有失败、无法区分“新增失败”时，停止，不进入步骤 2；先记录基线失败集合（见 `spec/recon/pytest-baseline-24.md` 的方法） |

**测试规则示例（未来写进测试，不是本工作项）**：

```python
# 伪代码：用 ast 读 src/seven_deck，断言
# 1) adapters/** 不得 import seven_deck.main / ask / mcp_tools / users / vault
# 2) 除 main.py、api/** 外，不得出现 @app.*
# 3) identity/** 不得 import api/**、domain/**
# 4) api/** 不得直接调用 Path.write_text 写 .data
```

> 注意：新增测试属于“测试方式”变更，执行时需同时新增 `spec/decisions/NNNN`（`AGENTS.md` 决策记录规则）。本工作项**不新增**。

### 步骤 2 · 收敛静态资源出口

| 项 | 内容 |
|---|---|
| 目标与范围 | 把 `main.py` 中直接读 `web/` 的 handler（`:893`、`:1078`、`:1538`、`:1547`、`:2577`）集中到 `api/static.py`（或等价小模块），`main.py` 只保留 `app.mount`（`:3127`）与 include；**URL 不变** |
| 前置条件 | 步骤 1 完成；路由表基线已保存 |
| 风险 | 低–中（响应头/缓存可能变） |
| 验证命令 | 迁移前后各导出一次完整路由表并 diff（见下） |
| 回滚 | 保留旧函数并让新模块委托；出问题 revert 该步提交 |
| 退出条件 | 路由表出现任何非预期差异，或 PWA/manifest 响应头测试（`tests/test_pwa.py`）失败，停止 |

**路由表快照（未来执行）**：

```bash
uv run python - <<'PY' > /tmp/routes.before
from seven_deck.main import create_app
app = create_app()
for r in app.routes:
    path = getattr(r, "path", "")
    methods = sorted(getattr(r, "methods", []) or [])
    print(path, methods)
PY

# 改完后
uv run python - <<'PY' > /tmp/routes.after
from seven_deck.main import create_app
app = create_app()
for r in app.routes:
    path = getattr(r, "path", "")
    methods = sorted(getattr(r, "methods", []) or [])
    print(path, methods)
PY

diff -u /tmp/routes.before /tmp/routes.after   # 期望无差异
uv run pytest -q tests/test_pwa.py tests/test_api.py
```

> 用完整 `app.routes` 而不是 `grep '@app'`，是因为 `proxy.py:160-172` 也注册路由（B6）。

### 步骤 3 · 按路由域分批迁出 `main.py`

| 项 | 内容 |
|---|---|
| 目标与范围 | 按域拆，不按行拆。建议批次：① 身份/SSO（登录、登出、会话、绑定、管理）→ ② 发布页/PWA → ③ 音乐/播放器 → ④ MCP/agents → ⑤ 其余（健康、版本、收藏、通知）。每批一个 PR；`main.py` 保留同名 re-export/委托，旧入口不删 |
| 前置条件 | 步骤 2 完成；`/tmp/routes.before` 已保存；`_cal_sess_cache` 等闭包状态已识别（`main.py:2369`） |
| 风险 | 中–高（111 条路由、闭包、依赖注入、cookie 中间件） |
| 验证命令 | 每批都用步骤 2 的路由表快照 diff（路径 + 方法集合），并跑定向测试；再跑全量 |
| 回滚 | 每批独立 revert；因保留 re-export，回滚不需要动调用方 |
| 退出条件 | 路由快照出现缺失/重复；任一测试从绿变红；或 `main.py` 的中间件顺序发生变化（`_NoCacheHtml`/`_SecurityHeaders`/`_MusicGate`，`:3046-3123`） |

**每批的定向测试建议**（文件名均存在）：

```bash
uv run pytest -q tests/test_api.py tests/test_sso.py tests/test_sso_apps.py   # 批次 1
uv run pytest -q tests/test_pages.py tests/test_pwa.py                      # 批次 2
uv run pytest -q tests/test_music_page.py tests/test_player.py              # 批次 3
uv run pytest -q tests/test_mcp.py tests/test_agents.py                     # 批次 4
uv run pytest -q tests/test_bookmarks.py tests/test_notify.py               # 批次 5
```

**验证“迁出 N 条 = 新增 N 条”**：不要 grep `@app`（迁移后是 `APIRouter`）；用路由表快照的条目数与路径集合对比。

### 步骤 4 · 外部 I/O 归位到适配器

| 项 | 内容 |
|---|---|
| 目标与范围 | 按服务归位：`moviepilot_dl` 去掉 `users`/`vault`/`audit`（改由调用方传 uid/token）；`book_session` 的 CW 登录并入 `adapters/calibre.py`；`family` 的 Emby/ABS/reader 建号改用适配器；`inprogress` 的 ABS/reader/Emby 取数改用适配器；`summaries` 抽出 fetch 适配器；`main.py` 的裸 `httpx` 收进适配器。**地址字面量**（B10）一并收进 `config.py` |
| 前置条件 | 步骤 1 的依赖测试可运行；各适配器有录制样本测试 |
| 风险 | 中（真实取数地址/超时/错误分类可能变） |
| 验证命令 | 静态断言“`adapters/` 不 import `users`/`vault`/`audit`”；`grep -rn 'import httpx' src/seven_deck --include='*.py'` 只应命中 `adapters/`、`infra/llm.py`、`api/proxy.py`（允许清单）；跑定向测试 |
| 回滚 | 保留 `service_url` 兼容 shim；一次只改一个服务；出问题 revert 该服务提交 |
| 退出条件 | 任一服务的取数地址与 `*_URL`/`*_PUBLIC_URL` 分流（硬规则 6）出现变化；或适配器测试从绿变红，停止 |

**验证命令（未来执行）**：

```bash
# 1) 适配器不得反向依赖身份/审计（期望无输出）
grep -rnE 'from \.\.( import )?(users|vault)|from \.\.audit' src/seven_deck/adapters || true

# 2) 允许的 httpx 位置（期望只剩适配器、infra/llm、api/proxy）
grep -rn 'import httpx' src/seven_deck --include='*.py'

# 3) 定向回归
uv run pytest -q tests/test_moviepilot_dl.py tests/test_bindings.py \
    tests/test_inprogress.py tests/test_sso.py tests/test_api.py
```

### 步骤 5 · 领域/持久化归位与打破 `users ↔ vault` 环（最后做，可选）

| 项 | 内容 |
|---|---|
| 目标与范围 | 把 13 个领域模块移入 `domain/`，5 个存储模块移入 `infra/store/`；抽共享纯函数，消掉 `users.py:239`、`vault.py:234`、`vault.py:285` 的延迟导入；统一 `_load/_save` 的原子写 |
| 前置条件 | 步骤 1–4 完成；身份/凭据测试基线稳定；确认 `.data/` 路径与格式不变 |
| 风险 | **高**（身份/凭据/会话路径，硬规则 8/9/10） |
| 验证命令 | `uv run pytest -q tests/test_users.py tests/test_bindings.py tests/test_reset.py tests/test_sso.py tests/test_tokens.py`；再跑附录 B 的 AST，确认 SCC>1 为空且无新环 |
| 回滚 | 保留旧模块 re-export；一次只动一条依赖边；`vault.json`/`users.json`/`session.key` 路径不变，出问题可回滚代码而不丢数据 |
| 退出条件 | 出现任何鉴权/会话行为变化；或 `data_dir()` 返回值变化；或 `tests/test_users.py`/`test_reset.py` 失败——立即停止，回到第 7 节评估 |

**AST 复检（未来执行）**：

```bash
uv run python - <<'PY'
# 附录 B 的脚本；期望输出
# nodes 61
# SCC>1: none
PY
```

> 步骤 5 是唯一直接碰 `users`/`vault` 的步骤，也是唯一可能影响登录的步骤。**如果评审只想做前 4 步，完全可以停在步骤 4**；`users ↔ vault` 的延迟导入目前没有运行时故障，不构成阻塞。

---

## 7. 不建议动的部分（≥3，实际 7 项）

| # | 不建议动 | 现状证据 | 依据 | 动了会破坏什么 / 替代做法 |
|---|---|---|---|---|
| N1 | `adapters/base.py` 的统一客户端与异常契约 | `:11` 起 `make_client`/`AuthError`/`WriteError`；入度 25 | `AGENTS.md:14-16`；`spec/decisions/0001`、`0053` | 15 个服务适配器共享的超时/TLS/异常分类会分叉；一个服务 401 可能被当成 502。替代：只允许“新增适配器”，不改契约；要改先写决策记录 |
| N2 | `sso.py:214` 的 `APPS` 单表 + 字符串 `auth`/`check` 引用 | `APPS` 一张表 14 条应用记录（`:214-315`）；`resolve` 在 `:336` | `AGENTS.md:14`；`spec/decisions/0017` | “加一个应用只写两处”的契约会破；表驱动退回 if/elif，且容易引入 import 环。替代：表只增不改结构；新增字段要兼容旧记录 |
| N3 | `main.py` 单进程同时供前端 + `app.mount` | `main.py:3127`；`web/` 6 个顶层文件（`index.html`/`music.html`/`admin.html`/`login.html`/`sw.js`/`manifest.webmanifest`） | `AGENTS.md:13`；`spec/decisions/0001`、`0025` | 拆独立前端服务会引入 Node 构建链、镜像层、nginx 配置与 CORS；部署模型改变。替代：只收敛静态出口（步骤 2），不拆进程 |
| N4 | `main.py` 的 `lifespan` 启动/降级顺序 | `main.py:177-202`：vault 播种 → watcher → MCP manager → ABS 池收摊 | `AGENTS.md:16-20`、`:32`；`spec/decisions/0001`、`0026`、`0006` | 播种失败不能挡整站、watcher 只影响铃铛、MCP/ABS 收摊顺序——这些边界拆开容易改变异常处理与启动时序，收益低、风险高。替代：只把函数体搬到 `infra/startup.py`，**顺序与 try/except 不变** |
| N5 | `models.py` 跨层数据契约 | `:8` 起 `ResumeItem`/`SearchHit`/`Signal`/`AdapterResult`/`ServiceCard`；入度 10 | `AGENTS.md:14-15`；`spec/decisions/0001` | 移动会改 10+ 模块 import，零行为收益；容易在迁移中把“服务原始字段”带出适配器。替代：保留顶层；只允许新增 dataclass，不改已有字段语义 |
| N6 | `.data/` 存储文件名/路径/格式 | `users.py:31`、`:32`、`vault.py:37`、`:38`、`:471` 等 | `AGENTS.md:26-28`；`spec/decisions/0011`、`0012`、`0032` | 改路径会丢账号/凭据/会话；改 JSON 结构会让旧数据读不出。替代：迁移模块时**只改 import，不改 `data_dir()` 返回的文件名**；要迁移数据先写一次性迁移脚本 + 决策记录 |
| N7 | `web/` 无构建链的原生前端 | 仓库根 `web/` 6 个顶层文件；`main.py:3127` 直接 `StaticFiles` | `AGENTS.md:13`；`spec/decisions/0025`、`0057`、`0058` | 引入打包器会让“改一行 HTML 就要 build”成为新常态，违背单进程 BFF 的初衷。替代：继续原生 JS；需要组件化时再单独立项 |

> 这 7 项的共同点：**它们不是“技术债”，是已验证的部署/安全决策**。报告的目标是让评审区分“该整理的目录”与“不能碰的契约”，不是为了整洁而重构。

---

## 8. 结论、开放问题

### 8.1 结论

**事实**

- 61 个文件 = 42 顶层 + 19 `adapters/`；`adapters/` 是唯一物理分层且边界基本成立。
- `main.py` 3140 行、111 条路由装饰器、1 个 `@app.middleware` + 4 个 `add_middleware`、33 条包内出边，是入口层兼领域/身份/展示的“上帝文件”。
- 全量 AST 有唯一 SCC `users ↔ vault`（3 条函数内延迟导入）；模块级无环。
- 有 11 处边界问题/候选，其中 B1/B2/B4/B5 证据最硬；有 6 处合理例外（E1–E6）。

**推断（置信度：中高）**

- 当前最大风险不是“目录平铺”，而是 **`main.py` 把身份、外部 I/O、展示、路由焊在一个文件里**，导致改一处要理解 3140 行；其次是 **`moviepilot_dl` 适配器反向依赖身份/审计**，它让“适配器可独立测试”的边界名存实亡。
- 如果只做“移动文件”而不先补依赖规则，迁移会把隐式耦合变成显式 import，风险更大。因此第一步必须是文档 + 测试，不是拆 `main.py`。

**建议**

- 先做步骤 1（报告 + 依赖测试），再按步骤 2→3→4→5 推进；步骤 5 可选。
- 命名/粒度选 A 还是 B，交给评审（第 8.2 节 Q2）。
- 不建议为了“整齐”动 N1–N7。

### 8.2 开放问题（需要人决策，不阻塞本报告）

1. **Q1 前提纠偏是否接受**：任务书说存在 `api/`、`web/` 子包与 54 个 `._*`，基线实测均不成立（P1–P3）。报告按真实代码写，是否认可？
2. **Q2 目标命名与粒度**：选 A（`api/domain/identity/adapters/infra`）还是 B（只加 `services/`）？A 的收益是边界可执行，代价是约 30 个文件移动；B 的收益是低风险，代价是旧顶层继续存在。
3. **Q3 迁移第一步的边界**：是否同意“先补分层文档 + 依赖方向检查，再动物理文件”，而不是本轮直接拆 `main.py`？
4. **Q4 `users ↔ vault` 环的处理优先级**：先记为“已知刻意延迟导入”（步骤 5 再消），还是提前单独处理？当前运行时无故障，建议前者（不提前）。
5. **Q5 新增架构测试的决策记录**：步骤 1 若要加 `tests/test_architecture.py`，按仓库规则需新增 `spec/decisions/NNNN`；由谁在哪个工作项里写？

---

## 附录 A · 61 个文件逐层映射（唯一路径数 = 61）

> 口径：每个文件恰好一行；`层` 用第 1.3 节代码；`判据` 给 `file:line` 或可复核特征；`目标` 是选项 A 的建议位置（相对 `src/seven_deck/`），**不是现状**；`动作` 是建议。
>
> 验收命令：`grep -o 'src/seven_deck/[A-Za-z0-9_/]*\.py' spec/recon/layering-audit.md | sort -u | wc -l` 期望 **61**。

| 文件 | 层 | 判据（file:line） | 目标（建议） | 动作 |
|---|---|---|---|---|
| `src/seven_deck/__init__.py` | X | 包版本唯一源（`:1`，decisions/0083） | `保留` | 保留 |
| `src/seven_deck/__main__.py` | T | 进程入口 `python -m seven_deck`（`:1`） | `保留` | 保留 |
| `src/seven_deck/cli.py` | T | CLI 入口 `argparse`（`:58`） | `保留` | 保留 |
| `src/seven_deck/main.py` | T | 应用工厂（`:163`）+ 111 条路由 + 中间件（`:276`/`:3068`/`:3096`）+ 静态挂载（`:3127`） | `api/ 路由模块 + 保留 main.py 组装` | 拆分 |
| `src/seven_deck/mcp_http.py` | T | MCP HTTP 中间件（`:12`），拦截 `/mcp` | `api/mcp_http.py` | 移动 |
| `src/seven_deck/mcp_server.py` | T | MCP stdio 入口（`:1`） | `保留` | 保留 |
| `src/seven_deck/mcp_tools.py` | T/D | MCP 工具注册（`:469`）+ 收藏写编排（`:367-440`） | `api/mcp_tools.py + domain/` | 拆分 |
| `src/seven_deck/proxy.py` | T/A | ABS 反向代理，注册 2 HTTP + 2 WS 路由（`:160-172`） | `api/proxy.py` | 移动 |
| `src/seven_deck/models.py` | C | 跨层数据契约（`:8` 起 5 个 dataclass） | `保留` | 保留 |
| `src/seven_deck/config.py` | C | `Settings` 环境变量唯一入口（`:33`） | `infra/config.py` | 移动 |
| `src/seven_deck/registry.py` | C | `services.yaml` → 卡片/地址（`:13`/`:35`） | `infra/registry.py` | 移动 |
| `src/seven_deck/audit.py` | C | `data_dir()` 持久化锚点（`:12`）+ `record()`（`:23`） | `infra/audit.py` | 移动 |
| `src/seven_deck/probe.py` | C | 健康探测（`:22`），只依赖 config/base | `infra/probe.py` | 移动 |
| `src/seven_deck/llm.py` | AI | 外部 LLM 客户端（`:1`），被 ask/summaries 调用 | `infra/llm.py` | 移动 |
| `src/seven_deck/brief.py` | D | 快照 → 简报渲染（`:24`） | `domain/brief.py` | 移动 |
| `src/seven_deck/snapshot.py` | D | 快照唯一读入口（`:95`），组合 5 个适配器 | `domain/snapshot.py` | 移动 |
| `src/seven_deck/search.py` | D | 跨库搜索编排（`:102`），调用 3 个适配器 | `domain/search.py` | 移动 |
| `src/seven_deck/inprogress.py` | D | 「正在进行的」五泳道聚合（`:262`），直连 httpx（`:81`/`:153`/`:195`） | `domain/inprogress.py` | 移动+改用适配器 |
| `src/seven_deck/player.py` | D | 播放器解析/流/续播编排（`:74`/`:93`），调用 ABS/Emby 适配器 | `domain/player.py` | 移动 |
| `src/seven_deck/pages.py` | D | 发布页存储与元数据（`:113`），写 `.data/pages` | `domain/pages.py` | 移动 |
| `src/seven_deck/writes.py` | D | 写工具编排：预览/执行/复查/留痕（`:54` 起） | `domain/writes.py` | 移动 |
| `src/seven_deck/library.py` | D | 三库 → WeKnora 索引编排（`:104`） | `domain/library.py` | 移动 |
| `src/seven_deck/ask.py` | D/AI | 意图解析（`:296`）+ 工具分发（`:1219`）+ LLM（`:1331`），1411 行 | `domain/ask.py` | 拆分 |
| `src/seven_deck/bookmarks.py` | D/P | 收藏校验/内置项/JSON 存储（`:25`/`:62`/`:106`） | `domain/bookmarks.py` | 移动 |
| `src/seven_deck/reminders.py` | D/P | 自然语言时间解析（`:64`）+ `.data/reminders.json`（`:30`） | `domain/reminders.py` | 移动 |
| `src/seven_deck/watcher.py` | D/P | 后台巡检循环（`:285`）+ 通知落盘（`:43`） | `domain/watcher.py` | 移动 |
| `src/seven_deck/summaries.py` | D/P | 外网收藏摘要（`:1`），直连 httpx（`:176`）；`summaries.json` 持久化（`:31`/`:34`/`:65-71`） | `domain/summaries.py` | 移动+抽适配器 |
| `src/seven_deck/family.py` | I/D | 一处建号（`:1`），直连 Emby/ABS/reader（`:75`/`:112`/`:133`） | `identity/family.py` | 移动+改用适配器 |
| `src/seven_deck/book_session.py` | I | 书库会话保证（`:1`），urllib 直连 CW（`:39`/`:91`） | `identity/book_session.py` | 移动+改用适配器 |
| `src/seven_deck/bindcheck.py` | I | 绑定有效性探测（`:69`），urllib 直连（`:21`/`:52`） | `identity/bindcheck.py` | 移动+改用适配器 |
| `src/seven_deck/handoff.py` | I | 一次性跳转票据（`:99`），依赖 sso 表 | `identity/handoff.py` | 移动 |
| `src/seven_deck/publish_tokens.py` | I | 发布令牌哈希/校验（`:57`/`:103`） | `identity/publish_tokens.py` | 移动 |
| `src/seven_deck/sso.py` | I/C | `APPS` 单表（`:214`）+ `resolve`（`:336`） | `identity/sso.py` | 移动 |
| `src/seven_deck/users.py` | I/P | 账号/会话（`:31`/`:357`），函数内引 vault（`:239`） | `identity/users.py` | 移动 |
| `src/seven_deck/vault.py` | I/P | 凭据加密存储（`:37`），函数内引 users（`:234`/`:285`） | `identity/vault.py` | 移动 |
| `src/seven_deck/chatlog.py` | P | 对话记忆 JSON（`:24`） | `infra/store/chatlog.py` | 移动 |
| `src/seven_deck/favorites.py` | P | 收藏 JSON（`:19`） | `infra/store/favorites.py` | 移动 |
| `src/seven_deck/plays.py` | P | 播放历史日志（`:24`） | `infra/store/plays.py` | 移动 |
| `src/seven_deck/resumes.py` | P | 续播账 JSON（`:24`） | `infra/store/resumes.py` | 移动 |
| `src/seven_deck/annotations.py` | P | 划线批注 JSON（`:25`） | `infra/store/annotations.py` | 移动 |
| `src/seven_deck/stacks.py` | A | Dockge 栈目录直读直写（`:29`/`:100`） | `adapters/stacks.py` | 移动 |
| `src/seven_deck/music_playlists.py` | A | 本地 `.m3u` 扫描（`:20`/`:38`） | `adapters/music_playlists.py` | 移动 |
| `src/seven_deck/adapters/__init__.py` | A | 空包标记（0 行） | `保留` | 保留 |
| `src/seven_deck/adapters/abs.py` | A | ABS 适配器（470 行，`Adapter` 子类） | `保留` | 保留 |
| `src/seven_deck/adapters/base.py` | A | 统一客户端/异常契约（`:11` 起，25 个模块引用） | `保留` | 不动 |
| `src/seven_deck/adapters/calibre.py` | A | Calibre 适配器；`service_url` 反向依赖（`:8`/`:266`） | `保留` | 保留+去注册表依赖 |
| `src/seven_deck/adapters/dockge.py` | A | Dockge 代登录（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/dsm.py` | A | DSM 代登录（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/emby.py` | A | Emby 适配器（1043 行） | `保留` | 保留 |
| `src/seven_deck/adapters/hermes.py` | A | Hermes 代登录（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/hermes_agents.py` | A | Hermes bot 对话（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/kavita.py` | A | Kavita 代登录（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/lucky.py` | A | Lucky 代登录（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/moviepilot.py` | A | MoviePilot 代登录（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/moviepilot_dl.py` | A | MP 搜片/下载（`:1`）；反向依赖 users/vault/audit（`:20-21`） | `保留` | 拆出身份依赖 |
| `src/seven_deck/adapters/nba.py` | A | NBA 赛程（`:1`）；`service_url` 兜底（`:21`/`:81`） | `保留` | 保留+显式地址 |
| `src/seven_deck/adapters/octop.py` | A | Octop 代登录（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/octop_chat.py` | A | Octop 专家对话（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/qbittorrent.py` | A | qBittorrent 适配器（300 行） | `保留` | 保留 |
| `src/seven_deck/adapters/stirling.py` | A | Stirling 代登录（`:1`） | `保留` | 保留 |
| `src/seven_deck/adapters/weknora.py` | A | WeKnora 代登录（`:1`） | `保留` | 保留 |

**核对**：上表 61 行，路径去重后 61 个，与 `find src/seven_deck -name '*.py' | wc -l` 一致；无遗漏、无重复、无虚构路径。

---

## 附录 B · 复现命令与真实输出

> 所有命令的工作目录都是仓库根 `seven-deck/`。输出可截断，截断处用 `…` 标明。凡是本环境未执行的命令，均明确标注“未执行”。

### B.1 基线、目录与体量

```bash
$ env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT \
      -u GIT_CONFIG_KEY_0 -u GIT_CONFIG_VALUE_0 git rev-parse HEAD
05349a20a4441f0630d2bac3e177b0299c1483d5

$ find src/seven_deck -name '*.py' | wc -l
61
$ find src/seven_deck -maxdepth 1 -name '*.py' | wc -l
42
$ find src/seven_deck/adapters -name '*.py' | wc -l
19
$ find src/seven_deck -name '._*' | wc -l
0
$ find src/seven_deck -type d
src/seven_deck
src/seven_deck/adapters
```

```bash
$ wc -l src/seven_deck/main.py src/seven_deck/ask.py
  3140 src/seven_deck/main.py
  1411 src/seven_deck/ask.py
  4551 total

$ grep -cE '^[[:space:]]*@app\.' src/seven_deck/main.py
112
$ grep -cE '^[[:space:]]*@app\.(get|post|put|delete|patch)\(' src/seven_deck/main.py
111
$ grep -cE '^[[:space:]]*(async )?def ' src/seven_deck/main.py
153
```

> `@app.*` 112 = 111 条 HTTP 路由 + 1 条 `@app.middleware("http")`（`main.py:276`）。路由中 108 个唯一 handler 函数，因 `published_page`/`music_page`/`api_publish_page` 各挂两条路径；`@app.*` 共装饰 109 个函数（108 个路由 handler + 1 个 middleware）。

### B.2 路由分布（main.py）

```bash
$ /app/python/bin/python3.12 /tmp/recon/stats.py
main route decorators: 111
  /api                     100
  /pub                     2
  /settings                1
  /admin                   1
  /login                   1
  /go                      1
  /manifest.webmanifest    1
  /sw.js                   1
  /deck-go                 1
  /music                   1
  /music.html              1
defs total: 153
route handlers: 108
@app-decorated functions: 109 (108 route handlers + 1 middleware)
```

> `/tmp/recon/stats.py` 是本次的只读统计脚本，未入库；口径是遍历 `main.py` 的 `FunctionDef`，统计 `@app.(get|post|put|patch|delete)` 装饰器 111 条、函数名去重 108 个、`@app.middleware` 1 个，以及全部 `def` 153 个。可用 B.4 的 AST 解析器按同一口径复算；B.1 的 `grep` 只能证明 111 条装饰器和 153 个 `def`，不能单独证明 108 个唯一 handler。

### B.3 包外路由（证明入口不止 main.py）

```bash
$ grep -rnE '^[[:space:]]*@app\.(get|post|put|delete|patch|api_route|websocket|middleware)' \
      src/seven_deck --include='*.py' | grep -v 'src/seven_deck/main.py'
src/seven_deck/proxy.py:160:    @app.api_route("/audiobookshelf/{rest:path}", methods=list(supported))
src/seven_deck/proxy.py:164:    @app.api_route("/audiobookshelf", methods=list(supported))
src/seven_deck/proxy.py:168:    @app.websocket("/audiobookshelf/socket.io/{rest:path}")
src/seven_deck/proxy.py:172:    @app.websocket("/socket.io/{rest:path}")
```

### B.4 AST 依赖图完整脚本

> 本环境用 `/app/python/bin/python3.12` 运行；项目标准等效命令是 `uv run python - <<'PY'`。脚本只读，不写仓库。

```python
import ast, os
from collections import defaultdict

ROOT = "src/seven_deck"
PKG = "seven_deck"

def modname(path):
    rel = os.path.relpath(path, "src").replace(os.sep, "/")[:-3]
    parts = rel.split("/")
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)

files = []
for dirpath, dirnames, filenames in os.walk(ROOT):
    dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
    for fn in sorted(filenames):
        if fn.endswith(".py") and not fn.startswith("._"):
            files.append(os.path.join(dirpath, fn))

mods = {modname(p): p for p in files}
pkgs = {modname(p) for p in files if os.path.basename(p) == "__init__.py"}
edges = defaultdict(set)
sites = defaultdict(list)
bindings = 0

def resolve(base, module, level, names):
    if level == 0:
        target = module
    else:
        parts = base.split(".")
        pkg = parts if base in pkgs else parts[:-1]
        if level > 1:
            pkg = pkg[: len(pkg) - (level - 1)]
        prefix = ".".join(pkg)
        target = prefix + ("." + module if module else "")
    out = []
    if target == PKG or target.startswith(PKG + "."):
        out.append(target)
    if module is None:
        for n in names:
            cand = target + "." + n
            if cand in mods or cand in pkgs:
                out.append(cand)
    return out

for m, p in sorted(mods.items()):
    tree = ast.parse(open(p, encoding="utf-8").read(), filename=p)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                bindings += 1
                if a.name == PKG or a.name.startswith(PKG + "."):
                    edges[m].add(a.name)
                    sites[(m, a.name)].append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            bindings += len(node.names)
            for t in resolve(m, node.module, node.level,
                             [a.name for a in node.names]):
                if t != m:
                    edges[m].add(t)
                    sites[(m, t)].append(node.lineno)

idx, low, stack, on, sccs, counter = {}, {}, [], set(), [], [0]

def strongconnect(v):
    idx[v] = low[v] = counter[0]
    counter[0] += 1
    stack.append(v)
    on.add(v)
    for w in sorted(edges.get(v, ())):
        if w not in idx:
            strongconnect(w)
            low[v] = min(low[v], low[w])
        elif w in on:
            low[v] = min(low[v], idx[w])
    if low[v] == idx[v]:
        comp = []
        while True:
            w = stack.pop()
            on.discard(w)
            comp.append(w)
            if w == v:
                break
        sccs.append(comp)

for v in sorted(mods):
    if v not in idx:
        strongconnect(v)

print("nodes", len(mods))
print("bindings", bindings)
print("unique_pairs", sum(len(v) for v in edges.values()))
print("SCC>1:")
for comp in sccs:
    if len(comp) > 1:
        print(" ", sorted(comp))
for comp in sccs:
    if len(comp) > 1:
        for a in sorted(comp):
            for b in sorted(edges.get(a, ())):
                if b in comp:
                    print(f"  {a} -> {b} @ {mods[a]} lines {sites[(a, b)]}")
```

**真实输出（本环境）**：

```text
nodes 61
bindings 647
unique_pairs 201
SCC>1:
  ['seven_deck.users', 'seven_deck.vault']
  seven_deck.users -> seven_deck.vault @ src/seven_deck/users.py lines [239]
  seven_deck.vault -> seven_deck.users @ src/seven_deck/vault.py lines [234, 285]
```

**包内绑定补充统计**（同一脚本的变体，只统计 `from .` / `from .x` 的 alias）：

```text
all aliases 647 intra aliases 311 intra statements 228
```

**仅模块级 import 的复跑**（把 `ast.walk(tree)` 换成 `tree.body` 中的 Import/ImportFrom）：

```text
[module] nodes=61 bindings=531 unique_edges=162
[module] SCC>1: none
```

### B.5 依赖入度/出度

```bash
$ /app/python/bin/python3.12 /tmp/recon/degree.py
top out-degree (imports):
  seven_deck.main                        33
  seven_deck.ask                         17
  seven_deck.mcp_tools                   16
  seven_deck.snapshot                    9
  seven_deck.library                     8
  seven_deck.search                      7
  seven_deck.vault                       7
  seven_deck.watcher                     7
  …
top in-degree (imported by):
  seven_deck.config                      26
  seven_deck.adapters.base               25
  seven_deck.audit                       20
  seven_deck                            16
  seven_deck.models                      10
  seven_deck.adapters                    9
  seven_deck.registry                    8
  seven_deck.users                       8
  seven_deck.vault                       7
  …
```

### B.6 文件行数（用于 2.5 表）

```bash
$ wc -l src/seven_deck/main.py src/seven_deck/ask.py \
      src/seven_deck/adapters/emby.py src/seven_deck/mcp_tools.py \
      src/seven_deck/users.py src/seven_deck/adapters/abs.py \
      src/seven_deck/inprogress.py src/seven_deck/vault.py \
      src/seven_deck/sso.py src/seven_deck/family.py
  3140 src/seven_deck/main.py
  1411 src/seven_deck/ask.py
  1043 src/seven_deck/adapters/emby.py
   823 src/seven_deck/mcp_tools.py
   576 src/seven_deck/users.py
   470 src/seven_deck/adapters/abs.py
   401 src/seven_deck/inprogress.py
   377 src/seven_deck/vault.py
   367 src/seven_deck/sso.py
   339 src/seven_deck/family.py
  8947 total
```

### B.7 环境与未执行项

```bash
$ command -v uv
# （无输出：uv 不在 PATH）

$ python3 --version
Python 3.11.2

$ test -x /app/python/bin/python3.12 && echo PY312_OK
PY312_OK
```

**未执行**（如实记录）：

- `uv sync`、`uv run pytest -q`、任何迁移步骤的验证命令。
- 任何外部服务探测、`.env` 读取、Emby/ABS/Calibre 连接。
- 浏览器/375px 版式验证（本任务不需要）。
- 迁移步骤 1–5 的任何代码移动。

### B.8 零改动校验

```bash
$ env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT \
      -u GIT_CONFIG_KEY_0 -u GIT_CONFIG_VALUE_0 git status --porcelain
 A spec/recon/layering-audit.md
```

```bash
$ env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT \
      -u GIT_CONFIG_KEY_0 -u GIT_CONFIG_VALUE_0 git diff --name-only
spec/recon/layering-audit.md

$ env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT \
      -u GIT_CONFIG_KEY_0 -u GIT_CONFIG_VALUE_0 git diff --cached --name-only
# （空：没有暂存内容）

$ env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT \
      -u GIT_CONFIG_KEY_0 -u GIT_CONFIG_VALUE_0 git diff --check
# （无输出，exit 0）
```

> 当前平台以 **intent-to-add** 形式交付该文件：`git status --porcelain` 显示工作树新增（` A`），所以 `git diff --name-only` 会列出报告本身，而 `git diff --cached` 为空。无论显示为 `??` 还是 ` A`，结论不变：工作树只有 `spec/recon/layering-audit.md` 一个新增文件；`src/`、`tests/`、`web/`、`spec/decisions/`、配置零改动。

---

## 附录 C · 与既有盘点的边界

- 本报告只回答“当前分层、越界、循环依赖、目标与迁移”，**不做死代码/重复代码清理**。重复代码的盘点见 `spec/recon/dead-code-duplication-audit.md`（本报告不重复其结论，也不修改其文件）。
- 本报告不新增 `spec/decisions/` 记录：它不改变行为、数据、跨文件结构、部署或测试方式。第 6 节的步骤 1/3 若未来执行，涉及测试方式/结构变更，执行者需按 `AGENTS.md` 另开决策记录。
- 本报告不评估 `web/` 的内部结构；只把“后端是否直接读 `web/` 文件”作为展示边界证据（B3）。

---

## 附录 D · 证据索引（快速复核）

| 结论 | 复核命令 |
|---|---|
| 61 = 42 + 19 | `find src/seven_deck -name '*.py' \| wc -l` 等三条 |
| 无 `api/`/`web/` 子包 | `find src/seven_deck -type d` |
| `._*` = 0 | `find src/seven_deck -name '._*' \| wc -l` |
| `main.py` 体量与路由 | `wc -l`、`grep -cE '^[[:space:]]*@app\.'` |
| 包外路由 | `grep -rnE '@app\.' src/seven_deck --include='*.py' \| grep -v main.py` |
| `users ↔ vault` 环 | `sed -n '239p' src/seven_deck/users.py`；`sed -n '234p;285p' src/seven_deck/vault.py` |
| 适配器反向依赖 | `sed -n '20,21p' src/seven_deck/adapters/moviepilot_dl.py` |
| `main.py` 裸 httpx | `grep -nE 'import httpx\|AsyncClient' src/seven_deck/main.py` |
| 静态文件响应 | `grep -nE 'FileResponse\|web/' src/seven_deck/main.py` |
| 命名假边界 | `sed -n '29p;233p' src/seven_deck/main.py` |
| 配置字面量 | `grep -nE 'http://' src/seven_deck/book_session.py src/seven_deck/bindcheck.py src/seven_deck/main.py` |
| 扁平化结论 | 附录 A + B.4 的 AST 输出 |
