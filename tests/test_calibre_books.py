"""Calibre 只读书目适配器：搜索/分页/作者/坏库/不写库。"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3

import pytest

from seven_deck.adapters.calibre import (
    BookSourceUnavailable,
    CalibreAdapter,
)
from seven_deck.core.config import settings


def _run(coro):
    return asyncio.run(coro)


def _sha(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_search_by_title_author_and_pagination(calibre_metadata):
    ad = CalibreAdapter(settings)
    hits, total = _run(ad.search_books("三体", 0, 10))
    assert total == 1
    assert [h.book_id for h in hits] == ["44"]
    assert hits[0].title == "三体全集"
    assert hits[0].author == "刘慈欣"
    assert hits[0].has_cover is True

    hits, total = _run(ad.search_books("刘慈欣", 0, 10))
    assert total == 1 and hits[0].book_id == "44"

    first, total = _run(ad.search_books("", 0, 2))
    assert total == 3
    assert len(first) == 2
    rest, _ = _run(ad.search_books("", 2, 2))
    assert len(rest) == 1
    ids = {b.book_id for b in first + rest}
    assert ids == {"44", "45", "46"}


def test_books_by_ids_and_missing_ids(calibre_metadata):
    ad = CalibreAdapter(settings)
    got = _run(ad.books_by_ids(["44", "46", "999"]))
    assert set(got) == {"44", "46"}
    assert got["46"].has_cover is False
    assert _run(ad.books_by_ids([])) == {}


def test_missing_or_broken_db_raises_not_empty(calibre_metadata, monkeypatch, tmp_path):
    ad = CalibreAdapter(settings)
    monkeypatch.setattr(settings, "calibre_metadata_db", str(tmp_path / "nope" / "metadata.db"))
    with pytest.raises(BookSourceUnavailable):
        _run(ad.search_books("", 0, 10))

    broken = tmp_path / "broken.db"
    con = sqlite3.connect(str(broken))
    con.execute("CREATE TABLE unrelated (id INTEGER)")
    con.commit()
    con.close()
    monkeypatch.setattr(settings, "calibre_metadata_db", str(broken))
    with pytest.raises(BookSourceUnavailable):
        _run(ad.search_books("", 0, 10))
    with pytest.raises(BookSourceUnavailable):
        _run(ad.books_by_ids(["44"]))


def test_search_does_not_write_calibre(calibre_metadata):
    before = _sha(calibre_metadata)
    stat_before = calibre_metadata.stat().st_mtime_ns
    ad = CalibreAdapter(settings)
    _run(ad.search_books("三体", 0, 10))
    _run(ad.search_books("", 0, 50))
    _run(ad.books_by_ids(["44", "45"]))
    assert _sha(calibre_metadata) == before
    assert calibre_metadata.stat().st_mtime_ns == stat_before


def test_like_wildcards_are_escaped(calibre_metadata):
    ad = CalibreAdapter(settings)
    hits, total = _run(ad.search_books("%", 0, 10))
    assert total == 0 and hits == []
