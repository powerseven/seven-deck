# 0037 · 开放问题交给 agent：可开关的对比实验

日期：2026-10-24 状态：已实施（默认关，用 `ASK_AGENT` 打开）
前置：[0010](0010-llm-layer.md)（deck 自己的 LLM 路）、[0036](0036-octop-agent.md)（Octop 专家）

## 背景

页面上的开放问题现在由 deck 自己的 LLM 回答（带 deck 的 MCP 工具）。
NAS 上已经有更强的 agent（Octop 专家 / Hermes bot），有技能、知识库、长期记忆。
要不要让它们接管整页的问答？结论是**不接管页面，只接管「规则认不出的那句话」**。

## 决定

1. **路由顺序不变**：规则层（0.7 秒、确定性、写操作预览）永远第一。
   只有 `parse_intent` 认不出的问题才考虑 agent。
2. **新增 `ASK_AGENT`**：`octop:<agent_id>` 或 Hermes profile 名；不配 = 保持原样
   （deck 自己的 LLM）。
3. **三级回退**：agent → deck 的 LLM（带工具）→ 规则层。agent 报错、空回复、
   超时都只让这一句降级，页面永远有答案（0010 的底线不变）。
4. **会话键稳定**：`deck:<成员>:<agent>`，让 agent 自己的 thread/session 接住上下文；
   deck 不重复拼历史（0033 的记忆只在 deck LLM 那条路用）。
5. **`engine` 参数**：`/api/ask` 接受 `engine=auto|deck|agent`，仅用于对比与排障；
   非法值按 `auto`。默认 `auto`——页面不用改。
6. **写操作永远留在 deck**：agent 不接 deck 的 MCP（这一版），所以它拿不到
   `apply=true`；要写东西还是走「预览 → 页面确认」。

## 被否方案

- **整页交给 Octop 调度**：会丢掉 0.7 秒的规则层、写确认、卡片/深链和容错
  （Octop 挂了整页问答就哑）；详见对话里的对比表。
- **把 deck 的 MCP 直接挂给 agent（含写工具）**：等于把「人点头」这道门拆了；
  将来要挂也只能挂只读范围（另一条决策）。
- **让 agent 先答、规则兜底**：简单问题会从 0.7 秒变成 4~15 秒，体验倒退。

## 后果

- `ASK_AGENT=octop:BBFZTK` 时：开放问题走 Octop，规则/搜索/提醒/写操作不变。
- 想看同一条问题的两条路：`POST /api/ask {"text": "...", "engine": "deck"}`。
- 关掉：删掉 `ASK_AGENT` 重启即可，行为回到 0010。
- Octop 的模型、技能、知识库改了，deck 这边不用动。
