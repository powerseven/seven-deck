"""生成一个最小 Calibre `metadata.db`，只用于测试/真实起服验证。

不连生产库、不读 NAS：调用方给一个临时路径，脚本建表并塞几本书。
列名按 `spec/recon/calibre.md` 的实测 schema；只包含书架需要的
books / authors / books_authors_link（以及 data / identifiers 供其它测试）。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

DEFAULT_BOOKS = [
    (44, "三体全集", "三体全集", "刘慈欣", 1),
    (45, "系统之美", "系统之美", "德内拉·梅多斯", 1),
    (46, "没有封面的书", "没有封面的书", "测试作者", 0),
]


def build_metadata_db(path: str | Path, books=DEFAULT_BOOKS) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        p.unlink()
    con = sqlite3.connect(str(p))
    try:
        con.executescript(
            """
            CREATE TABLE books (
              id INTEGER PRIMARY KEY,
              title TEXT,
              sort TEXT,
              has_cover INTEGER DEFAULT 0
            );
            CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE books_authors_link (
              id INTEGER PRIMARY KEY, book INTEGER, author INTEGER
            );
            CREATE TABLE data (
              id INTEGER PRIMARY KEY, book INTEGER, format TEXT, name TEXT
            );
            CREATE TABLE identifiers (
              id INTEGER PRIMARY KEY, book INTEGER, type TEXT, val TEXT
            );
            """
        )
        author_ids: dict[str, int] = {}
        for book_id, title, sort, author, has_cover in books:
            con.execute(
                "INSERT INTO books(id, title, sort, has_cover) VALUES(?,?,?,?)",
                (book_id, title, sort, has_cover),
            )
            if author not in author_ids:
                aid = len(author_ids) + 1
                author_ids[author] = aid
                con.execute("INSERT INTO authors(id, name) VALUES(?,?)", (aid, author))
            con.execute(
                "INSERT INTO books_authors_link(book, author) VALUES(?,?)",
                (book_id, author_ids[author]),
            )
            con.execute(
                "INSERT INTO data(book, format, name) VALUES(?,?,?)",
                (book_id, "EPUB", f"{book_id}"),
            )
        con.commit()
    finally:
        con.close()
    return p


if __name__ == "__main__":  # pragma: no cover - 手工/起服工具
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "metadata.db"
    print(build_metadata_db(target))
