# Hermes 网关（hermes-agent）

实测日期：2026-10-23。部署形态：`hermes-agent`（`gateway run`，:8642）+
`hermes-webui`（:6060）+ 飞书桥 `fn-bridge/fn-agent/fn-search`（:8081/8082/8090）。

## 多 profile

- profile 目录：`/opt/data/profiles/<name>/`（现有 `family`、`plato`）。
- 网关开了 `multiplex_profiles`，按 **URL 前缀**寻址：`/p/family/v1/...`、
  `/p/plato/v1/...`；根路径是启动 profile（默认）。
- **`X-Hermes-Profile` 头网关不认**——那是 webui 前端的约定。
  实测：带该头打根路径，回的是默认 profile 的模型（`hermes-agent`）。
- `/p/<name>/v1/models` 返回的 `id` 就是 profile 名。

## 鉴权

- `Authorization: Bearer <API_SERVER_KEY>`，键在各自 home 的 `.env`：
  根 `/opt/data/.env`、`/opt/data/profiles/<name>/.env`。
- **每个被 mux 的 profile 都要有自己的 `API_SERVER_KEY`**。plato 原先缺这一行，
  `/p/plato/v1/models` 一律回 401 `gateway_auth_failed`（哪怕钥匙与 root 相同也不行），
  补上同值后立即 200，**不需要重启网关**。
- `/health` 不要鉴权，回 `{"status":"ok","platform":"hermes-agent","version":"0.21.6"}`。

## 对话与流式

- `POST /v1/chat/completions`（OpenAI 兼容），`model` 填 profile 名。
- `stream:true` → 标准 SSE：`choices[0].delta.content` 是正文，
  `choices[0].delta.reasoning_content` 是思考流（可不上屏），结束帧 `data: [DONE]`。
- 会话隔离：请求头 `X-Hermes-Session-Key`。实测同一键：
  第一句「记住 417」→ 第二句「刚才的数字」答 `417`。
  不传则每次独立。
- 客户端可以带 `system` 消息（网关会算进上下文）：加一条「多数据项用表格」
  的偏好后，原本写散文的 family 在 8s 内回了 Markdown 表。

## 延迟（实测）

- 简单问答（不跑工具）：5–8s。
- 带账本工具查询：28s / 47s 不等；有一次超过 400s 没回（日志里是
  `sqlite3: command not found`、`execute_code` 被 api_server 平台策略拦掉，
  bot 在反复试错）。页面侧要按「几十秒正常」设计：SSE 心跳 + 思考计时。

## 其它

- `API_SERVER_KEY` 是全权钥匙：api_server 以宿主用户跑工具（网关日志自己会警告
  `terminal backend is 'local' (unsandboxed)`）。只放服务端，别进浏览器。
- 网关没有「列出 profile」的接口，清单只能来自目录/配置。
