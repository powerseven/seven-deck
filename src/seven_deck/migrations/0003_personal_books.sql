-- 0003_personal_books.sql — 个人书架与阅读记录（decisions/0097）
-- 只加表/索引，不改旧列；个人数据只存 deck SQLite，不写 Calibre 容器。
-- 书目标题/作者只做「加入时的快照」，不复制全库；实时元数据来自只读适配器。

CREATE TABLE bookshelf_items (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  book_id TEXT NOT NULL,
  title_snapshot TEXT NOT NULL DEFAULT '',
  author_snapshot TEXT NOT NULL DEFAULT '',
  cover_url_snapshot TEXT NOT NULL DEFAULT '',
  added_at REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, book_id)
);

CREATE INDEX idx_bookshelf_user_added
  ON bookshelf_items(user_id, added_at DESC, book_id DESC);

CREATE TABLE reading_records (
  user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  book_id TEXT NOT NULL,
  progress INTEGER NOT NULL DEFAULT 0
    CHECK (progress >= 0 AND progress <= 100),
  note TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, book_id)
);

CREATE INDEX idx_reading_records_user_updated
  ON reading_records(user_id, updated_at DESC, book_id DESC);
