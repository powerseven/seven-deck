# Runbook：状态库备份与恢复（SQLite）

适用范围：seven-deck 的 `.data/deck.db`（decisions/0084）。DB 里是账号、令牌哈希、
收藏、批注、提醒、通知、播放历史、审计等；`session.key` / `vault.key` **不在**
DB 里，必须单独离线备份。

## 0. 先记住三件事

1. **恢复会覆盖当前库**。先导出/备份当前库，确认要回到哪个时间点。
2. **先停写者**：Web、MCP stdio、巡检任务都写同一个库。恢复前停服务，避免旧连接
   把 `-wal` 写回。
3. **回滚点**：迁移前 `backups/pre-migrate-v<from>-v<to>-*.db`；legacy JSON 在
   `backups/json-*`（只读保留 30 天）。恢复后新写入的数据会丢。

## 1. 每日备份

Web 进程 lifespan 启动后每小时检查一次，每天（UTC）生成一份：

```bash
uv run python -m seven_deck.db_cli backup
# → .data/backups/daily/deck-YYYYMMDD.db
```

- 同名不重复；先写临时文件、`quick_check=ok` 后原子 rename。
- 只保留最新 14 份；`pre-migrate-*` 不参与清理。
- 手动清理：`uv run python -m seven_deck.db_cli prune-backups --keep 14`。
- 备份文件 0600、目录 0700；不打包 `session.key` / `vault.key`。

## 2. 恢复步骤

```bash
cd seven-deck

# 1) 停服务（Web 容器 + **宿主机上由 MCP 客户端拉起的 stdio 进程** + 巡检）
docker compose -f compose.yaml -p seven-deck stop seven-deck 2>/dev/null || true

# MCP stdio 不是 compose 里的容器：在客户端（Claude/Cursor 等）里停掉
# `uv run python -m seven_deck.mcp_server`，或直接 `pkill -f seven_deck.mcp_server`；
# 不停它，旧连接可能在替换 DB 后继续写 -wal。巡检任务随 Web 进程一起停。

# 2) 找到备份并先校验当前库
ls -lt .data/backups/daily/ | head
uv run python -m seven_deck.db_cli verify   # 只读健康检查；库不存在会 exit=2，不会自动建库

# 3) 恢复（破坏性，必须 --yes）
uv run python -m seven_deck.db_cli restore \
  --from .data/backups/daily/deck-20261204.db --yes

# 4) 复核（命令输出 JSON；不要只看摘要）
uv run python -m seven_deck.db_cli verify
# 成功：{"db":{"ok":true,"version":1,"journal_mode":"wal","integrity":"ok",...}}，exit=0
# 任一项 false：不要起服务，先查 §4

# 5) 起服务
docker compose -f compose.yaml -p seven-deck up -d
curl -fsS http://127.0.0.1:9100/api/health
# {"ok":true,...,"db":{"ok":true,"integrity":"ok"}}；DB 故障会返回 503/ok=false
```

`restore` 内部顺序：校验来源 `integrity_check=ok` 且 `user_version <= 代码版本`
→ 给当前库做 `pre-restore-*.db` 安全备份 → 清 `-wal`/`-shm` → 原子替换 →
重新 `initialize`（默认；`--no-migrate` 可关）。任一步失败原库不动。

### 回到「迁移前」的旧 JSON 版本

```bash
# 1) 停服务
# 2) 如果 legacy JSON 已被归档为 0400，先恢复可写（回滚旧代码才需要）
chmod 0600 .data/users.json .data/bookmarks.json ...   # 或备份目录里的副本

# 3) 用迁移前快照恢复 DB（只回滚 DB；旧 JSON 一直是原样保留的）
uv run python -m seven_deck.db_cli restore --from .data/backups/pre-migrate-v0-v1-....db --yes
```

注意：首次迁移的 v0 基线是空库，旧数据在 `backups/json-*`；`restore` 后重新
initialize 会从当前 `.data/*.json` 再导入一次。若要回到旧代码，把 JSON 副本
放回 `.data/` 并恢复可写即可。

## 3. 恢复演练记录（真实执行）

- 执行人：实现节点（自动回归，**不是** NAS 人工演练）
- 时间：2026-12-05T01:25Z
- 环境：Python 3.15.2 / SQLite 3.54.1 / `TZ=UTC`；
  `DECK_DATA_DIR=/tmp/sd-drill-qKqx4j`（临时目录，未使用真实 `.data`）
- 夹具：1 个唯一管理员 `u_admin`、1 个 bookmark、1 条批注、1 行 audit
- 命令原文与真实输出（节选，均为本次实际 stdout）：

```text
$ uv run python -m seven_deck.db_cli migrate
{
  "version": 1,
  "applied": [1],
  "imported": {
    "summary": {"users": 1, "bookmarks": 1, "annotations_books": 1,
                 "annotations_items": 1, "annotations_owner": "u_admin",
                 "audit": 1, ...}
  },
  "backup": {
    "db": "/tmp/sd-drill-qKqx4j/backups/pre-migrate-v0-v1-20261205T012539Z-3675.db",
    "empty_baseline": true,
    "legacy": {"dir": "/tmp/sd-drill-qKqx4j/backups/json-20261205T012539Z",
               "files": ["users.json", "bookmarks.json", "annotations.json", "writes.log"],
               "count": 4}
  }
}

$ uv run python -m seven_deck.db_cli verify --legacy
{"db": {"ok": true, "version": 1, "journal_mode": "wal", "integrity": "ok"},
 "legacy": {"ok": true, "diffs": {}}}

$ uv run python -m seven_deck.db_cli backup
{"path": "/tmp/sd-drill-qKqx4j/backups/daily/deck-20261205.db",
 "created": true, "pruned": []}

$ # 备份后再写 1 条 bookmark，验证 restore 会回到备份时点
bookmarks_after_backup 2

$ uv run python -m seven_deck.db_cli restore \
    --from /tmp/sd-drill-qKqx4j/backups/daily/deck-20261205.db --yes
{
  "restored": "/tmp/sd-drill-qKqx4j/deck.db",
  "from": "/tmp/sd-drill-qKqx4j/backups/daily/deck-20261205.db",
  "safety_backup": "/tmp/sd-drill-qKqx4j/backups/pre-restore-20261205T012540Z-3697.db",
  "migrated": {"version": 1, "applied": [], "imported": {}, "backup": {}}
}

$ uv run python -m seven_deck.db_cli verify
{"db": {"ok": true, "version": 1, "journal_mode": "wal", "integrity": "ok",
        "counts": {"annotations": 1, "audit": 1, "bookmarks": 1, "users": 1, ...}}}
```

- 注意：这里用 `verify`（无 `--legacy`）做恢复后健康检查。`verify --legacy`
  是「首次迁移刚完成时」的一次性双读对账；迁移后正常新增 bookmark/批注/通知后，
  它会把这些新增算成 diff 并 `exit=2`，不能当日常健康检查（评审 P2-1）。
- 返回结构核对（按实际代码，不按记忆）：`restore` 顶层键为
  `['from', 'migrated', 'restored', 'safety_backup']`；版本在
  `migrated.version`、已应用迁移在 `migrated.applied`。
  **没有** `migrated_version` 这个顶层字段。
- 结论：备份→新增→恢复→复核路径可用；`restore` 生成了安全备份，恢复后
  `bookmarks` 回到备份时点（post-backup 那条按预期丢失），`integrity=ok`。
- 未验证：真实 NAS 上的停机窗口、14 天保留在真实备份目录的轮转、密钥单独离线
  备份的恢复。按需求由人工在 NAS 上执行并补一次记录。

## 4. 常见问题

| 现象 | 处理 |
|---|---|
| `503 storage_unavailable` | DB 文件/目录不可写，或不是 WAL；查 `DECK_DB_PATH` 与磁盘权限 |
| `503 storage_busy` | 长事务/备份占用写锁；等几秒重试，别并发跑迁移 |
| 启动报「代码旧于数据」 | DB `user_version` 高于代码；升级代码，别降级打开 |
| 启动报迁移文件校验和不符 | 已发布的迁移文件被改过；恢复文件或加新迁移，不要改历史 |
| 迁移中途失败 | 事务已回滚、`user_version` 未变；修坏数据/权限后重跑，不要手改 DB |
| 启动报 `legacy_json_imported` 为空但磁盘有 legacy 文件 | 首次建库后旧 JSON 才就绪/被回写；停旧进程，确认数据后用 `uv run python -m seven_deck.db_cli migrate --force-legacy-import` 显式导入；不能直接删标记 |
| 启动报「首次建库时没有 legacy，现在出现 legacy 文件」 | 同上：这是防静默丢数据的显式拒绝。停旧进程、备份 JSON 后，用 `migrate --force-legacy-import` 导入，再跑 `verify --legacy` |
| 启动报 legacy 文件 mtime 晚于导入时间 | 旧进程仍在写 JSON；先停 Web/MCP/巡检，确认回写内容后再迁移 |
| 迁移刚完成时 `verify --legacy` exit=2 | 字段/批注 owner 被改坏；看输出 `diffs` 定位到 users/bookmarks/tokens/annotations 等表，用 `backups/json-*` 对照，不要手改 DB |
| 迁移后日常 `verify --legacy` exit=2 | 正常新增数据也会算 diff；日常/恢复后健康检查请用 `db_cli verify`（无 `--legacy`） |

## 5. 权限与保留

- `deck.db` / `-wal` / `-shm`：0600；`.data/` 与 `backups/`：0700。
- 每日备份 14 份；`pre-migrate-*` 单独保留；legacy JSON 0400 只读至少 30 天。
- 密钥（`session.key`、`vault.key`）单独 0600 离线备份，**不要**打进 DB 备份。
