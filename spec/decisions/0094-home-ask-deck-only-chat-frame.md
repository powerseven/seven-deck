# 0094 · 首页提问只由 Deck 回答，对话区改固定高度的两档滚动框

- 日期：2026-12-07
- 状态：已实施（本地提交，待主人验收）
- 交叉链接：[0009](0009-page-ask.md)（页面提问入口）、[0022](0022-chat-markdown-rendering.md)（回复 Markdown）、[0037](0037-ask-agent-routing.md)（开放问题路由）、[0045](0045-ai-first-home.md)（问答为核）、[0057](0057-magazine-frontend.md)（版式变量）、[0058](0058-mobile-layout.md)（窄屏）、[0086](0086-frontend-es-modules.md)（原生 ES modules）

## 背景

首页 `#mod-ask` 原来带一个 `#askTarget` 下拉：选了外部助手时，`web/js/ask.js`
的 `doAsk()` 直接走 `POST /api/agents/chat`，答案头部还会标出 `deck` / 助手名字。
这带来两个问题：

1. 同一个提问框有时由 Deck 回答、有时由 Hermes / Octop 回答，写操作预览、卡片、
   建议芯片的格式只在 Deck 这条链路上成立；用户也分不清刚才那句话是谁答的。
2. 对话区 `#chat` 没有高度约束，消息越多页面越长，把「正在进行的」和服务区一路往下顶。

## 决定

### 1. 首页提问固定走 Deck，不再选人、不再署名

- 删掉 `#askTarget` 及 `.target` 样式、`ask.js` 里的 `syncAgents()` / `askAgent()`
  和 `boot.js` 的初始化调用。首页不再渲染任何 agent 选择器。
- `doAsk()` 一律请求 `POST /api/ask`，请求体显式带 `engine: "deck"`。这样即使
  `.env` 配了 `ASK_AGENT`，首页问题也不会被路由给外部助手；链路固定为
  「规则 → Deck 自己的 LLM（带工具）→ 规则兜底」（[0037](0037-ask-agent-routing.md) 的
  agent 快路只对显式 `engine=auto/agent` 的其他调用方保留）。
- 去掉答案气泡上的 `deck` 署名（`.msg.bot::before`）和「正在问 X…」文案；
  `你问` / `没成` 这类说明不是 agent 署名，保留。错误、芯片、占位符里也不再出现
  Hermes / Octop / Deck 的名字。
- 后端 `/api/agents/chat`、`/api/ask` 的 `engine` 参数和 `ASK_AGENT` 能力都不删。
  本记录只约束首页入口，不动其他页面或客户端的路由语义。

**被否的方案**：保留下拉，只把默认值固定为 deck。用户仍能选外部助手，答案署名和
两条不同的渲染链路也还在，问题没有解决。

**被否的方案**：后端新增一个 `/api/home/ask` 专用端点。首页与 MCP / curl 客户端的
请求形状会分叉，契约、鉴权和 OpenAPI 都要多维护一套；前端显式传 `engine=deck`
已经能达到同样效果。

### 2. 对话区是固定高度、内部滚动的框，两档尺寸

- HTML 包成 `#chatdock > .chatpanel > (.chathead + #chat)`：
  - `.chatdock` 在文档流里固定占常规高度（`--chat-h: 224px`；≤680px 为 200px），
    保证对话区出现后页面布局稳定；
  - `.chatpanel` 绝对定位铺满它，内部 `flex` 纵向排列，标题行固定 30px，
    `#chat` `flex:1; min-height:0; overflow-y:auto`，消息只在框内滚；
  - 标题行左侧是「对话」，右侧是 `展开 / 收起` 按钮（`data-action="ask:toggle-size"`）。
- 展开时只把 `.chatpanel` 的高度改成 `calc(var(--chat-h) * 2)` 并覆盖到下方内容上，
  `.chatdock` 仍占常规高度，所以下方内容不会被顶走；收起后恢复。
- 滚动行为：
  - 追加消息 / 卡片 / 建议芯片 / 写操作确认前，先判断 `scrollHeight - scrollTop - clientHeight`
    是否在 48px 以内；在底部附近才跟随到新底部；
  - 用户往上翻历史时保持原位置，不抢滚动；
  - 点「展开 / 收起」强制滚到最新一条，尺寸切换后最新消息仍可见。
- 样式沿用现有版式变量和设计语言：1px 细线、`var(--panel)` / `var(--bg2)`、
  10px 圆角、等宽小字，不引入渐变、毛玻璃或新依赖。

**被否的方案**：只给 `#chat` 加 `max-height`。消息到顶后不再长高，但没有明确的
展开/收起入口，长回答只能在一个很矮的窗口里翻，且“当前是哪一档”不可见。

**被否的方案**：展开时让 `.chatdock` 也变高（普通流式布局）。实现更简单，但下方内容
会被顶走，与本次“框外布局不被挤动”的要求冲突。

**被否的方案**：把对话区做成独立弹窗 / 抽屉。超出本次范围，也会让“问完马上看答案”
多一步打开/关闭。

## 兼容性与影响

| 位置 | 变更 | 兼容性 |
|---|---|---|
| `web/index.html` `#mod-ask` | 删除 `#askTarget`；新增 `#chatdock` / `.chatpanel` / `#chatToggle` | 首页 DOM 结构变化，无外部契约 |
| `web/js/ask.js` | 删除 `syncAgents` / `askAgent`；`doAsk` 固定 `engine=deck`；新增滚动跟随与尺寸切换 | 首页内部模块接口变化；`boot.js` 同步去掉调用 |
| `web/js/boot.js` | 不再调用 `ask.syncAgents()` | `/api/deck` 仍返回 `agents`，本页不再消费 |
| `web/css/index.css` | 删除 `.target`；新增 `.chatdock` / `.chatpanel` / `.chathead` / `.chat-toggle`；去掉 `.msg.bot::before` | 只影响首页提问区 |
| `POST /api/ask` | 首页显式传 `engine=deck` | 接口本身不变；其他调用方不传仍为 `auto` |
| `POST /api/agents/chat` | 不变 | 其他页面/客户端仍可用 |

## 验证

- `uv run ruff check src tests`
- `uv run pytest -q`
- `tests/test_web_dom.py`：首页没有 `#askTarget` / `askTarget` / `/api/agents/chat`，
  `ask.js` 显式带 `engine: "deck"`，CSS 没有 `content:'deck'`；对话框有固定高度、
  `overflow-y:auto`、两倍展开档和绝对定位覆盖。
- `tests/test_frontend_interactions.py`：Node 行为桩验证「在底部才跟随、向上翻不抢滚动、
  展开/收起后最新消息在底部」，以及 `doAsk()` 只请求 `/api/ask` 且 `engine=deck`。
- `tests/test_a11y.py`：删掉一个 `<select>` 后静态控件从 15 降到 14，把
  `MIN_NAMED_CONTROLS` 从 18 调到 17（仍保留“控件数不能塌到 0”的护栏）。

## 已知限制

- 展开档覆盖在「正在进行的」上方，展开期间下方内容不可见（收起即恢复）；这是为了
  满足“框外布局不被顶走”的取舍。
- 对话没有独立的全屏历史页；刷新后对话仍清空，与本次改动前一致。
- 首页不再展示外部助手的流式回答；需要 Hermes / Octop 的调用方继续用
  `POST /api/agents/chat`。
