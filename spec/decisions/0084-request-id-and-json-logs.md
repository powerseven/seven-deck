# 0084 · request_id 与 JSON 结构化日志（含脱敏）

日期：2026-12-05 状态：已实施
前置：[0055](0055-security-headers.md)（安全头与中间件顺序）、[0083](0083-normalization-cleanup.md)（测试基线）

## 背景

线上只有零散文本日志，同一请求的多条记录无法关联；`/api/health` 只返回固定 JSON，
排障时既不知道这次请求是谁、也不知道耗时和状态。凭据还有被异常消息意外带出的风险。

## 决定

1. **纯 ASGI 中间件** `RequestIdMiddleware`：读取/校验 `X-Request-Id`
   （`^[A-Za-z0-9._-]{1,64}$`，多值头视为非法），合法原样复用，否则 `uuid4().hex`；
   `contextvars.ContextVar` 保存当前 ID，响应头强制回写。
2. **访问日志**每请求一行 JSON：`ts/level/event/logger/request_id/method/path/status/
   duration_ms/user_id`（可选 `error`）。`path` 只取 `scope["path"]`，不含 query。
3. **应用日志**统一 JSON formatter；`exception` 先 `formatException()` 再脱敏，作为 JSON
   字符串转义。后台任务 `request_id=null`。
4. **脱敏器**按顺序做：已知密钥精确替换（启动时登记 settings 敏感字段，vault 取用时旁路
   登记）、头/`Bearer|Basic`、键值、URL query、URL userinfo；formatter 失败时输出
   `log_redaction_failed`，**绝不回退原文**。键值同时覆盖裸值、单/双引号、JSON 转义
   （`{\"token\": \"…\"}`）与带空格分隔符；键名覆盖 `accessToken`、`csrf_token`、
   `secret_key`、`deck_session`、复数 `tokens/api_keys/passwords` 等变体，避免逐个枚举漏项。
   敏感键的值是对象/数组时，先按键头定位、再按 `{}`/`[]` 配对（识别单双引号与转义），
   整个结构化值替换为 `***`；不能再用 `[^\s&,;)}]+` 这种单 token 近似，否则
   `{"token": {"access_token": "…"}}` 会把内层凭据留在日志里（本轮返工修复的 P1）。
   裸值的逗号/分号视为值的一部分；含空格的裸值继续吃到下一个 `key=` / `key:` 或
   结构闭合符为止，避免 `password=abc def` 只脱敏前半段；`password=abc status=200`
   仍保留 `status=200`。
5. **服务端代码不使用 `print()`**（`cli.py` 除外）：`main.py` 的 SSO/whoami 分支全部走
   logger，异常分支带 `exc_info=True`，由同一个 formatter 统一脱敏。
6. `DECK_LOG_FORMAT=text` 保留为紧急回退，但仍走同一个脱敏器；访问日志的
   `event/method/path/status/duration_ms/user_id/request_id_rejected/error` 会以
   `key=value` 形式带出，回退模式也能按 request_id 串请求。
7. `uvicorn.run(log_config=None, access_log=False)`，避免 uvicorn 重装明文 formatter。
8. 经 `adapters.base.make_client()` 的出站请求带同一个 `X-Request-Id`；不带 deck 的
   cookie/Authorization。
9. 非法入站 `X-Request-Id` 重新生成 UUID，访问日志只记 `request_id_rejected=true`，
   **不记录原值**。

## 备选与否决

- **`BaseHTTPMiddleware`**：会缓冲流式响应，异常路径也容易丢响应头；改纯 ASGI。
- **每个路由手工加**：必然漏掉 404/静态/`/mcp`，且异常 500 无法统一。
- **引入 `structlog`**：多一个依赖，收益只是格式糖；stdlib formatter 足够。
- **只脱敏 message、不脱敏 exception**：异常消息/堆栈正是最容易带出 URL 与 token 的地方，
  明确否决。
- **`X-Request-Id` 放在 `_SecurityHeaders` 外层**：合成 500 会绕过安全头。实现为紧贴
  `_SecurityHeaders` 内层，仍然包装所有 HTTP 响应的 `send`，覆盖范围不变。

## 影响

所有 HTTP 响应多一个 `X-Request-Id`；排查方式从 grep 文本改为按 JSON 行/ID 过滤。
不新增日志文件、不新增依赖、不记录 IP/请求体/响应体。
