# 0098 · 家庭百科：家庭媒体 Catalog + 个人层 + 每账号 MCP 专家

- 状态：**已实现（待主人验收；生产部署与生产配置未授权）**
- 日期：2026-12-07
- 分类：数据格式 / 检索 / 接口 / 安全
- 交叉链接：[0005](0005-internal-vs-public.md)（取数内网 / 输出公网）、[0006](0006-mcp.md)（MCP 身份）、[0007](0007-search-tools.md)（跨库搜索）、[0008](0008-write-tools.md)（写操作预览/绝对值/留痕）、[0011](0011-multi-user.md)（deck 多账号）、[0020](0020-phase3-semantic-search.md)（WeKnora 索引）、[0021](0021-semantic-hybrid-fast-path.md)（hybrid 快路）、[0084](0084-sqlite-state.md)（SQLite 迁移）、[0085](0085-security-boundaries.md)（安全边界）、[0087](0087-api-layering.md)（API 分层）、[0089](0089-media-catalog.md)（被本文修订）、[0094](0094-home-ask-deck-only-chat-frame.md)（首页只由 Deck 回答）。

## 1. 背景与结论

主人要把家庭 AI 助手做成“家庭百科”：像日常对话一样问答，但答案以家庭媒体库为依据，
能回答“有没有 / 能不能看 / 在哪看 / 给链接”，并且有长期记忆与固定性格。入口在 Octop，
每个家庭成员用自己的 Octop 账号，各有一个专属专家；不恢复七小站首页的“问谁”。

本记录采纳并修订 0089 的 Catalog 思路，新增一条**独立于管理员 `/mcp` 的家庭 MCP 通道**：

1. `catalog_items` 及辅助表统一 Emby / Audiobookshelf / Calibre 的书、影视、听书/课程、
   音乐、播客元数据；`catalog_id = source:kind:source_item_id`，`metadata_hash` 幂等。
2. 新增 `python -m seven_deck.catalog_sync`：默认 dry-run，`--apply` 写 SQLite 和
   WeKnora `deck-library`；只处理 `deck-item::` 文档；单源失败保留旧数据。
3. 新增 `/mcp/family`（Streamable HTTP），只认 `Authorization: Bearer fmcp_...`；
   令牌按 deck `user_id` 解析；10 个家庭只读 + 个人读写工具，无媒体库写/下载/删除/命令。
4. 个人层 `catalog_user_shelf` / `catalog_user_notes`，音乐收藏复用 `favorites`；
   ABS 进度只读/写本人绑定的用户令牌。个人数据**永不进入 WeKnora**。
5. Octop 模板在 `spec/octop/family-wiki/`：`SOUL.md`、`system-prompt.md`、
   `expert.template.json`、`README.md`、`verify.md`。

## 2. 继承 0089

- 统一 Catalog、稳定 ID、软删除、结构化 + FTS + 语义三层检索；
- 只读媒体入口、单源失败隔离；
- 深链/封面必须公网（0005），上游字段名不出 `adapters/`（0001）。

## 3. 修订 0089

- **五类全接**：书、影视、听书/课程、音乐、播客；推翻 0089 的音乐/播客后置。
- **家庭层共享 + 个人层独立**：不采用 0089 的细粒度家庭 ACL；若主人要排除儿童不宜库，
  另立 ACL 需求。
- **新增家庭身份**：`family_mcp_tokens` + `fmcp_` 前缀 + `/mcp/family`；不重建旧 `tokens`
  （其 `kind` CHECK 会阻止新类型），不复用管理员 `MCP_TOKEN`。
- **个人状态独立工具面**：书架/备注/音乐收藏/ABS 进度；ABS 写只用本人用户令牌。
- **`catalog_id` 用 `source:kind:id`**；kind 变化时同事务改 id，子表/个人表
  `ON UPDATE CASCADE` 跟随，不新增重复行；FTS 是虚表，同事务搬行。
- **WeKnora 是语义缓存，不是事实源**：语义命中必须回 Catalog 校验 `status='active'`。
- **软删除可恢复**：`missing`/`deleted` 条目以相同 `metadata_hash` 重新出现时，
  同一事务恢复 `active`、清 `missing_at`、重建 FTS/子表并重置索引状态，不能只清
  `missing_at` 留成永久孤儿。
- **missing 判定要“全量 + 无错 + 组级完整”**：`CatalogFetch.complete=False`、带
  `errors`、或 `full_snapshot=False`（增量游标/局部清单）一律不清旧条目；单档详情失败
  （如 ABS 播客单集）必须把整次采集标 incomplete。`CatalogFetch.groups` 再按媒体组/
  库上报完整性（Emby `video/music_album/music_track`、ABS `library:<id>`、Calibre
  `book`）；某个完整组这次 0 条、库里仍有该组 active 条目时，只冻结该组，报
  `missing_guard/empty_group` 退 2，不标 missing、不删该组 WeKnora 文档；其他组仍照常
  对账。索引删除/陈旧判定同样按 scope 过滤，DB 里查不到 scope 的旧文档一律保留。
- **“少于服务端声明的唯一 id 数”也是失败，不是到底**：完整性以去重后的 id 数
  为准，不能用请求偏移 `start` 代替。Emby 空页结束时若
  `len(seen_ids) < TotalRecordCount` → `partial_page`；页间重叠/页内重复/服务端
  忽略 `StartIndex` → `pagination_duplicate`；行缺 `Id` → `malformed_page`。
  ABS 库 `len(results) < total` 且翻页无进展 / `total` 缺失，分别报
  `partial_list` / `total_unknown`；库列表（含翻页）出现非对象或缺 `id` 的行报
  `malformed_page`，不能依赖 `total` 是否恰好等于合法行数。以上都置组 `False`，
  不进入 missing/删除判定。播客父子依赖同样 fail-closed：父节目在列表阶段无法
  产出记录时报 `show_unavailable`，详情 200 但 `media.episodes` 缺失/不是数组、
  或数组内有非对象/缺 `id` 的元素时报 `episode_unavailable`，都冻结该库，不能
  当成“这个节目没有单集”；只按父项做 key 保护不够，同库其他正常节目会让组
  仍算完整，导致旧单集被误标 missing。ABS 行有 id 但 `media` 形状坏到无法解析时
  报 `invalid_record` 并冻结该库（单纯标题空仍只按 key 保护，不冻结整库）。
- **非法记录按 key 保护；类型都读不到时再冻结该组**：适配器看到 id、但标题等
  展示字段非法而无法产出 `CatalogRecord` 时，把 `(source,id)` 放进
  `CatalogFetch.invalid_keys`；`media_sync` 把它并入 `protected_keys`，旧条目保持
  active、WeKnora 文档不删、不被标 missing，报告里 `skipped/invalid` 可见。单条
  标题非法不把整组标 incomplete，避免一个小错误冻结整个媒体库。若 Emby 有 id 但
  `Type` 缺失/为空/无法映射，连组级分类都不可信：除逐 key 保护外，再报
  `invalid_type` 并冻结该组，防止该组旧条目被误判 missing。
- **增量只用于 Calibre**：`catalog_sync_state.cursor` 存 `last_modified|id` 复合游标，
  增量返回 `full_snapshot=False`。删除只能靠全量 ID 对账发现，因此默认每
  `CATALOG_CALIBRE_FULL_HOURS=24` 小时自动全量一次（`last_full_at` 记录在
  `catalog_sync_state`）；旧 `/mcp sync_library_index` 入口始终强制 `full=True`。
  其余源是分页全量 + 本地 diff。
- **一次清洗/校验/去重，三处共用**：dry-run、SQLite、WeKnora 使用同一份标准化记录；
  被跳过的键不建文档、不删旧文档、也不因“没出现”被标 missing。
- **写完必须核对正文**：WeKnora 复查逐条比较 title 与 `metadata.content`；上游
  200 但未生效时 `verified=False`、退出码 2，不能只比标题。
- **个人 ABS 进度要求唯一上游身份**：多个 deck 账号绑同一 ABS `remote_id` 时
  读/写一律 403 `forbidden_shared_abs_identity`，先改正绑定，不假装隔离。
- **父关系只在确有父条目时建立**：只有 `episode→SeriesId`、`music_track→AlbumId`
  写 `parent_source_item_id`；Movie/Series 的 `ParentId` 是库/文件夹根节点，不参与
  Catalog 父子关系。回填 `parent_catalog_id` 用 `COALESCE(...,'')`，父条目不在
  本次快照或排在后续批次时不得写 NULL 中断整源。
- **Emby 音乐端点按 recon 修正**：音乐/专辑走 `/Items?UserId={uid}`，不再用
  `/Users/{uid}/Items`（该端点会无视 Audio 条件、恒返 `CollectionFolder`）；
  `TotalRecordCount=0` 视为未知而非到底；出现未映射类型、翻页无进展、声明总数未
  取满、详情补全失败都标组/源 incomplete。服务层再加“本次 0 条有效记录但库里有
  active 条目”保护，没有明确空库证据时不做 missing 判定。详情补全条数由
  `CATALOG_EMBY_DETAIL_LIMIT` 配置（默认 40，0=不补）；超过上限的条目在
  `report.sources[].warnings` 里报 `detail_limit`，不阻塞同步，但运维要按库规模
  调整并在 runbook 记录。
- **索引失败必须可自愈**：apply 的索引计划读 SQLite 真实 `indexed_hash/index_status`，
  不能伪造 `indexed_hash=metadata_hash`；`index_status='failed'` 或哈希落后时强制
  update 重新解析，保证 dry-run 与 apply 的 updates 计数一致。
- **WeKnora 分页 fail-closed**：翻页出现重复 id、最终条数少于 `meta.total` 或
  翻页无进展时抛错，让上层按 `read_error` 处理，绝不拿半截清单 create/delete。
- **Embedding 实际模型名要可追溯**：`ensure_deck_kb` / `_read_weknora` 记录
  `embedding_model_id` 对应的名称，apply/dry-run 的 `index.embedding_model` 带出；
  多模型环境能确认是否真的用了 BGE-M3，日志只记模型名，不记凭据。
- **身份参数宽口径拒绝**：`user_id/userId/UserID/user-id/ownerId/asUser` 等
  大小写/分隔符变体都按身份参数拒绝，返回 403 `forbidden_cross_account`。
- **协议校验失败也走稳定信封**：`tools/call` 在 SDK/Pydantic 校验前用 tools/list 的
  JSON Schema 预校验；缺必填/类型错/超范围参数返回 `invalid_argument`，未知工具返回
  `not_found`，`isError=true` + `structuredContent` 同信封，绝不回显 Pydantic 原文。
- **dry-run 预览 missing/deleted 且与 apply 同守卫**：dry-run 的 catalog 计划同时
  给出下一次 apply 会标 missing/deleted 的条数；`_planned_guards()` 的结果同时用于
  missing 过滤与 `deleted` 冻结（有守卫的源整源冻结，与 `_write_source` 一致），
  并写回 `report.sources[].guarded_groups` 与 `source_errors`，带 `groups` 并退 2。
  无组级信息的源也按 `desired | active` 的 scope 复用同一守卫，不允许
  “dry-run 退 0、apply 才退 2”或 deleted 计数不一致的两套口径。
- **搜索分页是 offset 封装**：按 `offset+limit` 重新查询，不再先取固定候选池截断；
  最多 500 条，到上限时返回 `degraded: result_cap` 且 `next_cursor=""`。上限附近
  实际取 501 条做存在性探测，保证 `result_cap` 分支可达，不静默隐藏第 501 条以后。
- **备注清空保留空行**：`set_my_note` 的空串表示清空内容但保留 `note=''` 行，
  便于更新时间/审计追溯；个人输出不返回内部 `user_id`。
- **审计是 best-effort**：书架/备注/收藏/进度的业务写入与 `audit.record()` 仍在两个
  事务里；审计失败只记 warning，不把已成功的业务回滚，也不假装“审计必然成功”。

## 4. 被否方案

| 方案 | 为什么没选 |
|---|---|
| 共用管理员 `MCP_TOKEN` | 任何人拿到就能冒充任意账号；无法按账号撤销。 |
| 共享一个 Octop 专家 / 共享连接器 | 人格、记忆、对话与令牌会串台，B 可能以 A 身份执行。 |
| 把 `user_id` 当工具参数 | 模型/客户端可以改 body 冒充他人；身份必须只来自 transport。 |
| 个人数据进 WeKnora | 共享知识库被家人登录即可见；个人进度/备注没有理由离开 SQLite/ABS。 |
| 只建 WeKnora 不建 Catalog | “有没有”必须可核对；语义检索会给近似结果，不能当拥有事实。 |
| 每次实时打五个媒体库 | 慢且单源故障会拖垮回答；Catalog 缓存 + freshness 更稳定。 |
| 自建向量库 / 进程内 embedding | 复用 WeKnora BGE-M3，避免再跑模型与第二套索引。 |
| 七小站首页加多专家下拉 | 0094 已决定首页只由 Deck 回答；本需求入口在 Octop。 |
| 直接写 Octop DB / 自动开通 | 未授权且耦合上游内部表；模板 + CLI 足够。 |
| 用 `ABS_ROOT_API_KEY` 代写个人进度 | 会写到 key 主人头上，等于伪造他人进度。 |

## 5. 后果与风险

- 多一套同步、索引、令牌维护；首跑 1.2 万级文档耗时较长，解析异步。
- Octop 生产镜像版本未知：自定义 MCP 的 `headers`、按账号归属必须部署前预检；
  不成立就停止并请求人工决策，不得共享 token/专家。
- Calibre 深链需要 Calibre-Web 登录；播客单集只落节目页（`deep_link_level=show`）。
- 家庭层默认全部共享；儿童不宜/私密库需要主人指定排除或另立 ACL。
- FTS5 trigram 需要 SQLite 支持；迁移在旧环境失败时 fail closed。
- Calibre 增量游标是 `last_modified|id`；首次接入或 `--full` 前不要手工改状态库。
- 生产部署、cron、WeKnora 重建不在本记录授权内。

## 6. 验证

- `tests/test_catalog_sync.py`：迁移/FTS、幂等、missing/deleted 恢复、kind 变更
  （contributors/个人书架/FTS 跟随）、增量游标、单源写失败隔离、dry-run 与 apply
  清洗/去重一致、WeKnora 正文复查、旧文档归并、skipped 键保留、父条目缺失/跨批次、
  空快照保护、组级空组守卫（Emby 影视+空音乐、ABS 播客+空书库）、parse failed 重试、
  dry-run planned missing/deleted 与守卫下 `deleted` 对齐、旧 `/mcp` 强制 Calibre
  全量与陈旧文档删除、Calibre 每日自动全量、WeKnora 列表缺正文时 batch 补正文、
  真实 Emby 分页重叠不误删未返回条目、`Type` 缺失不误标 missing、ABS 父子依赖
  （父节目失败/单集元素缺 id）不误删旧单集、v2 库 dry-run 提示。
- `tests/test_catalog_adapters.py`：三源字段/分页/深链、Emby `CollectionFolder`、
  `TotalRecordCount=0` 多页、音乐走 `/Items?UserId`、父子关系类型边界、
  Emby 三组/ABS 每库完整性、详情失败降级、Calibre 辅助查询失败降级、
  Emby `partial_page`/`pagination_duplicate`、ABS `partial_list`/`total_unknown`/
  `malformed_page`、播客 `show_unavailable`/`episode_unavailable`、空标题
  `invalid_keys`、`Type` 缺失 `invalid_type`。
- `tests/test_weknora_pagination.py`：200/页、服务端自降页大小、total 缺失/为 0、
  重复页与半截清单 fail-closed。
- `tests/test_catalog_query.py`：结构化/关键词/语义映射、链接白名单、错误码、
  动态时间下的 freshness/stale。
- `tests/test_family_mcp.py`：404/401、10 个工具、注解、身份参数拒绝；真实
  Streamable HTTP 用 A/B 两枚 `fmcp_` 令牌验证个人数据不串台、家庭层共享；非法类型/
  缺必填/未知工具/`limit` 越界返回稳定信封且 `isError=true`。
- `tests/test_personal_isolation.py`：两账号隔离、ABS 预览/apply、共享 ABS 身份 403、
  备注清空保留空行、章节名反查/失败降级、书架输出无内部 `user_id`、个人进度深链公网
  过滤、camelCase 身份参数拒绝、语义缺 title 回退、审计。
- `tests/test_family_tokens.py`：签发/哈希/撤销/级联/前缀隔离。
- `tests/test_octop_template.py`：模板/占位符/无秘密/话术规则。
- 人工验收脚本：`spec/octop/family-wiki/verify.md`；操作手册：
  `spec/runbooks/family-wiki.md`。
