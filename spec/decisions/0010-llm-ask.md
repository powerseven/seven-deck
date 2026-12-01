# 0010 · 页面的提问接上 LLM

- 状态：已采纳
- 日期：2026-10-22
- 分类：行为 / 依赖
- 交叉链接：`0009-page-ask.md`（页面提问入口与规则路由）、`0006`/`0007`/`0008`（工具与写操作的两步）。
  本记录只讲**谁来理解这句话**，工具与写操作的规矩一个字没改。

## 问题

`0009` 的规则路由能认十来个说法（「状态怎么样」「搜一下 三体」……），但换个说法就认不出。
人跟自己的 NAS 说话不会照着模板来。想要真正的自由问答，还得让模型自己决定调哪些工具。

## 决定

### 一、接 OpenAI 兼容接口

`.env` 里三个键就能开：

```
LLM_BASE_URL=https://api.commandcode.ai/provider/v1
LLM_API_KEY=<key>
LLM_MODEL=deepseek/deepseek-v4.1-flash
```

自己用 `httpx` 直接打，不引新依赖——OpenAI 兼容接口就是 JSON POST，没多少东西要包。

### 二、工具定义只有一份

MCP 的工具列表（`mcp_tools.build_mcp_server()`）转成 OpenAI 的 function 格式给模型，
模型点某个工具时**仍然调同一个 MCP server**。
所以模型能用的工具 = MCP 客户端能用的工具 = 写操作的两步规矩，一条都不差。

### 三、写操作仍然要人点头

模型调用写工具时，**只会拿到预览**：工具被强制成 `apply=false`，
页面弹出「确认执行 / 算了」，用户点了才写。
模型自己不能确认，也不能绕过。

### 四、LLM 挂了就退回规则路由

`0009` 的规则路由**保留当兜底**：LLM 没配、401、超时、报错——任何一种情况，
页面都会自动退回规则版，并说明「AI 暂时用不了：…」。
页面永远不会因为一个外部服务挂掉而变成一块砖。

### 五、凭证过期：能刷新就刷新，不能就明说

401 时如果配了 `LLM_REFRESH_TOKEN` 与 `LLM_TOKEN_URL`，先试一次刷新，
成功就把新 key 写回 `.env`；换不到就退回规则路由，并提示去换一枚新 key。

### 六、推理模型要留够 `max_tokens`

`deepseek-v4.1-flash` 这类模型会把 token 花在 reasoning 上，
`max_tokens` 给 20 的话正文是**空的**（实测）。默认给 800。

## 备选方案与为什么没选它

**用 OpenCode Go 网关（`https://opencode.ai/inference/go/openai/v1`）**
当时是能用的（实测 200，模型回了话），但没选它作长期方案：
那枚 key 是 opencode 客户端的**登录会话**（`st_...`），2026-11-10 就过期；
而本机存的 refresh token 已经失效（`invalid_grant`），没法自动续。
用户后来给了自己 provider 的 key，换成那枚。

**让模型直接调服务自己的 API**
落选：凭据要下发、字段名会泄漏，适配器隔离当场失效。

**不留规则层，LLM 挂了就直接报错**
落选：页面会变成砖。而规则层已经写好了，留着当兜底几乎不要钱。

**给模型写工具的直接执行权**
落选：`0008`/`0009` 都定了「人要点头」。模型可能误解意图，
「把这部删了」和「把这部停一下」在它眼里可能一个意思。

**自己写 LLM 客户端 / 引 openai 官方 SDK**
落选：OpenAI 兼容接口就是普通 JSON POST，`httpx` 几行就够，引 SDK 反而多一层依赖。

**把历史对话存服务端**
落选：一个人用，浏览器里存着就够了（`0009` 已经这么定了）。

## 附：OpenCode Go 网关的三个坑（万一哪天换回去）

1. **必须带 `x-opencode-session`**，少了直接 400 `MissingSessionID`。
2. **要带自己的 User-Agent**（官方要求自报家门，别用通用库名）。
3. OAuth 刷新端点是 `https://opencode.ai/console/auth/oauth/token`
   （从 `https://opencode.ai/console/.well-known/oauth-authorization-server` 能查到），
   客户端 id 是 `https://opencode.ai/oauth/opencode/client.json`（public client，无 secret）。

## 后果

- 换来：页面上能自由问，模型自己挑工具，答案带链接。
- 让渡：多一次外部调用（实测 6–8 秒）；模型可能多转几轮。
- 风险：模型可能误解意图——所以写操作一律只是预览，动手的永远是用户。
- 成本：走用户自己的 provider key，按量计费。
- 依赖：`.env` 里的 `LLM_*`；没配就是今天的规则版，行为不变。
