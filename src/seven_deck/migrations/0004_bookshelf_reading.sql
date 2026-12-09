-- 0004_bookshelf_reading.sql — 个人书架/阅读记录扩展（decisions/0099）
--
-- 只加列/索引/回填；不改 0003 的旧表语义，不删除任何数据。
-- 阅读记录以 catalog_user_shelf 为唯一事实源；catalog_user_notes 仅保留为
-- 家庭 MCP（decisions/0098）的 legacy 兼容表。

ALTER TABLE catalog_user_shelf ADD COLUMN progress_percent INTEGER;
ALTER TABLE catalog_user_shelf ADD COLUMN progress_text TEXT NOT NULL DEFAULT '';
ALTER TABLE catalog_user_shelf ADD COLUMN added_at TEXT NOT NULL DEFAULT '';
ALTER TABLE catalog_user_shelf ADD COLUMN last_read_at TEXT NOT NULL DEFAULT '';

-- 旧行没有 added_at：用最后一次更新时间作为「加入时间」的最近似值。
UPDATE catalog_user_shelf
SET added_at = updated_at
WHERE added_at = '';

-- 旧的在读/读完行没有 last_read_at：用 updated_at 回填；想读行保持空。
UPDATE catalog_user_shelf
SET last_read_at = updated_at
WHERE last_read_at = '' AND status IN ('in_progress', 'finished');

-- 旧 MCP 备注合并到书架行：只填 shelf.note 为空的，不覆盖用户已写的书架备注。
UPDATE catalog_user_shelf
SET note = (
  SELECT n.note FROM catalog_user_notes n
  WHERE n.user_id = catalog_user_shelf.user_id
    AND n.catalog_id = catalog_user_shelf.catalog_id
)
WHERE note = ''
  AND EXISTS (
    SELECT 1 FROM catalog_user_notes n
    WHERE n.user_id = catalog_user_shelf.user_id
      AND n.catalog_id = catalog_user_shelf.catalog_id
      AND n.note <> ''
  );

CREATE INDEX IF NOT EXISTS ix_user_shelf_user_read
  ON catalog_user_shelf(user_id, last_read_at DESC);
