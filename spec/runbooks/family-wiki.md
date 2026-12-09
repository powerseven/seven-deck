# 家庭百科操作手册（runbook）

> 对应 ADR：[0098](../decisions/0098-family-wiki.md)。生产部署/配置变更**需主人另行授权**；
> 本手册里的生产步骤只写操作，不代表本节点已执行。

## 0. 边界

- 家庭层：全家共享的媒体元数据，所有账号可查；只读。
- 个人层：书架、备注、音乐收藏、ABS 听课进度；按 deck `user_id` 隔离，只本人可见。
- 个人数据**不写 WeKnora**；`deck-library` 只有家庭层展示字段。
- 家庭 MCP 只认 `fmcp_`；管理员 `MCP_TOKEN` 与 `/mcp` 完全独立。
- 不提供下载、删除、转码、刮削、执行命令。

## 1. 前置检查（生产）

1. 备份状态库：`cp -a .data/deck.db*` 到独立目录，或按 `db-restore.md` 做 `.backup`。
2. 确认 SQLite 支持 FTS5 trigram：
   `uv run python -c "import sqlite3; c=sqlite3.connect(':memory:'); c.execute(\"create virtual table t using fts5(x, tokenize='trigram')\")"`。
3. 确认 WeKnora 可访问、`WEKNORA_API_KEY` 可读、`deck-library` 已配置 Embedding 模型
   （BGE-M3 优先）。缺模型时同步会拒绝 apply，不会自动删库重建。
4. 确认 Octop 预检（0098 §9.5 / `spec/octop/family-wiki/README.md`）：
   自定义 MCP 支持 headers、连接器按账号归属、`streamable_http` 可用。
5. 家庭 MCP 开关默认 `FAMILY_MCP_ENABLED=0`；需要启用时改 `.env` 并重启，属于生产配置变更。
6. Emby 预检：音乐/专辑必须走 `/Items?UserId=<uid>&Recursive=true`（`/Users/{uid}/Items`
   对 Audio 条件会被无视，恒返 `CollectionFolder`）；确认 `TotalRecordCount` 为 0 时仍能翻页。
7. WeKnora 预检：实测文档列表 `page_size=200` 是否被接受；若服务端自降页大小，同步会按
   `meta.page_size` 翻页并做重复/半截自检，异常时以 `read_error` 退 2，不会静默建重复文档。

## 2. 入库

```bash
# 只读预演：不建库、不写 SQLite、不写 WeKnora
uv run python -m seven_deck.catalog_sync --dry-run --json

# 真正写入 SQLite + WeKnora
uv run python -m seven_deck.catalog_sync --apply --json

# 第二次 apply 应看到 created/updated/missing/deleted 接近 0
uv run python -m seven_deck.catalog_sync --apply --json

# 只看状态
uv run python -m seven_deck.catalog_sync --status --json
```

- 单源失败：其他源照常，旧数据保留；报告 `source_errors` / `degraded`，退出码 2。
- missing 判定按**组/库**：组 `groups[scope]=true` 且本次是全量快照才参与对账；
  源级 `complete=false` 只影响失败的组，其他完整组仍会对账。增量游标、单档详情
  失败（如 ABS 播客单集）都不会误标旧条目。**父子依赖也按库冻结**：父节目在列表
  阶段就无法产出记录（`show_unavailable`），或详情里单集元素非对象/缺 `id`
  （`episode_unavailable`）时，整库退出本轮 missing/删除对账——只保护父项不够，
  同库其他正常节目会让组仍算完整，旧单集就会丢文档。
- 组级完整性：Emby 的 `video/music_album/music_track`、ABS 每个 library 分别判定。
  某组 200 空但库里仍有该组条目时，只冻结该组（`missing_guard/empty_group` 退 2），
  不标 missing、不删 WeKnora 文档；其他组正常对账。
- 半截清单：以**唯一 id 数**而不是请求偏移判断完整性。Emby 空页结束时若
  `len(seen_ids) < TotalRecordCount` → `partial_page`；页间重叠/重复/服务端忽略
  `StartIndex` → `pagination_duplicate`；行缺 `Id` → `malformed_page`。ABS
  `len(results) < total` 且翻页无进展（或响应缺 `total`）→ `partial_list` /
  `total_unknown`；ABS 库列表（含翻页）出现非对象或缺 `id` 的行 →
  `malformed_page`，不依赖 `total` 是否恰好等于合法行数。以上都冻结该组，
  不标 missing、不删文档，退出码 2。
- 非法记录：有 id 但标题为空的条目记入 `invalid_keys`，旧条目保持 active、文档不删；
  Emby 有 id 但 `Type` 缺失/为空时同样逐 key 保护，并报 `invalid_type` 冻结该组
  （类型分类不可信）。报告 `sources[].skipped/invalid` 可见；修好元数据后下次 apply
  自动恢复更新。
- dry-run 与 apply 共用组级守卫：被冻结的组会写进 `sources[].guarded_groups` 和
  `source_errors`（带 `groups`），dry-run 同样退 2，不要只看 `deletes=0`。
- 搜索最多返回 500 条；到上限时 `degraded` 里会有 `result_cap` 且没有
  `next_cursor`，需要缩小查询（加类型/来源/年份）继续找。
- 只跑一个源：`--source emby|abs|calibre`；不会动其他源的文档。
- Calibre 增量：`catalog_sync_state.cursor` 存 `last_modified|id`；默认 apply 会带游标，
  只处理新/变更书。删除只能靠全量对账发现，所以默认每 24h
  （`CATALOG_CALIBRE_FULL_HOURS`）自动全量一次；也可手工
  `catalog_sync --apply --source calibre --full`。旧 `/mcp sync_library_index` 强制全量。
- 连续 apply 的第二次计数应接近 0；`missing/deleted` 条目重新出现会恢复 active 并重建 FTS。
- 旧文档迁移：只处理 `deck-item::`；同一 `(source,id)` 多篇会归并，标题变化用 update
  不 delete+create；非 `deck-item::` 文档零改动。
- 索引解析异步：`pending`/`processing` 时不要宣称“可语义搜索”；`failed` 会清
  `indexed_hash`，**下一次 apply 会强制 update 重新触发解析**，无需手工删文档。
- `index.embedding_model` 是实际使用的嵌入模型名（多模型环境确认是否 BGE-M3）；
  只有模型名，不含 URL/令牌。
- Emby 详情补全上限 `CATALOG_EMBY_DETAIL_LIMIT`（默认 40，0=不补）。超过上限时
  报告 `sources[].warnings` 出现 `detail_limit` 与未补条数；默认值对 8000+ 条影视库
  偏小，按库规模调大或分批重跑，否则“按演员/导演查”会缺后面条目的元数据。
- 空快照保护：某源采集成功但有效记录为 0、且库里仍有 active 条目时，本轮不会标
  missing，而是报 `missing_guard/empty_snapshot` 退 2；先查端点/过滤条件，确认是
  真的空库后再人工处理，脚本不会自动清空。有组级信息的源报
  `missing_guard/empty_group` 并带 `groups` 列表。
- dry-run 的 `catalog.missing/deleted` 是下一次 apply 的计划下线数，可用于预览。
- 并发：`catalog_sync_lock` 单飞；第二个进程退出码 1，不会双写。

## 3. 创建专家（每个账号一次）

1. 在 deck 建/确认账号，绑定本人 Emby/ABS/Calibre；确认 `bindings.abs.remote_id` 存在。
   **A/B 必须绑定不同的 ABS 用户**；两个 deck 账号绑同一 ABS `remote_id` 时，个人进度
   接口会返回 403 `forbidden_shared_abs_identity`（ABS 侧无法再按 deck 账号细分）。
2. 签发家庭令牌：
   ```bash
   uv run python -m seven_deck.family_tokens issue --user <deck-name> --label "octop:<octop-account>"
   ```
   明文只出现一次；放进密码管理器，**不写仓库、不发聊天、不进模板**。
3. Octop 用普通用户（非管理员）登录，创建自定义 MCP 连接器：
   - URL：`http://<deck-lan>:9100/mcp/family`（仅内网；公网必须 TLS）
   - Header：`Authorization: Bearer <fmcp_...>`
   - Transport：`streamable_http`
   - Visibility：`owner`，名称 `family-wiki-<成员 slug>`
   - **不要配 OAuth**（避免覆盖固定 Authorization header）
4. 在该账号下创建“家庭百科 · <成员>”专家：
   - 套 `spec/octop/family-wiki/SOUL.md` 与 `system-prompt.md`
   - MBTI `INFJ`，记忆开启
   - `mcp_servers` 只选自己的 `family-wiki-<slug>`
   - 技能白名单为空；禁止 terminal/shell/文件写入/浏览器/下载器/管理员 `/mcp`
5. 验证：`tools/list` 恰好 10 个；问“家里有没有《肖申克的救赎》”“我上次听到哪”；
   混合问题回答分“家里的：/你的：”。

## 4. 令牌轮换 / 撤销 / 泄露

```bash
uv run python -m seven_deck.family_tokens list --user <deck-name>
uv run python -m seven_deck.family_tokens revoke --user <deck-name> --id <token-id-prefix>
```

- 轮换顺序：签发新 token → 更新 Octop 连接器 header → 验证工具可调 → 撤销旧 token。
- 撤销后下一次 HTTP 请求立即 401；已建立会话不能继续用旧身份。
- 泄露处置：先 revoke，再查审计/日志；**不要**把 token 贴到聊天或工单。
- 删除 deck 用户：`family_mcp_tokens` 外键级联删除；个人表同样级联。

## 5. 隐私边界

- `deck-library` 只允许家庭层字段：标题、年份、类型、来源、别名、作者/演员/旁白、
  丛书、标签、简介、公网深链/封面。**不得**出现 `user_id`、进度、书架、收藏、备注、
  账号名、ABS/Emby/Calibre 用户名、上游令牌、内网地址。
- 专家只返回当前令牌账号的个人数据；被问他人时拒绝，不猜。
- 个人 ABS 进度依赖“一 deck 账号 ↔ 一 ABS 用户”；共享 ABS 身份会被 403 拦下，
  这是隐私保护，不是故障。
- 审计只记工具名、catalog_id、秒数/`note_len`、结果；不记备注正文、不记 token。
- 家庭层共享意味着所有家人可见；儿童不宜/私密库必须由主人指定排除（另立 ACL）。

## 6. 故障排查

| 现象 | 先看 | 处理 |
|---|---|---|
| `/mcp/family` 404 | `FAMILY_MCP_ENABLED` | 置 1 后重启；仍 404 看启动日志 |
| 401 | Header 是否 `Bearer fmcp_`；token 是否撤销 | 重新签发/更新连接器 |
| 403 `not_bound` | `bindings.abs.remote_id`、本人 ABS token | 让本人重新绑定；禁止 root 代写 |
| 403 `forbidden_shared_abs_identity` | 是否有多个 deck 账号绑同一 ABS 用户 | 给每人绑本人的 ABS 账号后重试；不要绕过 |
| `degraded` / `source_errors` | `catalog_sync --status`、`last_error` | 修源后重跑；旧数据仍可查 |
| `empty_snapshot` / `empty_group` | 端点是否被上游无视、过滤条件是否失效；`groups` 指向哪一组 | 先修端点/配置；确认空库前不要绕过保护 |
| `unexpected_types` / `pagination_duplicate` / `malformed_page` | Emby 音乐端点、分页参数、返回行是否缺 `Id`；ABS 库列表是否有非对象/缺 `id` 行 | 改用 `/Items?UserId=`；检查 `StartIndex`/`Limit` 与上游数据；ABS 行形状修好前该库保持冻结 |
| `partial_page` / `partial_list` / `total_unknown` | 服务端声明总数与实际返回；ABS 分页参数 | 先修上游/代理截断；确认完整前不要手工标 missing |
| `episode_unavailable` / `show_unavailable` | 播客父节目能否产出记录；详情 `media.episodes` 是否缺失/形状变化、单集是否缺 `id` | 查 ABS 版本/详情接口；该库保持冻结，旧节目与单集都不删；父子依赖不能只靠逐 key 保护 |
| `invalid_type` / `sources[].invalid` > 0 | 哪条记录标题为空或 `Type` 缺失 | 修源数据；旧条目与文档已保留，恢复后自动更新 |
| `invalid_record` | ABS 行的 `media` 是否不是对象等形状异常 | 修上游数据；该库本轮冻结，旧条目不删；标题空不触发此错误 |
| `warnings: detail_limit` | `CATALOG_EMBY_DETAIL_LIMIT` | 按库规模调大/分批重跑；不影响“有没有”，只影响人物检索完整性 |
| `index_stale` | WeKnora 库/模型/解析状态 | 修 WeKnora 后重跑 apply；`failed` 文档会自动重推 |
| WeKnora `read_error` | 分页重复、total 不足、库不可读 | 按 fail-closed 处理，不要手工删文档凑数 |
| 语义搜不到但结构化有 | `parse_status` | 等解析完成；不要宣称已可搜 |
| 连接器不可达 | Octop 容器到 deck 的网络 | 修网络；不要改用共享管理员 token |
| 深链打不开 | `*_PUBLIC_URL` 是否公网 | 修配置后重跑同步（hash 变化会重推） |

## 7. 回滚

1. 关闭家庭 MCP：`FAMILY_MCP_ENABLED=0` 重启 → `/mcp/family` 404；`/mcp` 不受影响。
2. 撤销全部家庭令牌：逐个 `family_tokens revoke`。
3. 代码回滚到 v2：v3 数据库会被 `SchemaVersionError` 拒绝，必须恢复迁移前自动备份
   （见 `spec/runbooks/db-restore.md`）。
4. 生产部署/配置回滚需主人授权；本仓库不自动执行。
