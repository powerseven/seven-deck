# Octop（腾讯云开源 AI Agent 平台）

实测日期：2026-10-24。部署：`octop` 容器（`ghcr.nju.edu.cn/tencentcloud/octop:latest`），
宿主 `8088`，数据卷 `/volume5/docker/dockge/stacks/octop/data → /data/.octop`。

## 形态

- 多「专家」（agents 表）：每个专家有自己的 system_prompt / 模型 / skills / 知识库 /
  MCP 服务器 / 工作目录；`kind` 可为 `expert` 或 `team`（团队会协作回答）。
- 另有插件、技能市场、定时任务、知识库、ACP、桥接（bridge）等模块。
- 前端是 SPA，后端 FastAPI + SQLite（`octop.db`，WAL）。

## 鉴权

- `POST /api/auth/login {username,password}` → `{access_token, expires_in}`（JWT）。
- 之后所有请求带 `Authorization: Bearer <token>`。
- 登录有失败锁定与可选验证码；`/openapi.json` 被 SPA 兜底，看不到 schema。
- 首次部署生成的 `credential.txt` 里的密码若已改过就失效（实测 401）。
- 普通用户只能看到「自己名下的 + 被共享的」专家（`GET /api/agents?scope=mine`）。

## 对话协议（WebSocket，不是 SSE）

`ws://<host>/api/agents/{agent_id}/chat/ws?token=<jwt>`

- 发：`{"type":"user_turn","text":"…"[,"thread_id":"thr_…"]}`
- 收（实测帧）：
  - `turn.started`（带 `thread_id`）
  - `state_snapshot` / `state_update`（内部状态，别拿来拼正文）
  - **`token`**：`{"type":"token","content":"…"}` —— 正文增量
  - `usage`、`done`（`done` 带回 `thread_id`）
- 续聊：下一次带同一个 `thread_id`；不带就是新线程。

## 与 Hermes 的差别（接 deck 时关心的）

| | Octop | Hermes |
|---|---|---|
| 对外接口 | 自有 WS 协议 + JWT | OpenAI 兼容 `/p/<profile>/v1/chat/completions` |
| 多身份 | 用户账号（角色 admin/user） | profile + 每 profile 一把 API key |
| 记忆 | SQLite + agents 目录 | `memories/USER.md`、`MEMORY.md` |
| 专家能力 | 每个专家独立配 skills/插件/知识库 | 按 profile 配 toolsets/terminal backend |

## deck 的接入方式（0036）

- 专用普通账号 `deck`（不是管理员），名下建了一个「Deck 助手」专家；
  deck 只拿这个账号的凭据，改不了别的用户/专家。
- 该专家没有配 terminal 后端（`config_json` 只有 workspace），也就没有 shell。
- 会话键 → thread_id 只在进程内缓存；deck 重启后会开新线程（记忆连续性让位给简单）。
