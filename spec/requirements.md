# 当前需求 · Phase 2：只读 MCP 工具层

> 状态：**进行中**。本文件只描述「现在要做什么」，不放历史。
> Phase 1（每日简报 + 继续卡）已上线，公网可用：`https://deck.tinyseven.cc:7777/`。
> 简报与继续卡的口径分别归 `decisions/0002`、`decisions/0003`。

## 问题

Phase 1 的首页只服务人眼。agent（OpenCode / Claude 等）想知道「NAS 现在什么状态」「上次看到哪」，
只能抓 HTML 或自己重写四个适配器；前者随页面结构漂移，后者会把归一化规则实现第二遍。

首页已经掌握了这些事实，需要用一个稳定契约把它们交给 agent——但这一期**只允许读**。

## Phase 2 目标（第一刀）

1. 在同一进程内提供 MCP 服务，复用首页快照与缓存，不另建数据通道。
2. 提供 5 个只读工具：`get_brief`、`list_resume`、`list_services`、`check_health`、`get_deck`。
3. 两种入口：公网 Streamable HTTP `/mcp`（Bearer token），本机 stdio 子进程。
4. `MCP_TOKEN` 未配置时 `/mcp` 必须不存在（404），不允许匿名访问。

## 非目标（本期明确不做）

- 写工具：改播放进度、删种子、刷新元数据、触发扫描（需要确认/幂等/审计，另开记录）
- 意图条的自然语言执行、任务流（依赖写工具）
- 跨库语义检索、向量化（Phase 3，依赖 WeKnora）
- OAuth / 多用户授权（单用户场景，静态 token 足够）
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
| B1 | 未带 token 请求 `/mcp` 返回 401，带错误 token 也 401 | 鉴权 | `curl -si -X POST https://deck.tinyseven.cc:7777/mcp` |
| B2 | 带正确 token 能完成 MCP initialize，`tools/list` 返回 5 个工具，且全部 `readOnlyHint=true` | 协议 | MCP 客户端 `list_tools()` |
| B3 | `get_deck` 的 `brief` / `resume` / `services` 与 `/api/deck` 同源同口径，`meta.cached` 正确反映缓存 | 契约 | 同一时刻对比两个入口 |
| B4 | 故意把 ABS 的 key 改错，`get_deck` 仍返回 `ok=true`，ABS 出现在 `brief.degraded`，`meta.sources` 里 `ok=false` | 降级 | 改 `.env` 后重启再调用 |
| B5 | `MCP_TOKEN` 为空时 `/mcp` 返回 404（不落到静态目录的 405，也不匿名放行） | 安全 | 清空 env 后重启请求 |
| B6 | `uv run python -m seven_deck.mcp_server` 能被 stdio 客户端拉起并列出同样的 5 个工具 | 入口 | stdio 客户端 `list_tools()` |
| B7 | 工具清单里没有任何写操作；所有工具失败时返回 `{"ok": false, "error": ...}` 而不是断开连接 | 语义 | 读 `tools/list` + 注入故障 |

## 本期完成定义

B1–B7 全部有直接证据；`decisions/0006` 与实现一致；`uv run pytest -q` 全绿；公网 `/mcp` 在 NAS 上实测可用。
