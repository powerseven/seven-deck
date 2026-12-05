# 0001 · 单进程 BFF + 适配器 + 原生前端

- 状态：已采纳
- 日期：2026-10-20
- 分类：架构

## 问题

首页需要同时做到三件互相拉扯的事：读 4 个异构服务的私有 API、把一个页面画出来、在任一服务挂掉时仍然能看。
浏览器直连做不到第一件（跨域 + 自签证书 + 凭据不能进前端），纯静态做不到第二件。

## 决定

一个 Python 进程，`FastAPI` 同时提供 `/api/*` 与静态前端。前端是原生 HTML/CSS/JS，无构建步骤。

分层：

```
web/                    ← 静态文件，只认 /api/deck 这一个数据来源
src/seven_deck/
  main.py               ← HTTP 入口、静态挂载
  registry.py           ← services.yaml → 服务卡片
  brief.py              ← 快照 → 简报
  probe.py              ← 健康探测
  adapters/<svc>.py     ← 每个服务一个，只做「拉数据 + 统一格式」
  models.py             ← ResumeItem / BriefItem / ServiceCard
```

硬规则（已写入 `AGENTS.md`）：服务响应字段名不得泄漏出 `adapters/`。

## 备选方案与为什么没选它

**Glance（YAML 单二进制，35k star）**
没选它，因为：它的信息单元是「widget」，做「继续观看并跳到 00:12:40」需要自定义 HTML 模板 + 一个中间 API，等于自己写 BFF 再加一层 YAML。而且四个服务里有两个的自签证书与私有身份校验，Glance 的 `custom-api` 不支持自定义 CA 与 cookie 登录流程。省下的只有静态托管，不省核心工作。

**Next.js 前端 + 独立 BFF**
没选它，因为：引入 Node 构建链、依赖树、镜像层，换来的只是组件化。本期页面只有 5 个区块、无路由、无 SSR 需求。原生 JS 的维护成本在这里更低，且与 `vistopia-provider`（纯 Node 无框架）的既有风格一致。

**改造现有 OneNav 模板**
没选它，因为：OneNav 是 PHP + SQLite 的书签系统，模板层只有 `index/分类/链接` 三个概念，没有「条目状态」的位置。要在里面塞继续卡，等于在模板里写 PHP 调四个 API，且 OneNav 升级会覆盖。风险高于重写。

**前端直连各服务**
没选它，因为：凭据必须下发到浏览器；自签证书在 `fetch` 下不可绕（`no-cors` 读不到响应体）。不可行。

## 后果

- 换来：一个容器、一条 `uv sync`、无构建产物；降级逻辑集中在一处。
- 让渡：没有组件化与类型共享，页面复杂到多路由时需要重估。
- 风险：同步阻塞的外部调用必须全部 async，否则一个慢服务拖垮整页。适配器接口统一为 `async def fetch() -> list|None`，超时 8s，异常内部吞掉。

## 后续（不改本记录的决定，只标出处）

- Phase 2 在这个分层上加了 `snapshot.py`（快照唯一入口）、`mcp_tools.py` / `mcp_http.py`（MCP 工具与入口），见 `0006-mcp-readonly.md`。
- 搜索能力下沉到各适配器的 `search()`，见 `0007-search-tools.md`。

---

[架构索引](../architecture.md)
