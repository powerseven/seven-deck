-- 0003_media_catalog.sql — 家庭媒体目录 + 个人层 + 家庭 MCP 令牌（decisions/0098）
--
-- 家庭层（catalog_*）全家共享，只读；个人层（catalog_user_* / favorites）按
-- user_id 隔离，永不进入 WeKnora。只加表/索引，不改 0001/0002 的旧表语义。

CREATE TABLE catalog_items (
  catalog_id TEXT PRIMARY KEY,
  source TEXT NOT NULL CHECK (source IN ('emby','abs','calibre')),
  source_item_id TEXT NOT NULL,
  source_server_id TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL CHECK (kind IN (
    'movie','series','episode','book','audiobook','course',
    'podcast','podcast_episode','music_album','music_track'
  )),
  title TEXT NOT NULL,
  title_norm TEXT NOT NULL,
  original_title TEXT NOT NULL DEFAULT '',
  sort_title TEXT NOT NULL DEFAULT '',
  subtitle TEXT NOT NULL DEFAULT '',
  year INTEGER,
  release_date TEXT,
  overview TEXT NOT NULL DEFAULT '',
  series_name TEXT NOT NULL DEFAULT '',
  series_sequence TEXT NOT NULL DEFAULT '',
  rating_json TEXT NOT NULL DEFAULT '{}',
  runtime_sec INTEGER,
  language TEXT NOT NULL DEFAULT '',
  region TEXT NOT NULL DEFAULT '',
  publisher TEXT NOT NULL DEFAULT '',
  identifiers_json TEXT NOT NULL DEFAULT '{}',
  cover_url TEXT NOT NULL DEFAULT '',
  deep_link TEXT NOT NULL DEFAULT '',
  deep_link_level TEXT NOT NULL DEFAULT 'item'
    CHECK (deep_link_level IN ('item','show','none')),
  deep_link_note TEXT NOT NULL DEFAULT '',
  parent_source_item_id TEXT NOT NULL DEFAULT '',
  parent_catalog_id TEXT NOT NULL DEFAULT '',
  library_ids_json TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'active'
    CHECK (status IN ('active','missing','deleted')),
  source_rev TEXT NOT NULL DEFAULT '',
  metadata_hash TEXT NOT NULL,
  indexed_hash TEXT NOT NULL DEFAULT '',
  index_status TEXT NOT NULL DEFAULT ''
    CHECK (index_status IN ('','pending','processing','completed','failed')),
  indexed_at TEXT NOT NULL DEFAULT '',
  synced_at TEXT NOT NULL,
  missing_at TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX ux_catalog_source_item ON catalog_items(source, source_item_id);
CREATE INDEX ix_catalog_source_kind ON catalog_items(source, kind, status);
CREATE INDEX ix_catalog_title_norm ON catalog_items(title_norm);
CREATE INDEX ix_catalog_year ON catalog_items(year);
CREATE INDEX ix_catalog_status ON catalog_items(status);
CREATE INDEX ix_catalog_index_pending ON catalog_items(index_status, indexed_hash);

CREATE TABLE catalog_contributors (
  catalog_id TEXT NOT NULL REFERENCES catalog_items(catalog_id) ON DELETE CASCADE ON UPDATE CASCADE,
  role TEXT NOT NULL CHECK (role IN (
    'actor','director','author','narrator','artist','composer','writer','producer'
  )),
  name TEXT NOT NULL,
  name_norm TEXT NOT NULL,
  source_person_id TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (catalog_id, role, name)
);
CREATE INDEX ix_catalog_contributor_name ON catalog_contributors(name_norm, role);
CREATE INDEX ix_catalog_contributor_catalog ON catalog_contributors(catalog_id);

CREATE TABLE catalog_tags (
  catalog_id TEXT NOT NULL REFERENCES catalog_items(catalog_id) ON DELETE CASCADE ON UPDATE CASCADE,
  tag_kind TEXT NOT NULL CHECK (tag_kind IN ('genre','tag')),
  value TEXT NOT NULL,
  value_norm TEXT NOT NULL,
  PRIMARY KEY (catalog_id, tag_kind, value)
);
CREATE INDEX ix_catalog_tag_value ON catalog_tags(value_norm, tag_kind);
CREATE INDEX ix_catalog_tag_catalog ON catalog_tags(catalog_id);

CREATE TABLE catalog_aliases (
  catalog_id TEXT NOT NULL REFERENCES catalog_items(catalog_id) ON DELETE CASCADE ON UPDATE CASCADE,
  alias TEXT NOT NULL,
  alias_norm TEXT NOT NULL,
  PRIMARY KEY (catalog_id, alias)
);
CREATE INDEX ix_catalog_alias_norm ON catalog_aliases(alias_norm);

CREATE VIRTUAL TABLE catalog_fts USING fts5(
  catalog_id UNINDEXED,
  title,
  aliases,
  contributors,
  tags,
  series,
  overview,
  tokenize='trigram'
);

CREATE TABLE catalog_sync_state (
  source TEXT PRIMARY KEY CHECK (source IN ('emby','abs','calibre')),
  cursor TEXT NOT NULL DEFAULT '',
  last_run_at TEXT NOT NULL DEFAULT '',
  last_ok_at TEXT NOT NULL DEFAULT '',
  last_full_at TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  last_counts_json TEXT NOT NULL DEFAULT '{}',
  updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE catalog_user_shelf (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  catalog_id TEXT NOT NULL REFERENCES catalog_items(catalog_id) ON DELETE CASCADE ON UPDATE CASCADE,
  status TEXT NOT NULL CHECK (status IN ('wishlist','in_progress','finished','none')),
  note TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (user_id, catalog_id)
);
CREATE INDEX ix_user_shelf_user_status ON catalog_user_shelf(user_id, status, updated_at DESC);

CREATE TABLE catalog_user_notes (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  catalog_id TEXT NOT NULL REFERENCES catalog_items(catalog_id) ON DELETE CASCADE ON UPDATE CASCADE,
  note TEXT NOT NULL DEFAULT '',
  updated_at TEXT NOT NULL,
  PRIMARY KEY (user_id, catalog_id)
);

CREATE TABLE family_mcp_tokens (
  token_id TEXT PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  label TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL DEFAULT 0,
  last_used REAL NOT NULL DEFAULT 0,
  revoked_at REAL,
  revoked_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX ix_family_token_user ON family_mcp_tokens(user_id, created DESC);
