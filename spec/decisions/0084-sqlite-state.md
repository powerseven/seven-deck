# 0084 — 状态存储从 JSON 文件迁到 SQLite（WAL）

日期：2026-12-04
状态：已实现（P1 数据层迁移，待人工验收）
关联：`0001`（分层）、`0011`（多账号）、`0026`（通知）、`0027`（任务链）、
`0030`（个人令牌）、`0043`/`0044`（播放历史/续播）、`0070`（批注）

## 背景

`.data/` 下曾有 17 个状态文件（`users/tokens/vault/bookmarks/favorites/annotations/
reminders/chat/summaries/notifications/notify_read/watch_state/resume/plays.log/
writes.log/session.key/vault.key`）。Web 进程、MCP stdio 进程、巡检任务三个写者
共用，模块里的 `_load() → 改 → _save()` 没有跨进程文件锁；`tmp.replace` 只保证
不写坏，**不保证不丢**。需求里用两个进程各写 100 条 bookmark 复现了
`expected=200 actual=100`。批注还只按书存，不区分用户；确认令牌、票据 jti、
探测缓存放在进程内存，多 worker 状态不一致。

## 决策

1. **单文件 SQLite（WAL）**：`.data/deck.db`，标准库 `sqlite3`，不引 ORM。
   所有写路径 `BEGIN IMMEDIATE` + `busy_timeout`，单行 UPSERT/短事务。
   两个进程各写 100 条 bookmark 最终 200 条（`tests/test_db_concurrency.py`）。
2. **版本事实源是 `PRAGMA user_version`**。`migrations/000N_*.sql` 按编号顺序
   幂等执行；`schema_migrations` 只存 `(version, filename, sha256, applied_at)`，
   用来发现「已应用的迁移文件被改过」。跳号、重名、校验和不符、库版本高于代码
   都拒绝启动。
3. **迁移事务**：每个文件一个 `BEGIN IMMEDIATE`，用 `sqlite3.complete_statement`
   逐句执行；**禁用 `executescript`**（它隐式提交，实测会 `cannot commit -
   no transaction is active`）。SQL 失败 → 回滚，`user_version` 不变，进程非 0。
4. **首次 JSON 导入**：只读扫描 → 解析/归属校验 → 迁移前 `.backup` + legacy JSON
   备份 → 单事务导入 → 条数+抽样校验 → 写 `meta.legacy_json_imported`。
   任一坏数据回滚，不半迁移运行；重复 migrate 直接跳过。
5. **批注主键 `(user_id, book_id)`**：同一本书两个用户互不可见。旧数据只有书号，
   默认归唯一管理员；0 个或多个管理员时必须显式
   `--annotations-owner <user_id>`（或 `DECK_ANNOTATIONS_OWNER`），不自动均分。
6. **`session.key` / `vault.key` 不迁库**：避免 DB 备份同时含密文和密钥；两者
   权限 0600，单独离线备份。含敏感字段的 legacy JSON 导入时先 0600，成功后归档
   0400，保留 30 天。
7. **跨进程状态落库**：确认令牌 → `pending_confirms`，票据 jti → `handoff_jti`，
   探测缓存 → `probe_cache`。错用户确认不消耗令牌。
8. **审计走表**：`writes.log` 改为 `audit` 表，`(ts DESC, id DESC)` 索引；
   `recent_writes` 按 id 分页。运行时不再读整份日志文件。
9. **备份**：迁移前 `Connection.backup()` 到
   `backups/pre-migrate-v<from>-v<to>-<UTC>.db`（首次无库写空 v0 基线）；
   legacy JSON 另存 `backups/json-<UTC>/` + `SHA256SUMS`；每日
   `backups/daily/deck-YYYYMMDD.db`，只保留最新 14 份，仅 Web 进程启动该任务。
10. **恢复**：`db_cli restore --from ... --yes`，先校验 integrity/version，再给当前
    库做安全备份，清 `-wal`/`-shm`，原子替换，重新 initialize/导入。

## 被否决的替代方案

- **文件锁（fcntl/flock）包住整文件读改写**：能防丢写，但每个读者仍要读整份
  JSON；没有索引、没有事务、崩溃恢复要靠自己写 journal，批注隔离也只能在
  JSON 结构里再加一层。改动面更大、可靠性更差。
- **单写者进程 + 队列**：要求 Web/MCP/巡检都改成客户端，部署多一个常驻服务；
  当前三个写者都是同一台 NAS 上的本地进程，SQLite 足够。
- **Postgres/MySQL**：多一个容器、多一套备份/升级/凭据管理；本期不做多机，
  收益为零。
- **ORM（SQLAlchemy 等）**：表只有二十来张，SQL 直接写更可控；新增重依赖违反
  仓库「能用标准库就不引」的惯例。
- **`synchronous=FULL`**：并发不丢与断电不丢是两件事；本决策接受 WAL +
  `NORMAL` 下断电可能丢最后一个已提交事务（RPO 见下）。若验收要求提交即落盘，
  改 `FULL` 即可，不改其它设计。

## 迁移与回滚

```bash
uv run python -m seven_deck.db_cli migrate --dry-run   # 只读，不建库不改文件
uv run python -m seven_deck.db_cli migrate             # 正式迁移（先停写者）
uv run python -m seven_deck.db_cli verify --legacy     # 双读校验
uv run python -m seven_deck.db_cli backup              # 手动每日备份
uv run python -m seven_deck.db_cli restore --from .data/backups/pre-migrate-v0-v1-....db --yes
```

回滚点：迁移前 `.backup` + legacy JSON（原样保留 30 天）。回滚会丢掉迁移后新写入
的数据，runbook 要求先导出。首次迁移没有旧 DB 时生成空 v0 基线，restore 后重新
initialize/导入即可回到迁移前条数。

## 2026-12-04 返工修正（独立评审 P0/P1）

- `verify --legacy` 补齐 tokens/bindings/watch_state/annotation item 总数与多用户
  chat 计数；删空 tokens/bindings 会返回非 0。
- `migrate --dry-run` 接受 `--annotations-owner`，多管理员可预演。
- 结构化 legacy JSON 的坏条目/缺必填字段默认中止；chat 超 40 裁剪写
  `trimmed/retained`；favorites 全量导入不静默截断。
- 用户写路径改为 repository 事务内按用户/按字段写；最后一个管理员检查、绑定替换、
  密码代数都在同一事务；旧整表快照不再删除并发新建用户。
- 批注恢复「Calibre 会话 + 用户身份」双门；只有 deck cookie 返回 401。
- COMMIT busy → `StorageBusy`；巡检状态与新事件同一事务并按 `event_key` 去重；
  首次无 legacy 也写时间戳标记，晚到 JSON 拒绝启动。

## 2026-12-05 返工修正（独立评审 REJECT 后）

- `verify --legacy` 与导入事务共用 `verify_legacy()`：条数之外按类抽
  `min(3,n)` 条核对字段。**批注 owner 的真相源是 legacy 源数据**：`users.json`
  的唯一管理员，或多管理员时显式 `--annotations-owner`/`DECK_ANNOTATIONS_OWNER`；
  DB 的 `meta.annotations_owner` 只作记录/展示与比对目标，绝不能拿来反推 owner。
  所有批注行的 `user_id` 与 meta 都必须等于源 owner；不一致时 `diffs` 定位到
  `annotations`、exit=2。`verify` 用只读连接，不隐式建库/迁移。
- 测试隔离同时覆盖 `DECK_DATA_DIR` 与 `DECK_DB_PATH`（都指向用例的 tmp_path），
  并在用例前后清 `db._ready` 缓存；CI/`.env` 继承的外部 `DECK_DB_PATH` 不会让
  测试写真实状态库。
- `data_dir()`/`db_path()` 返回绝对路径：相对 `DECK_DATA_DIR`（如 `.data`）也能
  只读打开，`verify`/健康检查不会因 `Path.as_uri()` 抛 ValueError 误报 503。
- DB 故障时 `_current_user` 不再吞异常：已登录请求的 `/api/deck`、
  `/api/notifications`、`/api/me` 返回 503 `storage_unavailable`，而不是 401。
- 两进程带 legacy 首次启动：`import_all` 在 `BEGIN IMMEDIATE` 内重读
  `meta.legacy_json_imported`，后到者跳过，不再撞 `users.name` 唯一约束。
- 首次无 legacy 写 `legacy_import_report={"skipped":"no_legacy"}` + 纳秒标记；
  之后出现任何 legacy 文件一律拒绝启动，人工确认后只能用
  `migrate --force-legacy-import` 显式导入，不再有 `+2s` 静默窗口。
- 空 legacy JSON 按空处理；`pages` 列表校验 `index.html`、GET 不写库；
  `/api/health` 反映 DB 故障返回 503；审计落库失败只记日志，不把外部已写成功
  的请求变成 503；旧 JSON 备份包含 `pages/*/meta.json`。
- 读改写收进 repository 单事务：bookmark 更新、resume 标题合并、vault token
  条件更新、summary 写入+裁剪；pending/jti/probe 过期行顺手清理。

## 风险与限制

- WAL 在 NFS/网络盘不可靠：`deck.db` 必须在 NAS 本地盘。启动校验
  `journal_mode=wal`，失败拒绝启动。
- `synchronous=NORMAL`：断电可能丢最后一个已提交事务；RPO ≤ 最近一次每日备份
  （迁移前另有快照）。RTO 目标 ≤ 15 分钟（本地恢复），以 `spec/runbooks/db-restore.md`
  的演练记录为准。
- 迁移时旧进程仍在写：部署必须先停 Web/MCP/巡检。归档 0400 挡不住
  `tmp.replace` 回写（rename 只要目录写权限），所以启动守卫以
  `meta.legacy_json_imported` 时间戳为准：任一 legacy 文件 mtime 晚于导入时间，
  或标记为空但磁盘出现 legacy 文件，或首次确认无 legacy 后又出现旧文件，
  都拒绝启动（2026-12-04 / 2026-12-05 返工修正）。
- 删除成员会级联删 `bindings/tokens/bookmarks/favorites/annotations`；`audit` 保留。
  这与旧 JSON 留下孤儿数据的语义不同，已作为评审默认决策记录。
- `pages` 的 HTML 仍在磁盘，元数据在 `pages` 表；发布仍写一份 `meta.json` 作为
  回滚/回收站兼容副本，但读取以 DB 为准。
- `jobs` 本期只建表，没有消费者。
