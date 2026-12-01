# 0049 · 发布专用令牌：给外部 AI 一把只能传页面的钥匙

日期：2026-10-25 状态：已实施
前置：[0048](0048-page-publishing.md)（发布页与 `/api/publish`）、[0030](0030-personal-tokens.md)（个人令牌）

## 背景

0048 的上传接口认 `MCP_TOKEN`。但那是 deck 的万能钥匙：同一串能读简报、调
`add_stack` 建栈、点歌、改播放进度。把全局钥匙交给外面一个「只负责生成 HTML」的
agent，权限面太大；而 0030 的个人令牌是给「页面上提问」用的，挂在用户身份上，
同样不是这个用途。

## 决定

1. **新增发布专用令牌**（`pub_` 前缀，20 字节随机）：
   - 页面「我的页面 → 令牌」里生成，可多枚、带备注；**明文只在生成响应里出现一次**，
     库里只存 SHA-256；
   - **只对 `POST /api/publish` 有效**（以及页面同源的发布请求）；其它接口——
     `/api/ask`、`/api/pages`、`/api/publish-tokens`，乃至 MCP 工具——一律不认；
   - 可单枚吊销，即刻失效；每次使用更新 `last_used`，页面显示「从未用过 / X 分钟前用过」。
2. **存储**：`.data/publish_tokens.json`，`{version, items: {id: {label, hash, created, last_used}}}`；
   坏文件当空库，不让整页挂。
3. **接口**（都要登录或 `MCP_TOKEN`）：
   - `GET /api/publish-tokens` 列表（永不含明文/哈希）；
   - `POST /api/publish-tokens {"label"}` 生成，响应含一次性的 `token`；
   - `DELETE /api/publish-tokens/{id}` 吊销。
4. **鉴权顺序**在 `/api/publish`：登录 cookie → `MCP_TOKEN` → 发布令牌；
   三者都不认才 401。发布令牌走到时，actor 记为 `publish-token`，写日志能分清来源。

## 被否方案

- **复用 0030 个人令牌**：那是「用户身份」，能进 `/api/ask`；发布 agent 不该有用户身份。
- **不做令牌，只发 MCP_TOKEN**：等于每接一个外部工具就把全屋钥匙复制一份，且轮换要全换。
- **把令牌放 query 参数**：会被反代和日志记下来；只认 `Authorization: Bearer`。

## 后果

- 外部 AI 的配置只需要「地址 + `pub_` 令牌」，泄露了一键吊销、不影响别处；
- 页面多了一个「令牌」弹层（生成/吊销/最近使用）；
- 测试基线 266（新增 2）。

## 后续（2026-10-25）

本条加的「发布令牌」弹层沿用了 0030 个人令牌弹层的 `tokList` / `tokLabel`
两个 id，而 `getElementById` 只拿文档里第一个——于是这一格从上线起就
**没工作过**：列表永远渲染到「我的账号」里那个看不见的 div，
`newTok()` 读备注时拿到的也是另一个面板的输入框，经页面生成的 `pub_` 令牌
备注送不上去。接口本身一直是好的。已在
[0054](0054-token-panel-id-collision.md) 改名收口，并给单文件前端补了
三条静态 DOM 不变量测试。
