# 0024 · Hermes 多 bot：family 与 plato

日期：2026-10-23 状态：已实施
前置：[0023](0023-hermes-gateway-agent-chat.md)（网页直连网关的 family bot）

## 背景

0023 只接了一个 bot（写死 `HERMES_AGENT=family`）。用户要再加网关里的
`plato`（页面名「柏拉图」）。网关的多 bot 本来就是 URL 前缀
`/p/<profile>/...`，所以限制只在 deck 这一侧：配置是单值、下拉只能放一个。

## 决定

1. **配置改成列表**：`HERMES_AGENTS=family=家庭理财,plato=柏拉图`（逗号分隔、
   `profile=显示名`，显示名缺省时等于 profile）。旧的 `HERMES_AGENT` /
   `HERMES_AGENT_LABEL` 仍兼容——列表为空时回退到单值，老 `.env` 不改也能跑。
2. **白名单**：`/api/agents/chat` 的 `agent` 只接受配置里列出的 profile，
   其他一律 400（`unknown_agent`）。不让页面拿任意字符串去拼 `/p/<x>/` 探网关。
3. **会话键带 bot**：`deck:<用户>:<agent>`——换 bot 就是另一段会话，两个 bot 的
   上下文不互相污染；与飞书链路照旧隔离。
4. **下拉数据源不变**：`/api/deck` 的 `agents` 从「一项」变成「配置里的全部」，
   前端 `syncAgents()` 本来就是按数组渲染，一行没改。
5. 展示偏好（0023 追加段的表格指令）对两个 bot 一视同仁。

## 被否方案

- **给每个 bot 配独立端口/独立环境变量**：两个 bot 只是同一个网关的不同 profile，
  拆成两套配置只会让「加第三个」变成改代码。
- **让页面直接填 profile 名（不做白名单）**：等于把网关的任意 profile 暴露给页面，
  而且拼错的 profile 会得到 404 才发现，错误发现得太晚。
- **接 webui 的 profiles 接口自动发现**：要用户先绑 Hermes 登录态，多一层凭据维护；
  网关没有列 profile 的公开接口，自动发现只能靠 webui 的私有 API——不值得。

## 后果

- 「问谁」下拉变成：`deck 自己` / `家庭理财` / `柏拉图`；选中即按对应 profile 流式对话。
- 加第三个 bot = `.env` 里加一段 `profile=显示名`，无需改代码。
- 页面、接口、渲染、会话隔离的其余行为与 0023 完全一致。

## 部署时发现：plato 缺自己的 API_SERVER_KEY

网关的多 profile 是**各自鉴权**的：根 `/opt/data/.env` 有钥匙不够，
`/opt/data/profiles/plato/.env` 里也必须有一行自己的 `API_SERVER_KEY`，
否则 `/p/plato/v1/...` 一律 401 `gateway_auth_failed`（即使值相同）。

处理：把与 root/family 相同的值补进 `profiles/plato/.env`（600、属主 hermes）。
补完立即 200，**没有重启网关**（不影响飞书链路）。这条属于 Hermes 侧配置，
不是 deck 代码；plato 的 SOUL/模型/工具一概没动。详见 `spec/recon/hermes.md`。
