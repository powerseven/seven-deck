# 0085 · 健康检查分层：liveness / readiness / services

日期：2026-12-05 状态：已实施
前置：[0084](0084-request-id-and-json-logs.md)、[0026](0026-notifications.md)（巡检/铃铛）、
[0012](0012-sso-handoff.md)（vault）

## 背景

`/api/health` 既当存活探针又当版本说明，且没有任何依赖检查；`/api/health/services`
公开返回全部上游状态；没有 DB/vault/磁盘/备份的就绪视图。停掉 ABS 时无法从接口判断。

## 决定

1. **`GET /api/health` 只做 liveness**：HTTP 永远 200，body 仅 `{"ok":true}`，
   `Cache-Control: no-store`。删除 `version`/`mcp`（版本看 `/api/version`，MCP 看 `/mcp`）。
2. **`GET /api/health/ready`**：公开、**永远 HTTP 200**，用 body `status=ok|degraded`
   表达降级；`degraded` 是名称数组。检查项：`db`（JSON 状态存储写→fsync→读回→rename）、
   `data_dir`、`vault_key`（只读，不自动生成 key）、`disk`（剩余百分比）、
   `snapshot`（进程内最近成功快照）、`backup`（外部状态文件）、`upstreams`
   （默认只探 `abs`，2 秒、不重试、绕过 60 秒探测缓存）。单项异常只降级该项，整体仍 200。
   ready 整体结果默认缓存 3 秒（`READY_CACHE_SECONDS`，0 关闭）并做 single-flight；
   本机 fsync/vault/disk 检查放在线程池，**每项有 `READY_CHECK_TIMEOUT_SECONDS`
   （默认 2 秒）硬超时**，超时只记 `degraded/detail=timeout`，其余检查继续，
   避免挂载点卡死时 ready 与单飞锁一起无限等待。公开路由不接受 `refresh` 参数，
   缓存不会因此被绕过。
   上游 ready 探测只更新逐服务登记，**不写 `probe_health` 的 60 秒共享缓存**；
   否则 ready 每次只探 `abs` 会把缓存指纹改成子集，页面下一次全量探测必定冷启动，
   既放大上游请求又让 services 频繁超时。`cached_details()` 按服务读最新登记，
   并发下也不会被另一条探测路径覆盖成子集。
3. **`GET /api/health/services` 收紧为登录可读**：匿名 401；普通成员只见
   `id/name/ok/last_success_at/last_error_code/latency_ms`；管理员额外 `last_error`（脱敏，
   URL 替换为 `[url]`）与 `target`（去 query/fragment/userinfo）。保留 `up` 映射供首页
   健康点继续使用。`services.yaml` 缺失/损坏或 `health_targets()`/`load_services()`
   抛异常时返回 HTTP 200 `{"ok":false,"error":"registry_unavailable","up":{}}`，
   运维接口自身不得 500。
4. `probe_health(st, targets)` 旧签名/返回不变；新增 `probe_health_now` 旁路，
   登记 `last_success_at/last_error_code/last_error/latency_ms`（进程内，重启即空）。
5. 首页 `paintHealth()` 遇到 401 显示“登录后可见”，不重试、不弹错。

## 事实修正（不伪造）

- 仓库没有可写 SQL DB：`db` 检查的是 `DECK_DATA_DIR` 下 JSON 状态文件的原子写探针，
  响应标 `kind:"json_store"`，不碰 Calibre 只读 `app.db`。
- 快照是进程内 `_state`，没有落盘文件：`snapshot` 读最近成功时间，从未成功为 `unknown`。
- 仓库没有备份生产者：本轮只定义 `.data/backup_status.json` 读取契约；文件不存在为
  `unknown`，端到端“备份失败→铃铛”需运维接入。

## 备选与否决

- **ready 失败返回 503**：负载均衡会直接摘流，把单个上游抖动放大成整站不可用；改永远 200。
- **ready 探测全部 20+ 上游**：变慢且放大抖动；默认只探验收要求的 `abs`，可配。
- **services 保持匿名**：会公开内网地址与错误细节；收紧为登录，管理员再看诊断细节。
- **用 `/api/health` 同时做 readiness**：容器 healthcheck 会因上游抖动反复重启；分层。
- **ready 里调用 `vault._fernet()`**：它会自动生成 key，把“缺 key”掩盖成正常；改只读探针。

## 影响

`/api/health` 是有意收缩（仓库外监控若读 `version/mcp` 需改）；`/api/health/services`
是有意收紧。页面在未登录时健康点降级为“登录后可见”，不阻断页面。
