from __future__ import annotations

import sqlite3
from pathlib import Path

from ..models import AdapterResult, SearchHit, Signal
from ..registry import service_url
from .base import Adapter, SearchError


def _query(db_path: str, sql: str, args: tuple = ()) -> list[tuple] | None:
    """只读打开。库不存在或 schema 不符时返回 None，不抛。"""
    if not Path(db_path).exists():
        return None
    try:
        uri = f"file:{db_path}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=3)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()
    except Exception:
        return None


def _resolve(configured: str, *fallbacks: str) -> str | None:
    """优先用配置路径；本地开发时容器路径不存在，退回 NAS 挂载点。"""
    for candidate in (configured, *fallbacks):
        if candidate and Path(candidate).exists():
            return candidate
    return None


class CalibreAdapter(Adapter):
    """Calibre 没有阅读进度（recon/calibre.md），只出统计信号，不产 ResumeItem。"""

    name = "calibre"

    async def run(self) -> AdapterResult:
        meta_db = _resolve(
            self.st.calibre_metadata_db,
            "/tmp/calibre/metadata.db",
            "/volume2/Books/calibre book/metadata.db",
        )
        app_db = _resolve(
            self.st.calibre_app_db,
            "/tmp/calibre/app.db",
            "/volume5/docker/calibre-web/calibre-web/app.db",
        )

        if meta_db is None:
            return self.down(f"读不到 metadata.db（{self.st.calibre_metadata_db}）")

        total_rows = _query(meta_db, "select count(*) from books")
        if total_rows is None:
            return self.down(f"metadata.db 不可读（{meta_db}）")

        total = total_rows[0][0]
        signals: list[Signal] = []

        isbn_rows = _query(
            meta_db, "select count(distinct book) from identifiers where type='isbn'"
        )
        isbn = isbn_rows[0][0] if isbn_rows else None

        read_rows = _query(app_db, "select count(*) from book_read_link where read_status = 1") if app_db else None
        read = read_rows[0][0] if read_rows else None

        parts = [f"{total} 本电子书"]
        if read is not None:
            parts.append(f"已读 {read}")
        if isbn is not None:
            missing = total - isbn
            parts.append(f"{missing} 本缺 ISBN" if missing > 0 else "书目信息完整")
            if missing > 0:
                signals.append(
                    Signal(
                        svc="Calibre-Web",
                        severity="info",
                        text=f"共 {total} 本，其中 {missing} 本缺 ISBN",
                        evidence="identifiers 表 type='isbn' 计数",
                    )
                )

        if not signals:
            signals.append(
                Signal(svc="Calibre-Web", severity="ok", text=" · ".join(parts), evidence="metadata.db")
            )

        return AdapterResult(name=self.name, ok=True, signals=signals)

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """直接查 metadata.db：这个版本的 `books` 表没有 authors 列，作者在关联表里
        （recon/calibre.md §6）。只读打开，查不到就返回空。"""
        st = self.st
        meta_db = _resolve(
            st.calibre_metadata_db,
            "/tmp/calibre/metadata.db",
            "/volume2/Books/calibre book/metadata.db",
        )
        if meta_db is None:
            return []

        like = f"%{query}%"
        rows = _query(
            meta_db,
            "select distinct b.id, b.title, b.sort from books b "
            "left join books_authors_link l on l.book = b.id "
            "left join authors a on a.id = l.author "
            "where b.title like ? or b.sort like ? or a.name like ? limit ?",
            (like, like, like, limit),
        )
        if rows is None:
            # 查不到 ≠ 库里没有：schema 不对、锁、权限都会走到这里，必须说出来
            raise SearchError(f"Calibre 查询失败（{meta_db}）")
        if not rows:
            return []

        names: dict[int, list[str]] = {}
        ids = tuple(r[0] for r in rows)
        placeholders = ",".join("?" * len(ids))
        for book_id, name in (
            _query(
                meta_db,
                f"select l.book, a.name from books_authors_link l "
                f"join authors a on a.id = l.author where l.book in ({placeholders})",
                ids,
            )
            or []
        ):
            names.setdefault(book_id, []).append(name)

        base = service_url("calibre")
        hits: list[SearchHit] = []
        for book_id, title, sort in rows:
            if not title:
                continue
            author = "、".join(names.get(book_id, []))
            hits.append(
                SearchHit(
                    source="calibre",
                    kind="book",
                    title=title,
                    subtitle=author or (sort or ""),
                    deep_link=f"{base}/book/{book_id}",
                    id=str(book_id),
                )
            )
        return hits
