# 0023 · 网页直接聊 Hermes 网关的 bot（先接 family）

日期：2026-10-23 状态：已实施
前置：[0019](0019-sso-dockge-lucky-fixes-octop-weknora-hermes.md)（Hermes 入 SSO 表）、
[0022](0022-chat-markdown-rendering.md)（回复富文本渲染）

## 背景

用户的现有链路是「飞书 App → fn-bridge → hermes-agent 网关」，问网页这边怎么接。
实测网关自己就在 `:8642` 上开了 OpenAI 兼容服务：

- `/v1/models`、`/v1/chat/completions`、`/v1/responses`、`/v1/capabilities`；
- 多 bot 走 **URL 前缀** `/p/<profile>/...`（`/opt/data/profiles/` 下的目录名），
  不是 webui 前端那个 `X-Hermes-Profile` 头——那个头网关不认；
- `X-Hermes-Session-Key` 分桶有效：同一键第一句「记住 417」、第二句答出 `417`；
- `stream: true` 回标准 SSE（`choices[0].delta.content`，另有 `reasoning_content`）。

也就是说 **deck 不需要新建飞书应用、也不需要改网关**，它只是网关的又一个客户端。

## 决定

1. **deck 服务端直连网关**：`HERMES_GATEWAY_URL=http://hermes-agent:8642`，
   `Authorization: Bearer HERMES_API_KEY`（即网关的 `API_SERVER_KEY`）。
   不经过 webui 登录态，也不复用用户的 Hermes 密码。
2. **bot 走 URL 前缀** `/p/<agent>/v1/chat/completions`；会话键
   `deck:<用户 id 或名>:<bot>`，和飞书那条链路的历史互不串台。
3. **本轮只接一个 bot**：`HERMES_AGENT=family`（`HERMES_AGENT_LABEL` 管显示名）。
   网关没有「列出 profile」的接口，清单只能来自配置——多 bot 另开记录。
4. **流式**：网关 SSE → `/api/agents/chat` 原样转 SSE（加 `X-Accel-Buffering: no`）
   → 浏览器按帧拼 Markdown（[0022](0022-chat-markdown-rendering.md)），
   `reasoning_content` 不上屏，只显示正文。
5. **网络**：`compose.yaml` 把 `seven-deck` 加进外部网络 `hermes_default`，
   网关不新增宿主端口（少一个对 LAN 暴露的全权口）。
6. **权限**：网关钥匙是全权（能调 bot 的全部工具），只留在服务端 `.env`、不下发浏览器；
   页面仍要 deck 登录（或 `MCP_TOKEN`）。选中某个 bot 等于把这一问交给它——
   bot 自己动服务的权限**不受** deck 写工具「先预览再点头」的约束（0008）。

## 被否方案

- **走 webui 的 `/api/hermes/v1/` + 用户令牌**：要先让每个用户绑一次 Hermes 账号，
  还要跟 webui 的会话/历史层多绕一跳；网关原生接口已经能覆盖，收益不抵多一层。
- **模拟飞书 webhook 打 `fn-bridge`**：要过飞书验签、回调是异步投递，时序不可控；
  deck 不是飞书，不该装成飞书。
- **顺手把 Octop 一起接**：它是 WebSocket 通道（`/api/agents/{id}/chat/ws`）还有自己的
  thread / hitl 语义，要加 WS 客户端；本轮只证明一条链路。
- **网关加宿主端口（如 8642:8642）**：能用，但等于把全权钥匙的口放到局域网；
  docker 网络直连就能做到，没必要。
- **把 `API_SERVER_KEY` 下发到前端、浏览器直连网关**：等于把网关全权交给任何拿到页面的人。

## 后果

- 问答框出现「问谁」下拉：`deck 自己` / `家庭理财`（配置了才有）。选 bot 时逐字流式输出，
  Markdown 表格与图片照常渲染；选 deck 自己时一切照旧。
- 会话连续性靠 session key 在网关侧维护；页面本身不存 agent 历史（刷新即新气泡，
  但 bot 那边仍接着同一会话）。
- 换 bot = 改 `.env`；加第二个 bot 需要把单值扩成列表并改下拉数据来源，另行记录。
- 飞书链路（fn-bridge → 网关）完全不动。

## 追加：让数据类回答出表格

上线后用户反馈「只是文字，没有表的？」。实测不是渲染问题（`mdToHtml` 的表格
已单独验过），而是 bot **默认习惯写散文**。给网关注入一条客户端 `system` 消息后
（网关会把它算进上下文，实测 8 秒回出表格）：

> 回答里有多个数据项（两个以上、可比）时，用 Markdown 表格呈现，表头写清单位；
> 单条结论直接说。不要为了凑格式编造数据。

这条偏好随每次请求走（`hermes_agents._STYLE_HINT`），不改 bot 自己的 SOUL，
也不影响飞书那条链路。deck 自己的 `LLM_SYSTEM` 加同义的一条，两条路一致。
规则层（状态/搜索）保持原文：搜索本来就有封面卡，状态是一句话能说清的事。
