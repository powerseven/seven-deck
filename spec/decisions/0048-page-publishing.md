# 0048 · 发布页 /pub：外部 AI 把 HTML 传进来，deck 负责挂出去

日期：2026-10-25 状态：已实施
前置：[0015](0015-external-bookmarks.md)（外网收藏，同样是「别处产的东西挂到 deck 上」）、[0008](0008-write-tools.md)（写操作要先看得见再落盘）

## 背景

用户的实际用法：**在别的 AI 里生成 HTML，想让 deck 挂成子页面**展示/分享。
所以 deck 需要的不是一个「编辑器」，而是两件东西：

1. 一个**接收上传的接口**（别的 agent 能直接 POST 过来）；
2. 一个稳定的**访问地址**（`/pub/<slug>/`），以及首页上的入口。

## 决定

1. **存储是磁盘**：`.data/pages/<slug>/{index.html, meta.json}`。
   单文件 HTML（样式/脚本内联），单页上限 2MB；slug `[a-z0-9][a-z0-9-]{1,40}`。
2. **上传接口**（登录 cookie 或 `MCP_TOKEN` Bearer 均可）：

   ```
   POST https://deck.tinyseven.cc:7777/api/publish
   Authorization: Bearer <MCP_TOKEN>

   # A. 直接给 HTML
   {"title": "家庭周报", "slug": "weekly", "html": "<html>…</html>", "public": true}

   # B. 传文件（multipart，字段 file，也认 html 字段）
   curl -F "title=家庭周报" -F "slug=weekly" -F "public=true" -F "file=@report.html" \
        https://deck.tinyseven.cc:7777/api/publish
   ```

   返回 `{"ok":true,"slug":"weekly","url":"/pub/weekly/","abs_url":"https://…/pub/weekly/",…}`；
   slug 留空按标题自动取，取不出来用 `page-MMDD-HHMMSS`。
   内容类型不支持 → 415；校验不过（名字/空/不像 HTML/超限）→ 400 并给人话原因。
3. **同 slug 再发 = 覆盖（算编辑）**；**不做删除**（危险动作留给人，与 add_stack 同规矩）。
4. **访问规则**：默认要 deck 登录；`public=true` 时任何人凭地址可看（slug 就是分享链接）。
5. **隔离源**：响应带 `Content-Security-Policy: sandbox allow-scripts allow-forms
   allow-modals allow-popups allow-popups-to-escape-sandbox allow-downloads`
   （**没有 `allow-same-origin`**）。于是发布页是不透明源：读不到 deck 的 cookie、
   调不了 deck 的 API、进不了驾驶舱同源。代价：发布页不能用 deck 的同源相对路径资源，
   素材要外链或内联——对「单文件 HTML」这个前提是自然约束。
6. **首页入口**：左侧「我的页面」区列出已发布页（标题/公开与否/大小），
   `+ 发布页面` 弹层支持直接粘贴 HTML；MCP 侧有 `list_pages` / `publish_page`（预览→确认）。

## 被否方案

- **给每份 HTML 建一个容器/静态站**：发布一次要起一个 nginx、占一个端口、多一份栈；
  浏览一个报告不值得。磁盘 + 一条路由就够。
- **存进 Deckge 栈目录**：和 0046 的 add_stack 混在一起，Dockge 面板会出现一堆不是服务的「栈」。
- **允许同源渲染（不带 sandbox）**：发布内容来自「另一个 AI」，等于把它的脚本请进 deck 的源，
  能读会话、能替用户调 /api/ask；CSP sandbox 是这层能力的前提，不是可选项。
- **把页面塞进收藏（bookmarks）当 URL**：收藏存的是站外地址，没有「挂在 deck 子路径」
  这个语义，也拿不到上传/覆盖/公开开关。

## 后果

- 别的 agent 只需两个东西就能发布：接口地址 + `MCP_TOKEN`；
- 首页出现「我的页面」区，点击即看；公开页可以发给不会登录 deck 的人；
- 只有新建/覆盖：写错名字发了两份没法在接口里删，要清就 ssh 删目录（这是 v1 边界）；
- 测试基线 264（新增 8）。

## 后续（2026-10-26）

本条给 `/pub/{slug}` 定的 `Content-Security-Policy: sandbox …` 现在旁边多了一层
全站安全头中间件（[0055](0055-security-headers.md)）。中间件用
`MutableHeaders.setdefault` 而不是直接赋值，就是为了**不碰这一条**：
发布页的 `sandbox` 是隔离机制本身（没有 `allow-same-origin`，发布页跑在独立源里），
被换成全站 CSP 等于取消隔离。`tests/test_security_headers.py::test_pub_page_keeps_its_sandbox_csp`
守着这件事，中间件以后怎么改都红得出来。发布页的 CSP 内容一字未动。
