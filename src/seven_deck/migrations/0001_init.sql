-- 0001_init.sql — seven-deck 状态库初始 schema（decisions/0084）
--
-- 只建表/索引，不碰 schema_migrations（由 db.py 引导创建）。
-- 每张表对应原来 `.data/` 下的一个 JSON/日志文件；字段名尽量沿用原 JSON，
-- 少量改名（desc→description、public→is_public、user→user_name）由
-- repository 层做映射，对外 API 形状不变。

CREATE TABLE users (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL COLLATE NOCASE UNIQUE,
  role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
  password_hash TEXT NOT NULL DEFAULT '',
  session_epoch INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL DEFAULT '',
  visibility_json TEXT,
  my_links_json TEXT NOT NULL DEFAULT '[]',
  extra_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE bindings (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  service TEXT NOT NULL,
  remote_id TEXT NOT NULL DEFAULT '',
  username TEXT NOT NULL DEFAULT '',
  secret_enc TEXT NOT NULL DEFAULT '',
  token_user_id TEXT NOT NULL DEFAULT '',
  server_id TEXT NOT NULL DEFAULT '',
  updated TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (user_id, service)
);
CREATE INDEX idx_bindings_service_username ON bindings(service, username);

CREATE TABLE tokens (
  token_id TEXT PRIMARY KEY,
  token_hash TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL DEFAULT 'personal' CHECK (kind IN ('personal', 'publish')),
  user_id TEXT REFERENCES users(id) ON DELETE CASCADE,
  label TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL DEFAULT 0,
  last_used REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_tokens_user_kind ON tokens(user_id, kind);

CREATE TABLE bookmarks (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  id TEXT NOT NULL,
  name TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  builtin INTEGER NOT NULL DEFAULT 0,
  created INTEGER NOT NULL DEFAULT 0,
  updated INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, id)
);
CREATE INDEX idx_bookmarks_user_created ON bookmarks(user_id, created);

CREATE TABLE favorites (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  ref TEXT NOT NULL,
  title TEXT NOT NULL DEFAULT '',
  sub TEXT NOT NULL DEFAULT '',
  image TEXT NOT NULL DEFAULT '',
  position INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, ref)
);
CREATE INDEX idx_favorites_user_position ON favorites(user_id, position);

-- 批注按 (user_id, book_id) 隔离：同一本书，两个用户互不可见（AC-08）。
CREATE TABLE annotations (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  book_id TEXT NOT NULL,
  items_json TEXT NOT NULL DEFAULT '[]',
  updated REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, book_id)
);

CREATE TABLE reminders (
  id TEXT PRIMARY KEY,
  user_name TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '',
  due TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL DEFAULT '',
  fired INTEGER NOT NULL DEFAULT 0,
  fired_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_reminders_fired_due ON reminders(fired, due);

CREATE TABLE pages (
  slug TEXT PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  is_public INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL DEFAULT 0,
  bytes INTEGER NOT NULL DEFAULT 0,
  updated REAL NOT NULL DEFAULT 0
);

CREATE TABLE notifications (
  id TEXT PRIMARY KEY,
  ts TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT '',
  severity TEXT NOT NULL DEFAULT 'info',
  title TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '',
  event_key TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_notifications_ts ON notifications(ts DESC);
CREATE INDEX idx_notifications_created ON notifications(created DESC);

CREATE TABLE notification_reads (
  user_key TEXT PRIMARY KEY,
  last_read_ts TEXT NOT NULL DEFAULT '',
  updated REAL NOT NULL DEFAULT 0
);

CREATE TABLE plays (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL DEFAULT '',
  t REAL NOT NULL DEFAULT 0,
  src TEXT NOT NULL DEFAULT '',
  ref TEXT NOT NULL DEFAULT '',
  ep TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  sub TEXT NOT NULL DEFAULT ''
);
CREATE INDEX idx_plays_t ON plays(t DESC);

CREATE TABLE audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT NOT NULL DEFAULT '',
  tool TEXT NOT NULL DEFAULT '',
  params_json TEXT NOT NULL DEFAULT '{}',
  result_json TEXT NOT NULL DEFAULT '{}',
  "user" TEXT NOT NULL DEFAULT '',
  chain TEXT NOT NULL DEFAULT '',
  step INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_audit_ts_id ON audit(ts DESC, id DESC);
CREATE INDEX idx_audit_chain ON audit(chain, step);

CREATE TABLE jobs (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'pending',
  user_id TEXT,
  payload_json TEXT NOT NULL DEFAULT '{}',
  created REAL NOT NULL DEFAULT 0,
  updated REAL NOT NULL DEFAULT 0
);

CREATE TABLE snapshots (
  src TEXT NOT NULL DEFAULT '',
  ref TEXT NOT NULL DEFAULT '',
  ep TEXT NOT NULL DEFAULT '',
  pos REAL NOT NULL DEFAULT 0,
  dur REAL NOT NULL DEFAULT 0,
  title TEXT NOT NULL DEFAULT '',
  sub TEXT NOT NULL DEFAULT '',
  ts TEXT NOT NULL DEFAULT '',
  t REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (src, ref, ep)
);
CREATE INDEX idx_snapshots_t ON snapshots(t DESC);

CREATE TABLE pending_confirms (
  token TEXT PRIMARY KEY,
  user_name TEXT NOT NULL DEFAULT '',
  binding_json TEXT NOT NULL DEFAULT '{}',
  steps_json TEXT NOT NULL DEFAULT '[]',
  summary TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL DEFAULT 0,
  expires_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_pending_expires ON pending_confirms(expires_at);

CREATE TABLE handoff_jti (
  jti TEXT PRIMARY KEY,
  seen_at REAL NOT NULL DEFAULT 0,
  expires_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_handoff_expires ON handoff_jti(expires_at);

CREATE TABLE chat_messages (
  user_key TEXT NOT NULL,
  seq INTEGER NOT NULL,
  role TEXT NOT NULL DEFAULT '',
  content TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (user_key, seq)
);

CREATE TABLE summaries (
  url_key TEXT PRIMARY KEY,
  summary TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  fetched_at REAL NOT NULL DEFAULT 0
);

CREATE TABLE runtime_state (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL DEFAULT '{}',
  updated REAL NOT NULL DEFAULT 0
);

CREATE TABLE probe_cache (
  key TEXT PRIMARY KEY,
  up INTEGER NOT NULL DEFAULT 0,
  checked_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX idx_probe_checked ON probe_cache(checked_at);

CREATE TABLE meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL DEFAULT ''
);
