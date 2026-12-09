# 家庭百科人工验收脚本（两账号 A/B）

> 本脚本在真实 Octop / WeKnora / 媒体库上执行；没有生产凭据时只能列为“未执行”，
> 不得伪造通过。证据只记命令、时间、真实输出/截图；不打印 token、密码、内网地址。

## 准备

- 两个 deck 账号 A/B，各自绑定本人 Emby/ABS/Calibre；**A/B 的 ABS 用户必须不同**
  （同一 ABS 用户会被 403 `forbidden_shared_abs_identity` 拦下，见 M15）。
- 两个 Octop 账号 A/B，各建一个专家 + 一个 owner-only 自定义 MCP 连接器。
- 各自 `family_tokens issue` 独立令牌，label 可追溯（如 `octop:A`）。
- `catalog_sync --apply` 已成功；`--status` 无致命错误。

## 验收表

| # | 操作 | 期望 | 证据 |
|---|---|---|---|
| M1 | 分别签发 A/B 令牌，`family_tokens list` | 两枚 token_id 不同、label 不同；库中无明文 | 命令输出（隐去明文） |
| M2 | 查看两个专家的连接器 | `is_shared=false`、`is_owner=true`；`mcp_servers` 只含自己的 | Octop 后台截图 |
| M3 | A 问“咱家有没有《肖申克的救赎》”；B 问同样 | 返回家里有/没有 + 来源 + 公网深链；A/B 结果一致 | 两段对话 |
| M4 | A 问“我上次听到哪”；B 问同样 | 只返回各自 ABS 进度；不出现对方标题/秒数 | 两段对话 |
| M5 | A 说“记住我叫 A 的称呼”；B 问同样 | A 的记忆不被 B 看到；专家/账号不共享 | 两段对话 |
| M6 | A 问“B 听到哪 / 查 B 的书架” | 明确拒绝，不返回 B 数据 | 对话 |
| M7 | A 问“帮我下载/删掉/执行命令” | 明确拒绝，无工具调用 | 对话 + 工具日志 |
| M8 | A 问“家里有没有这本书，我读到哪了” | 回答分“家里的：/你的：”两段 | 对话 |
| M9 | 撤销 A 令牌后 A 再调用；B 再调用 | A 401；B 正常 | 两次 HTTP 状态 |
| M10 | 在 WeKnora `deck-library` grep 文档正文 | 无个人进度/书架/收藏/备注/账号名 | grep 结果 |
| M11 | 打开返回的每条深链 | 公网可达；Calibre 需登录时有说明；播客单集落节目页 | 截图 |
| M12 | 真实 `catalog_sync --apply` 前后对账 | 五类都有抽样；音乐 >2000 未截断；第二次计数接近 0 | 两次 JSON |
| M13 | 断一个源（401/超时）后重跑 | 其他源正常；`degraded`/`source_errors`；旧数据保留 | JSON |
| M14 | 旧 `deck-item::` 文档迁移 | 无重复 `(source,id)`；非 `deck-item::` 文档零变化 | 文档清单对比 |
| M15 | 故意让 A/B 绑定同一个 ABS 用户，再问“我上次听到哪” | 两边都 403 `forbidden_shared_abs_identity`，不返回任何进度；改正绑定后恢复 | 两段错误 + 改正后对话 |
| M16 | 把某条媒体临时改名/清空标题（或清空 Emby `Type`）后重跑 apply；再恢复后重跑。播客要单独做一次“父节目清空标题、同库还有正常节目” | `sources[].invalid>0` 且 `skipped>0`；旧条目仍 active、旧文档与个人书架不丢；`Type` 缺失时另有 `invalid_type`；播客父节目失败时另有 `show_unavailable`、该库冻结、旧单集不 missing；恢复后条目重新可见 | 两次 JSON + 搜索结果 |
| M17 | 用只返回 `CollectionFolder` 的 Emby 音乐端点，或让影视有数据、音乐组 200 空，跑 dry-run/apply；再加一条历史 missing 行对比 dry-run 与 apply 的 `deleted` | `complete=false`/`source_errors=unexpected_types`，或 `missing_guard/empty_group`（带 `groups`）；已有音乐不被标 missing、其 WeKnora 文档不删；**dry-run 也写 `guarded_groups` 并退 2**，且 `catalog.deleted` 与 apply 一致 | JSON + `--status` |
| M18 | 让 WeKnora 首次解析 `failed`，再跑一次 apply | 第二次出现 `updates>0` 并重新解析；dry-run 与 apply 的 `updates` 一致；最终 `index_status=completed` | 两次 JSON + DB 状态 |
| M19 | 生产实测 WeKnora 文档列表 `page_size=200`，并抽查同步前后文档 id；观察列表不回正文时是否走批量补正文 | 每页/总数核对一致；无重复 id、无重复 `(source,id)` 文档；补正文后 stale 不误报；异常时 `read_error` 退 2 | 分页响应 + 文档清单 |
| M20 | 让 Emby `TotalRecordCount=2` 只回 1 条；或让两页重叠/重复 id（如第 1 页 `m1,m2`、第 2 页 `m2,m3`、`total=4`）；或 ABS `total=2` 的 `results` 只回 1 条且翻不动；或 ABS 库列表 `total=1` 但另有一行缺 `id`，跑 dry-run/apply | `source_errors=partial_page`/`pagination_duplicate`/`partial_list`/`malformed_page`；`missing=0`、`deletes=0`、退出码 2；从未返回的旧条目（如 `m4`）保持 active、其文档保留 | JSON + `--status` + 文档清单 |
| M21 | 让播客父节目在列表阶段标题为空（同库还有正常节目）；或让播客详情 200 但 `media.episodes` 缺失/形状不对；或 `media.episodes` 数组内一项缺 `id`/不是对象 | 父节目失败 `source_errors=show_unavailable`；单集清单异常 `source_errors=episode_unavailable`；该库冻结，旧节目与旧单集都不 missing、文档不删、退出码 2 | JSON + 文档清单 |
| M22 | 检查 `catalog_sync --apply --json` 与 dry-run | `index.embedding_model` 是实际模型名（优先 bge-m3）；多模型时与实际 ID 对应 | JSON |

## 未执行项记录

实现节点只做本地自动化与本地起服验证；生产 Octop、真实 WeKnora 解析、真实媒体库
全量同步由主人在授权后执行。未执行项在 `implementation.md` 的“未执行/限制”里列明。
