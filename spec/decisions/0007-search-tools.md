# 0007 · 跨库搜索工具

- 状态：已采纳
- 日期：2026-10-20
- 分类：契约
- 交叉链接：`0006-mcp-readonly.md`（MCP 入口与鉴权）。本记录**只扩展工具集**，不改动 0006 的入口、鉴权与只读边界。

## 问题

`0006` 之后，agent 能读到首页快照：简报、继续卡、服务清单、在线状态。
但它答不了最自然的那类问题——「我有没有《XXX》这本书」「这片子我下过吗」。
让 agent 自己发 HTTP 请求意味着凭据外泄，而且绕开适配器隔离，字段名会重新泄漏。

## 决定

1. 新增第 6 个**只读**工具：`search_library(query, limit=10, source=None)`。
   `limit` 是**每个库**的上限；`source` 可选 `emby` / `abs` / `calibre`，不填则三库都搜。
2. 搜索能力下沉到**适配器**：基类加 `async def search(query, limit) -> list[SearchHit]`，
   三个库各自实现——Emby 用 `SearchTerm`，ABS 按库 `?q=`，Calibre 直接查 `metadata.db`。
   适配器之间互不知道对方存在。
3. 统一结果形状 `SearchHit`：`source` / `kind` / `title` / `subtitle` / `deep_link` / `year`。
   **与 `ResumeItem` 分开**：搜索结果没有进度语义，塞进 `ResumeItem` 会让前端画进度条。
4. 某个库失败只写进 `errors`，其余库照常返回（沿用「降级不阻塞」）。
   搜索失败**不吞异常**：适配器抛 `SearchError`，编排层按来源捕获后写进 `errors`。
   理由：「这个库里没有」和「这个库连不上」必须能区分——吞掉的话，
   agent 会把一次 401 讲成「你没这本书」。
5. 仍然只读：这一刀不新增任何写接口。

三个搜索端点的实测口径分别记在 `spec/recon/emby.md` §9、`spec/recon/audiobookshelf.md` §7、
`spec/recon/calibre.md` §6。

## 备选与落选原因

**用 Emby 当统一搜索入口，把 ABS/Calibre 的内容也灌进去**
落选：破坏「每个服务一个适配器」，还要造数据、副本与同步，是另一个量级的工程；
而且「三体」在 Emby 是 0 命中，代理也搜不出来。

**Calibre 走 OPDS 搜索（`/opds/search/{terms}`）**
落选：要 Basic 凭据（明文密码在文档里），还要解析 Atom XML。
`metadata.db` 已经只读挂载进容器，查 SQL 更短更准，也不碰凭据。

**MCP 工具直接替 agent 发任意 HTTP 请求给四个服务**
落选：凭据与响应字段名直接泄漏给模型，适配器隔离（`AGENTS.md` 不变量 2）当场失效；
而且每个服务都要重新处理鉴权与错误归一化。

**只搜 Emby**
落选：藏书主要在 Audiobookshelf 与 Calibre。实测「三体」只有 Calibre 有，
「存在」只有 ABS 与 Calibre 有。少了两个库，这个工具一半的问题答不了。

**把搜索结果做成 `ResumeItem`**
落选：`ResumeItem` 的语义是「上次停在哪」，带 `progress` / `position_sec`。
搜索结果没有进度，混用会让前端把 `None` 当 0 画进度条——正是 `0003` 明令禁止的。

**上向量 / 语义检索**
落选：那是 Phase 3（依赖 WeKnora）。这一刀只做关键词包含匹配，能答「有没有」，
答不了「有没有类似的」。

## 后果

- 换来：agent 能回答「我有没有 X」，且答案里的深链直接落到条目本身。
- 让渡：关键词包含匹配，不是语义检索；库里没有的东西搜不出来（不查外部资源）。
- 已知限制：Emby 侧 `TotalRecordCount` 在类型过滤后恒为 0，只能数 `Items`；
  ABS 播客命中给的是节目名而非单集名；Calibre 搜索结果不返回格式，只能给 `/book/{id}`，
  而该链接需要 Calibre-Web 的登录会话（未登录 302 到 `/login`，见 `recon/calibre.md` §6）。
- 契约差异：`run()` 失败返回 `AdapterResult(ok=False)`，`search()` 失败抛 `SearchError`。
  两者都是「不拖垮整体」，但搜索必须让调用方看见失败。
- 依赖：搜索走的是各自库的**在线**接口，不进首页快照缓存——所以搜索永远是最新的，
  代价是每次调用都要打一次外部请求。
