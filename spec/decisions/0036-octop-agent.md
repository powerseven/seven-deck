# 0036 · 接入 Octop 专家：把「问谁」扩到第二个平台

日期：2026-10-24 状态：已实施
前置：[0023](0023-hermes-gateway-agent-chat.md)（Hermes 网关对话）、`recon/octop.md`

## 背景

NAS 上除了 Hermes，还跑着 Octop（腾讯云开源的 AI Agent 平台），它的「专家」
是独立配置的 agent（各自的提示词、模型、技能、知识库）。用户想试试把它接进来，
和 Hermes 的 bot 并列出现在「问谁」里。

## 决定

1. **专用账号，不用管理员**：在 Octop 建普通角色账号 `deck`，名下建一个
   「Deck 助手」专家；deck 只保存这个账号的凭据。它看不到也改不了别人的专家，
   更没有用户管理权限。
2. **新的 WebSocket 适配器** `adapters/octop_chat.py`：
   - `_login()` 缓存 JWT（按 `expires_in` 提前 60 秒续）；
   - `agents()` → `octop:<agent_id>` 前缀的选项，失败返回空表（不拖垮 Hermes 那几项）；
   - `chat_stream()` 连接 `/api/agents/{id}/chat/ws`，只取 `token` 帧的 `content`，
     `done` 时记住 `thread_id`；同一个人同一段对话带上 `thread_id` 续聊。
3. **路由按前缀分派**：`agent` 以 `octop:` 开头走 Octop，其余走 Hermes；
   两边各自做白名单（Hermes：配置列表；Octop：当前账号能看到的专家）。
   非法/越权一律 400，平台没配就 404——错误语义和 0023 保持一致。
4. **新增依赖 `websockets`**（纯 Python）：Octop 只有 WS 协议，`httpx` 不支持；
   自己手写 RFC 6455 握手/分帧要一百多行且容易在边缘情况出错，不值得。
   只在适配器里用，浏览器侧仍是 deck 自己转的 SSE。
5. **会话线程存进程内**：`session_key → thread_id` 的字典。重启 deck 会开新线程——
   第一版先把「能聊、不串台」做对，持久化等真有需要再说（写在这里，免得以后当成 bug）。

## 被否方案

- **用 admin 账号**：能改用户、能看全部专家，权限比需求大得多；专用账号足够。
- **把 Octop 的专家做成卡片深链、不接对话**：成本最低，但「问谁」里少一个平台，
  用户要的就是在 deck 里直接聊。
- **给 deck 起一个自己的 agent 运行时**：等于重写 Hermes/Octop 的沙箱与技能体系。
- **等 Octop 出 OpenAI 兼容端点**：现在没有，且不由我们控制。

## 后果

- 「问谁」下拉变成：`deck 自己` / `家庭理财` / `柏拉图` / `Octop · Deck 助手`
  （Octop 有几项取决于该账号名下/被共享的专家）。
- Octop 侧挂了：只少这几项、对话报一句人话，不影响 Hermes 与页面。
- 该专家没有 terminal 后端（只有 workspace），也不接飞书——权限面比 plato 小。
- 需要在 `.env` 配 `OCTOP_URL` / `OCTOP_USER` / `OCTOP_PASSWORD`。
