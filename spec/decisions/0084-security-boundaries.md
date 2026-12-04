# 0084 · P0 安全边界整改：Cookie 拆分、代理鉴权、登录限流、TLS 默认与公开面收敛

日期：2026-12-04 状态：已实施（待测试环境与人工验收）
前置：[0011](0011-multi-user.md)（多账号与会话）、[0012](0012-sso-handoff.md)（ABS 同域代理与 `/deck-go`）、
[0048](0048-page-publishing.md)（发布页/sandbox）、[0055](0055-security-headers.md)（安全头与 cookie `Secure`）、
[0056](0056-https-detection.md)（怎么判断走了 TLS）

## 背景

2026-12-03 架构审查（`main@05349a2`）与 2026-12-04 线上实测确认：功能安全做得细，但**凭据边界与公开面偏松**。

- 登录把 30 天 `deck_session` 下发到父域 `tinyseven.cc`，任何子域都能收到；HttpOnly 只防 JS。
- `/audiobookshelf/*` 是公开哑管道：HTTP/WS 都不验 deck 登录，整串 Cookie（含 `deck_session`）转给上游。
- `/api/login` 无限流；密码下限散在 4/6/8 三处。
- `DECK_INSECURE` 默认 True，`.env.example` 写死 1；`hermes_agents.py` 硬编码 `verify=False`。
- `/dl/` 无鉴权且 `autoindex on`；任何成员都能把发布页设为 `public=true`；发布页无 `noindex`。
- 全仓无 Origin / Sec-Fetch-Site 校验，只靠 SameSite=Lax。
- `/openapi.json` 未登录 200（97 条 path），`/api/health/services` 未登录 200（29 个上游名）。

这是 Phase 0「安全止血」，优先于功能开发；不改 UI、不动数据层、不重构路由。

## 决定

### 1. 会话 Cookie 拆两枚（可回滚）

会话值升级为 v2：`uid.exp.epoch.aud.sig`，签名串为
`deck-session-v2|aud|uid|exp|epoch`，`aud` 只允许 `session` / `sso`。
`aud` 参与签名，所以 `deck_sso` 的值塞进 `deck_session` 也过不了写接口。

| Cookie | Domain | TTL | 可写 | 用途 |
|---|---|---|---|---|
| `deck_session` | **无（host-only）** | 30 天 | 是 | 唯一可写凭据，`aud=session` |
| `deck_sso` | `tinyseven.cc` | 900 秒（300–900） | 否 | 只给 `/api/whoami`、`/api/dl-auth`，`aud=sso` |
| `deck_saved` | 无 | 30 天 | 换人名单 | 只存 v2 `aud=session` |

- `from_request()` 只接受 v2 `aud=session`；`whoami_from_request()` 额外接受 v2 `aud=sso`
  与 v1（3/4 段，只读过渡）；`dl_auth_from_request()` 接受 v2 session/sso，不接受 v1。
- 登录/切人/Calibre 自动登录统一走 `_issue_session_cookies()`：先清历史父域
  `deck_session`，再按 host 下发。非 deck 公网 host 的 `/api/login` 直接 403 `wrong_host`。
- `/api/whoami` 仍永远 200 + 空 `X-User`（nginx 契约），但只对**有效 host-only 会话**
  滑动刷新 `deck_sso`；只带 sso 不续期。
- 回滚：`DECK_COOKIE_SPLIT=0` 恢复父域 `deck_session` 且不发 `deck_sso`；token 仍是 v2。

**评审 C-1/H-1（2026-12-04）追加**：`session_uid()` 不再只取第一段，只接受
v2 `aud=session` 且签名、过期、代数、用户存在性全部对得上的值；任何授权路径
（含 `_sso_from_calibre` 的 CW 代登、whoami 的 CW 会话修复）都改用
`from_request()` 验签后的身份。只读 `deck_sso` / v1 只展示身份，**不触发**任何
CW 登录或 `session` 下发。

**评审 H-2（2026-12-04）追加**：`_is_deck_host()` 先把配置里的其他应用公网 host
（emby/abs/calibre/mp）排除，未知公网 host 也不再兜底；只有 deck 自己的 host、
LAN/IP/localhost/单标签主机名算 deck 入口。非 deck 公网 host 调 `/api/login` 仍 403。

**评审 H-3（2026-12-04）追加**：向 reader / Calibre-Web / inprogress 转发前统一
用 `netutil.strip_deck_cookies()` 剥离 `deck_session` / `deck_sso` / `deck_saved` /
`deck_logged_out`；兄弟应用只看到它们自己的会话 Cookie。

**被否的方案**：只把 `deck_session` 改 host-only、不引入 sso。会让 book/ting/pod 的
`auth_request` 立刻全部显示未登录（它们只能看到 `.tinyseven.cc` 父域 cookie）。

**被否的方案**：继续用 30 天父域 `deck_session`，靠 nginx 只读限制。任何同父域子域
被攻破都能拿到全权凭据，且 nginx 无法区分「只读请求」；短命 + 受众隔离是浏览器层能兑现的边界。

### 2. ABS 代理先鉴权、剥凭据

- `/audiobookshelf/*` 与 `/socket.io/*` 在触达上游前用 `users.from_request()` 验
  host-only v2 `deck_session`；失败 HTTP 401，WS 先 `accept()` 再 `close(1008)`。
- 请求方向从 `Cookie` 删 `deck_session` / `deck_sso` / `deck_saved` / `deck_logged_out`，
  其余 Cookie 原样；响应方向同样清掉上游 `Set-Cookie` 里的 deck 名字。
- `Authorization` 原样透传；代理**不认** Bearer（避免与 ABS 自己的 Bearer 冲突）。
- 上游仍返回 502 文本，不 500；日志只记方法/路径/错误类型，不记 Cookie/Bearer。

**被否的方案**：只加 HTTP 401、不改 WebSocket。socket.io 是实时进度主通道，留着等于后门。

**被否的方案**：把 `Authorization` 改成 deck 令牌再转发。会覆盖 ABS 自己的 Bearer，
且把 deck 凭据送进第三方服务。

### 3. 登录限流与密码下限

- 新模块 `login_limit.py`：双窗口令牌桶（5/分钟、15/小时），键为
  `casefold(strip(username)) + 客户端 IP`；每次**失败** consume，成功 reset；
  先 check 再验密码，限流时不跑 PBKDF2。
- 客户端 IP 默认取 TCP 对端；仅当对端是 loopback/私网代理时才信任 `X-Real-IP`
  或 `X-Forwarded-For` 第一跳。公网客户端自带的转发头不采信。
- 超限 429 + `Retry-After`，并写 `audit.record("auth.login.blocked", ...)`；审计不含密码。
- **口径（评审 M-2 已确认）**：按 5 次/分钟执行，前 5 次 401、**第 6 次 429**；
  `requirements.md` 的数字口径与测试 `test_login_api_sixth_attempt_is_429_and_audited`
  一致，不再保留“第 7 次”的歧义。
- 密码策略集中在 `users.validate_new_password()`：成员 8 位、管理员 10 位，按**目标角色**。
  `add_user` / `update_user` / `reset_password` / `change_password` /
  `/api/admin/users/{uid}/password` 全部走同一函数；旧账号不强制改密。

**被否的方案**：账号锁定。攻击者可以拿任意用户名把家人锁在门外，是 DoS 放大器；
本期按 IP+用户名限流，不返回用户是否存在。

**被否的方案**：为了旧测试保留 4 位下限。测试夹具改为 10 位管理员密码即可，
不拿产品规则迁就测试。

### 4. TLS 默认校验

- `DECK_INSECURE` 默认 `False`；`.env.example` 写 `0`。显式 `1` 时启动打一次 WARNING
  （含“证书校验已关闭”“仅限自签”，不含密钥/地址）。
- 内部 `*_URL` 客户端统一 `adapters.base.make_client()` / `settings.verify_tls`；
  删除硬编码 `verify=False`（hermes_agents 等）。`book_session._cw_login()` 的同步
  CW 登录也改为 httpx + `settings.verify_tls`（评审 M-1），不再有 `CERT_NONE` /
  `check_hostname=False`；静态测试同时扫描这三类写法。
- 公网第三方（LLM、网页摘要）保持 httpx 默认 `verify=True`，不受 `DECK_INSECURE` 影响。

**被否的方案**：保留默认 `True` 只改 `.env.example`。新部署仍会静默关校验，
默认值才是真正的安全边界。

**被否的方案**：把公网抓取也接 `verify_tls`。那会让“自签内网”开关顺带关掉公网 TLS，
扩大而不是缩小风险。

### 5. 下载、发布与请求体

- `/dl/`：nginx `autoindex off` + `auth_request /_dl_auth` → deck `GET /api/dl-auth`
  （204/401，接受 v2 session/sso）；响应 `no-store` / `nosniff` / `noindex`；
  `client_max_body_size 1m`。应用启动与每日清理 `DECK_DL_TTL_DAYS`（默认 7）前的
  顶层普通文件，不递归、不跟符号链接、目录不存在跳过；`<=0` 停用。
- `public=true` 仅 `role == "admin"`（`MCP_TOKEN` 视为管理员级）；成员、`publish-token`、
  普通个人令牌在写盘前 403。私有页成员照旧可发。
- `/pub/{slug}` 增加 `X-Robots-Tag: noindex, nofollow`，sandbox CSP 不变。
- FastAPI `BodyLimitMiddleware`：`/api/*` 默认 1 MiB，`/api/publish`、`/api/pages` 3 MiB；
  `/audiobookshelf` 与媒体前缀不设 deck 层上限。先看 `Content-Length`，再按流累计。

**被否的方案**：把 `/dl/` 鉴权接到 `/api/whoami`。它永远 200，nginx 无法用状态码拒绝；
`/api/me` 只认 host-only，在应用域会误伤已登录用户。

**被否的方案**：本期直接收窄 Emby 全部 `client_max_body_size 0`。没有完成媒体前缀盘点，
误伤上传/播放的代价大于收益；应用层已覆盖 deck 自身接口，交付说明如实标注未覆盖项。

### 6. CSRF：Cookie + 非安全方法

新增 `websec.CsrfMiddleware`：只对 `POST/PUT/PATCH/DELETE`、且带**有效可写 Cookie**
（v2 `aud=session`，或 `/api/switch` 的 `deck_saved`）的请求生效。
- `Origin` 存在：必须与「真实 scheme + Host（含端口）」完全一致；
- `Origin` 缺失：`Sec-Fetch-Site: same-origin` 放行，其余或都缺失 → 403；
- Bearer、`/api/login`、无 Cookie 凭据、`GET/HEAD/OPTIONS` 跳过。
- 评审 B-2 追加：Calibre-Web 的 `session` 也是 Cookie 凭据。中间件只看 `deck_*`，
  因此 `PUT /api/annotations/{book_id}` 在 CW 会话校验通过后**再**校一次
  Origin / Sec-Fetch-Site；跨源 403 且不落盘，无 CW 会话仍是原路由 401。

**被否的方案**：只在缺头时放行（兼容旧脚本）。那等于把 fail-closed 改成 fail-open，
跨源脚本反而更容易；测试/CLI 显式带同源 Origin 或改用 Bearer 即可。

**被否的方案**：引入 CSRF token / double-submit cookie。需要改所有页面与外部脚本，
超出本期最小整改；Origin/Sec-Fetch-Site 已覆盖现代浏览器的主要 CSRF 面。

### 7. 公开面

- `FastAPI(openapi_url=None)`：`/openapi.json` 404，`/docs`、`/redoc` 保持 404。
- `/api/health/services` 需登录（成员可见，保住首页健康点），响应体仍 `{ok, up}` + `no-store`。
- `/api/health` 保持公开最小 liveness（`ok/version/mcp`），不含上游清单/地址/凭据。

**被否的方案**：把 `/api/health/services` 改成 admin-only。成员首页健康点会显示“未探测”，
属于 UI 回归；按“登录成员可见”落地。

## 影响与运维

- `book.` / `ting.` / `pod.` 免登录依赖父域 `deck_sso`；15 分钟后回 deck 刷新。
- 新登录后浏览器只拿 host-only `deck_session`；旧父域同名 Cookie 由登录响应与
  book/ting/pod 页面响应删除，30 天内自然淘汰。
- ABS Bearer-only 脚本会 401：需先登录 deck 拿 Cookie，或直连 ABS 自己的域名。
- `/dl/` 旧外部分享链接会 401；仓库内无引用，外链需运维盘点。回滚 nginx `/dl/` 段即可。
- CLI/脚本的 Cookie + POST 需带同源 `Origin`，或改用 Bearer。
- 自签部署升级后需显式 `DECK_INSECURE=1`，并接受启动 WARNING。
- 限流是进程内单例，重启清零；多 worker 需外部存储，本期不做。

## 验证

- 新增 `tests/test_security_cookies.py`、`test_login_limiter.py`、`test_passwords.py`、
  `test_tls_verify.py`、`test_abs_proxy_auth.py`、`test_csrf.py`、`test_public_surface.py`；
  评审整改新增 `test_auth_boundaries.py`（C-1/H-1/H-2/H-3 负向矩阵）与
  `test_tls_verify.py::test_cw_login_uses_verify_tls`（M-1）。
- 全量：`uv run pytest -q`（本开发沙箱无 `uv`，用 `./.venv/bin/pytest -q`）→
  `417 passed`（基线 359，无新增失败）；`test_auth_boundaries.py` 与
  `test_tls_verify.py` 定向 `16 passed`。
- 真实 nginx / book/ting/pod 门户 / `/dl/` 外链 / 375px 未在本节点验证，留给测试与人工验收。
