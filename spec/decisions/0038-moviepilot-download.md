# 0038 · 一句话找片：搜资源 + 加下载（预览确认）

日期：2026-10-24 状态：已实施
前置：[0008](0008-write-tools.md)（写操作规矩）、[0016](0016-moviepilot-sso.md)（MoviePilot 凭据）

## 背景

MoviePilot 一直只用作「卡片 + 免登录」。真正日常的动作是「找部片下下来」，
却要打开 MP 搜索、翻列表、点下载。这一步现在可以变成一句话。

## 决定

1. **两个工具**：
   - `search_downloads(query)`（只读）：`GET /api/v1/search/title`，候选归一化为
     `index / title / size_gb / seeders / site / resolution / free`；
   - `add_download(index)`（写）：`POST /api/v1/download/add`，
     **默认只预览**，`apply=true` 才真的加；加完记 `writes.log`。
2. **凭据复用成员绑定**：用 `vault` 里该成员的 MoviePilot 账号登录，
   不新增密码；成员没绑就退到「绑过 MP 的那个人」（通常管理员）。
   令牌按人缓存 30 分钟。
3. **候选缓存 10 分钟、按人分桶**：`add_download` 用序号指回完整种子信息
   （标题/体积/站点/加密下载地址），过期就要求重新搜。
4. **路由**：带「下载 / 片源 / 做种」的句子不再当库内搜索，也不交给没有
   MoviePilot 工具的 agent，直接走 deck 的 LLM 工具链（0037 的 `DATA_HINTS`）。
5. **模型提示**：先 `search_downloads` 列候选（带序号），用户挑完再
   `add_download`；加下载必须先给预览。
6. **不做删除**：只加不删；要删去 MoviePilot 里操作。

## 被否方案

- **直接调站点 API 抓种子**：站点鉴权/Cookie/代理都在 MoviePilot 里，
  绕过去等于重写它的索引器。
- **加下载也全自动**（搜到就下）：违反 0008，而且「下错版本」很常见。
- **把候选整段塞进对话**：107 条没法看；只回前 8 条带序号。
- **让 Octop 专家来调**：它没有 MoviePilot 工具，也没有绑定凭据（0037 已隔离）。

## 后果

- 「找一部 4K 的星际穿越」→ 列 8 个候选（体积/做种/站点/是否免费）→
  「第 3 个」→ 预览（标题/体积/站点）→ 页面点确认 → 进 MoviePilot 下载队列。
- 下载完成后仍由 MoviePilot/qBittorrent 自己的流程处理；deck 的铃铛会收到
  「种子下完」事件（0026）。
- 凭据没绑 / MP 挂了：只这一句失败，页面照常回答（`_failure` 统一处理）。
