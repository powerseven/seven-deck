# 0087 · 巡检告警：磁盘剩余百分比与备份状态文件

日期：2026-12-05 状态：已实施
前置：[0026](0026-notifications.md)（巡检、事件仓、铃铛）

## 背景

现有巡检只有磁盘绝对阈值（`WATCH_FREE_GB`）和 qBittorrent 事实；qB 拉不到时整段磁盘检查
被跳过，且没有备份失败的观测。需求要求“磁盘剩余 <10%、备份失败”进铃铛。

## 决定

1. `disk_torrent_events(state, evs, facts, free_gb, *, usage=None, free_percent=None)`
   保持旧位置参数与旧行为；`usage` 为 `shutil.disk_usage()` 结果，`free_percent` 为剩余
   空间百分比阈值。`free < free_gb*GB` **或** `free_percent < 阈值` 任一成立只发一条
   `disk_low`，都恢复才发 `disk_ok`；沿用边沿触发与 6 小时冷却。
2. 百分比检查用 `WATCH_DISK_PATH`（默认 `DECK_DATA_DIR`）独立计算，**qB 拉取失败也执行**；
   单条检查失败只少一条，不影响其他巡检。
3. 备份状态契约：外部任务原子写 `BACKUP_STATUS_FILE`（默认
   `data_dir()/backup_status.json`）：
   `{"last_run_at": ISO-8601 带时区, "ok": bool, "error": str|None}`。
   - `ok=false` → `backup_failed`，`key=backup:failed`，正文为脱敏后 error（≤160 字）；
   - 成功但超过 `BACKUP_MAX_AGE_HOURS`（默认 36）→ `backup_failed`，`key=backup:stale`；
   - 之前失败、现在成功且未过期 → `backup_ok`；
   - 文件不存在 → 不发事件，ready 为 `unknown`；
   - 文件损坏/字段非法 → `backup_failed`，ready 为 degraded。
4. `health.read_backup_status()` 是 watcher 与 ready 的唯一读取器，两处判定一致。

## 备选与否决

- **在 deck 内实现备份任务**：超出需求、会碰真实数据；只读外部状态文件。
- **只用 qB 的 `free_space` 算百分比**：它只有空闲字节、没有总容量；必须指定本地路径。
- **qB 失败就跳过磁盘检查**：正好把“磁盘快满”漏掉；百分比检查独立。
- **文件不存在也报警**：会把“没配备份”误报成“备份失败”；用 `unknown` 表达。
- **百分比与 GB 阈值各发一条**：同一件事刷两条；合并为一条并说明原因。

## 影响与限制

`notifications.json` 事件结构不变，新增 `backup_failed/backup_ok` kind。
**仓库没有备份生产者**：本轮只交付读取契约 + 单测 fixture；端到端“备份失败→铃铛”
需运维把备份脚本接到该文件，报告中明确标注未接入。
