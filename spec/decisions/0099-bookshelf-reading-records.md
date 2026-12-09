# 0099 · 看书模块：免登录诊断 + 个人书架 / 阅读记录

- 状态：**已实现（返工修复完成，待复审 / 测试门 / 主人人工验收；生产未实测）**
- 日期：2026-12-09
- 分类：数据格式 / 接口 / 安全 / 前端
- 交叉链接：[0014](0014-calibre-sso.md)（Calibre 免登录）、[0017](0017-one-stop-login.md)（一站式登录）、[0084](0084-sqlite-state.md)（SQLite 迁移）、[0085](0085-security-boundaries.md)（安全边界）、[0087](0087-api-layering.md)（API 分层）、[0092](0092-reader-krea-alias.md)（Krea = reader）、[0093](0093-service-endpoint-config.md)（服务地址配置）、[0098](0098-family-wiki.md)（Catalog 与个人层）。

## 1. 背景与结论

主人反馈看书（Krea）显示「免登录未配置」「最近验证未验证」，进 Reader 后又登录不进去。
按已确认的三条约束实现：

1. 免登录沿用 Calibre 的 `tinyseven` 凭据，不新建 reader 账号体系；
2. 个人书架、阅读记录、备注只存七小站 SQLite，**禁止写回 Calibre**；
3. 个人书架是首页独立模块，点书经 handoff 跳 `/reader/`，不在 deck 里重造阅读器。

本记录不把「代码补诊断」当成「生产已修好」。生产 `.env`、真实 `tinyseven` 登录态与
reader 容器会话链仍需按 [runbook](../runbooks/bookshelf.md) 人工取证。

## 2. 决策

1. **reader 仍是 `calibre` 的展示别名**：账号中心 key=`reader`、底层绑定=`calibre`、
   默认落点 `/reader/`；`POST /api/handoff/reader|krea` 复用现有票据，不放宽
   `handoff.check_then`、TTL、域名绑定或幂等窗口。
2. **不放宽 `configured()`**：`READER_URL`（或 `KREA_URL`）与
   `CALIBRE_URL`（或 `CW_URL`）任一为空仍判未配置；新增 `missing_config`
   只返回稳定键名（`reader_url` / `calibre_url` / `public_url`），不返回地址、密码或 token。
3. **「未验证」文案改为「从未验证」**：`last_verified_at` 为空只表示从未通过真实校验，
   不等于密码错误；错误密码仍返回 401 `auth_failed` 且不覆盖旧凭据。
4. **`/api/health/sso` 精确 hint**：缺 Calibre 地址时停在「服务端登 Calibre-Web」，
   缺 reader 地址时停在「reader 可达」，四步形状与响应模型不变。
5. **扩展现有 `catalog_user_shelf`，不新建第二套书架表**：迁移 `0004` 只加
   `progress_percent`、`progress_text`、`added_at`、`last_read_at` 与一个按最近阅读
   排序的索引；旧行按 `updated_at` 回填，旧 MCP 备注只在 shelf.note 为空时合并。
   `status='none'` 的旧行不对外（详情/列表都按「不在书架」处理）；重新加入时若本次
   未提供 `note`，优先保留该 none 行自己的非空 `shelf.note`；只有 `shelf.note` 为空
   时才合并 legacy `catalog_user_notes` 的非空备注，显式请求的 `note` 优先。这样较旧
   的 MCP 备注不会覆盖用户后来在书架里写的新备注。
6. **个人数据只在 SQLite**：新书架只保存 `catalog_id` + 个人字段；书籍标题/作者/封面/
   年份从 `catalog_items` / `catalog_contributors` 投影；bookshelf 服务不 import
   Calibre/ABS 适配器，不调用上游写接口。
7. **按人隔离**：6 个 `/api/bookshelf*` 路由全部从 deck 会话取 `user_id`，忽略客户端
   `user_id`；GET/PATCH 跨用户 404，DELETE 在「本人无行但他人有行」时 403，
   双方都无行时 200 `removed=false`。管理员也只能看/改自己的书架。
8. **`catalog_user_notes` 降级为 0098 MCP 兼容表**：已上架 Calibre 书的备注收敛到
   `catalog_user_shelf.note`；HTTP 书架只读写 shelf.note；删书架行时同事务删本人该书的
   legacy note。
9. **深链默认关闭**：`READER_BOOK_DEEPLINK=0` 时点书落 `/reader/`；设为 `1` 且
   `source_item_id` 为纯数字时才拼 `/reader/read/<id>`。未在生产确认 reader 的书籍 id
   与 Calibre `books.id` 同一空间前，不声称 R4 深链已通过。
10. **本期不接 `visibility.modules` 开关**：书架对所有已登录用户可见；旧用户的
    `visibility.modules` 不需要持久迁移。未登录时 API 401，前端跳登录。
11. **审计只记动作/字段/长度**：`bookshelf.add/update/remove` 的 params 只含
    `catalog_id`、状态、进度、`note_len`，不记备注正文、密码、token 或内网地址。
12. **Calibre-Web 绑定不跟随登录重定向**：真实 CW 的 `POST /login` 成功是
    `302 + Set-Cookie`，失败是 `302 → /login`（[recon/calibre.md](../recon/calibre.md)）。
    自动跟随后成功响应会丢掉 `Set-Cookie`，失败也会被跟成 200 登录页；绑定与
    登录后复查都必须 `follow_redirects=False`，否则 R1 的「重新绑定并验证」
    在真实 CW 上会误报 `upstream_failed`。回归测试用 302 桩锁住两条分支。

## 3. 接口与数据

新增 6 条路由：`GET /api/bookshelf`、`GET /api/bookshelf/candidates`、
`GET|PATCH|DELETE /api/bookshelf/{catalog_id}`、`POST /api/bookshelf`。
`candidates` 必须注册在动态路由之前。PATCH 的 `progress_percent` 请求类型故意放宽为
`Any`，由 service 判 400（`"abc"`、`1.5`、`true` 不落 422）；省略字段 = 不改，
`null` = 清空进度/文本/备注（`status` 为 null 时 400）。

`READER_URL` 只填 reader 前端 origin，不带 `/reader/`；`READER_PUBLIC_URL` 可带
`/reader/`，后端归一化为 origin。两个公网键（`READER/KREA_PUBLIC_URL` 与
`CALIBRE_PUBLIC_URL`）指向同一 book 域，只配一个也得到同一 origin。

## 4. 被否方案

| 方案 | 为什么没选 |
|---|---|
| 放宽 `configured()` 让页面「看起来已配置」 | 会把「缺配置」伪装成「能免登」，真正的会话问题仍然存在；违反先取证再修。 |
| 新建 `reading_records` 表 | 与 0098 的 `catalog_user_shelf` 出现两套状态，需要双写/迁移；扩展旧表最小。 |
| 只存 localStorage | 不能跨设备、不能服务端按人隔离、无法审计。 |
| 复制 Calibre 整库进 SQLite | 违背需求边界，数据冗余与同步复杂。 |
| 新建 reader/OIDC 账号体系 | 主人已确认沿用 Calibre 凭据。 |
| iframe 嵌 reader / 重造阅读器 | 跨域 Cookie/CSP 未评估，且明确超出范围。 |
| 把书架塞进 `/api/deck` 首屏 | reader/Calibre 故障会拖慢首页，且 `/api/deck` 契约冻结。 |
| 默认强制 `/reader/read/<id>` | reader id 空间未核实，可能打开错误书；故默认回退 + 开关。 |
| 自动同步 reader 阅读进度 | reader 无稳定进度 API 事实，写回会越界；本期只手工记录。 |

## 5. 后果与风险

- 生产 `.env` 实际值未知：先按 `/api/health/sso` 与 `missing_config` 取证；
  `READER_URL` 带 `/reader/`、公网 origin 落错、reader 与 CW 的 session key 不一致，
  都只能在生产人工定位；deck 侧不改容器。
- 旧库升级到 v4 前应备份 `.data/deck.db`（含 WAL/SHM）；迁移在单事务内执行，
  失败回滚并拒绝启动。
- 个人数据不做字段级加密；DB/WAL 0600、数据目录 0700 的已知边界不变。
- 深链开关是人工验证后的运维动作；不验证就保持 `0`。
- 需求 R1 的真实登录态与 R4 的真实深链属于人工验收门；本地桩不能替代。

## 6. 验证

- `tests/test_bookshelf.py`：服务层 CRUD、幂等、校验无部分写入、按人隔离、
  下架保留、选书搜索/分页/作者命中、freshness 空态/过期/首次失败、笔记收敛、
  深链开关、legacy `status='none'` 行详情 404 与重新加入的备注优先级（含两者
  都非空、MCP 移出后重新加入的完整链路）、删除用户后的 FK 级联、删除审计。
- `tests/test_bookshelf_api.py`：6 路由匿名 401、响应形状、CSRF、跨用户 404/403、
  重复删除、请求里的 `user_id` 不生效、CRUD 不改 `catalog_items`、legacy none 行
  GET 404 与重新加入的备注优先级、空 `status` 过滤 400。
- `tests/test_personal_isolation.py`：MCP `update_my_shelf` 冲突更新时响应里的
  `added_at` 是数据库真实首次加入时间。
- `tests/test_db_migrations.py`：fresh v4、v2/v3 旧库升级、列/索引/回填、幂等。
- `tests/test_route_manifest.py`、`test_route_order.py`、`test_openapi_contract.py`、
  `test_response_contract.py`：118 路由 / 99 路径、candidates 顺序、新请求/响应模型。
- `tests/test_account_hub.py`：`missing_config` 组合、公网 origin 归一化、
  `/api/health/sso` 缺 `CALIBRE_URL` / 缺 `READER_URL` / reader 返回非 JSON 的失败
  注入（异常分支也保持固定第四步名），以及 mock 的四步全 ok 链路（断言不下发
  内网地址或会话值）。
- `tests/test_config_contract.py`：`READER_BOOK_DEEPLINK` 默认关闭。
- `tests/test_catalog_adapters.py`：Calibre 绑定的真实 302 行为——成功 302 的
  `Set-Cookie` 不丢；登录后复查回 302 → `/login` 必须判失败，不被跟随成 200 登录页；
  `check_session` 对过期会话返回 False，避免 `/api/me/bindings/check` 误报 bound。
- `tests/test_shelf_frontend.py`：真跑 `web/js/shelf.js` 的 `load()` 渲染路径，
  覆盖恶意书名/作者/进度/备注/封面只出文本、空态可加书、错误态可重试、
  `#mod-shelf` 独立模块与 390px 两列 `repeat(2,minmax(0,1fr))`。通用
  `test_web_dom.py` / `test_a11y.py` / `test_web_mobile.py` 仍保留，但不再被表述为
  书架 XSS/空错态的专项证据。
- 真实起服与生产人工步骤见 [runbooks/bookshelf.md](../runbooks/bookshelf.md)。
