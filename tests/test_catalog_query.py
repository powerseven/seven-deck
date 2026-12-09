"""家庭媒体查询与输出白名单（decisions/0098）。"""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import datetime, timedelta, timezone

import pytest

from seven_deck import db
from seven_deck.config import settings
from seven_deck.models import CatalogRecord
from seven_deck.repository import media_catalog as repo
from seven_deck.services import media_catalog as svc

# 不能用固定时间：freshness TTL 是 24h，固定 NOW 会在某天之后必红（评审 P2-2）。
NOW = datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(settings, "weknora_url", "")
    monkeypatch.setattr(settings, "weknora_api_key", "")


def seed() -> None:
    rows = [
        CatalogRecord(
            source="emby", source_item_id="m1", kind="movie", title="肖申克的救赎",
            year=1994, deep_link="https://emby.example/web/index.html?appstart=item-m1",
            contributors=({"role": "director", "name": "弗兰克·德拉邦特"},
                          {"role": "actor", "name": "蒂姆·罗宾斯"}),
            genres=("剧情",), tags=("经典",), runtime_sec=8520,
            identifiers={"imdb": "tt0111161"},
        ),
        CatalogRecord(
            source="emby", source_item_id="m2", kind="movie", title="黑客帝国",
            year=1999, genres=("科幻",), tags=("经典",), series_name="矩阵",
            contributors=({"role": "actor", "name": "基努·里维斯"},),
        ),
        CatalogRecord(
            source="calibre", source_item_id="7", kind="book", title="三体",
            year=2008, contributors=({"role": "author", "name": "刘慈欣"},),
        ),
        CatalogRecord(
            source="abs", source_item_id="a1", kind="audiobook", title="沙丘",
            year=1965, contributors=({"role": "narrator", "name": "旁白甲"},),
        ),
    ]
    with db.write_tx() as con:
        for r in rows:
            repo.upsert_record(con, r, NOW)
        for source in ("emby", "calibre", "abs"):
            repo.write_sync_state(con, source, now=NOW, ok=True, counts={})


def test_search_exact_and_keyword():
    seed()
    exact = asyncio.run(svc.search_family_media(query="肖申克的救赎"))
    assert exact["count"] == 1
    assert exact["items"][0]["catalog_id"] == "emby:movie:m1"
    keyword = asyncio.run(svc.search_family_media(query="肖申克"))
    assert keyword["count"] == 1
    assert keyword["items"][0]["matched_by"] in {"keyword", "exact"}


def test_search_structured_filters():
    seed()
    scifi = asyncio.run(svc.search_family_media(kind="movie", genre="科幻"))
    assert [i["title"] for i in scifi["items"]] == ["黑客帝国"]
    by_actor = asyncio.run(svc.search_family_media(contributor="基努", role="actor"))
    assert [i["title"] for i in by_actor["items"]] == ["黑客帝国"]
    by_year = asyncio.run(svc.search_family_media(year_from=1990, year_to=2000))
    assert {i["title"] for i in by_year["items"]} == {"肖申克的救赎", "黑客帝国"}
    by_series = asyncio.run(svc.search_family_media(series="矩阵"))
    assert [i["title"] for i in by_series["items"]] == ["黑客帝国"]


def test_no_result_returns_zero_not_error():
    seed()
    got = asyncio.run(svc.search_family_media(query="完全不存在的片子"))
    assert got["ok"] is True and got["count"] == 0 and got["items"] == []


@pytest.mark.parametrize(
    "kwargs,field",
    [
        ({"kind": "nope"}, "kind"),
        ({"source": "nope"}, "source"),
        ({"limit": 0}, "limit"),
        ({"year_from": 2000, "year_to": 1990}, "year_from"),
        ({}, "query"),
    ],
)
def test_invalid_arguments_are_structured(kwargs, field):
    with pytest.raises(svc.CatalogError) as got:
        asyncio.run(svc.search_family_media(**kwargs))
    assert got.value.code == "invalid_argument"
    assert got.value.envelope()["error"]["field"] == field


def test_get_family_media_whitelist_and_not_found():
    seed()
    got = svc.get_family_media("emby:movie:m1")
    item = got["item"]
    assert item["title"] == "肖申克的救赎"
    assert item["deep_link"].startswith("https://emby.example/")
    assert "source_item_id" not in item
    assert "library_ids_json" not in item
    assert item["visibility"] == "shared"
    with pytest.raises(svc.CatalogError) as missing:
        svc.get_family_media("emby:movie:none")
    assert missing.value.code == "not_found"


def test_internal_deep_link_is_never_returned():
    with db.write_tx() as con:
        repo.upsert_record(
            con,
            CatalogRecord(
                source="emby", source_item_id="m9", kind="movie", title="内网片",
                deep_link="http://192.168.1.5:8096/web/index.html",
                cover_url="http://127.0.0.1/cover.jpg",
            ),
            NOW,
        )
    got = svc.get_family_media("emby:movie:m9")["item"]
    assert got["deep_link"] == ""
    assert got["deep_link_level"] == "none"
    assert got["cover_url"] == ""


def test_invalid_cursor_rejected():
    seed()
    with pytest.raises(svc.CatalogError) as got:
        asyncio.run(svc.search_family_media(query="肖申克", cursor="not-a-cursor"))
    assert got.value.code == "invalid_argument"


def test_semantic_candidate_must_exist_in_catalog(monkeypatch):
    seed()
    from seven_deck.services import media_catalog as mod

    async def fake(query: str, limit: int = 20):
        with db.read_conn() as con:
            item = repo.get_active_item(con, "calibre:book:7")
        return [{"item": item, "score": 0.91}], []

    monkeypatch.setattr(mod, "semantic_candidates", fake)
    got = asyncio.run(svc.search_family_media(query="科幻史诗"))
    assert any(i["catalog_id"] == "calibre:book:7" for i in got["items"])
    assert got["degraded"] == []


def test_semantic_candidate_year_none_excluded_by_year_to(monkeypatch):
    """语义候选的 year=None 不能被 year_to 当 0 放行（P3-2）。"""
    seed()
    with db.write_tx() as con:
        repo.upsert_record(
            con,
            CatalogRecord(
                source="calibre", source_item_id="undated", kind="book",
                title="无年份古籍",
            ),
            NOW,
        )
    from seven_deck.services import media_catalog as mod

    async def fake(query: str, limit: int = 20):
        with db.read_conn() as con:
            dated = repo.get_active_item(con, "emby:movie:m1")
            undated = repo.get_active_item(con, "calibre:book:undated")
        return [{"item": dated, "score": 0.9}, {"item": undated, "score": 0.8}], []

    monkeypatch.setattr(mod, "semantic_candidates", fake)

    # 控制组：没有 year_to 时两条语义候选都在。
    plain = asyncio.run(svc.search_family_media(query="遥远语义星云"))
    plain_ids = [i["catalog_id"] for i in plain["items"]]
    assert "emby:movie:m1" in plain_ids
    assert "calibre:book:undated" in plain_ids

    # year_to 非空时，year=None 必须和 SQL 的 `year<=?` 同口径被排除。
    bounded = asyncio.run(svc.search_family_media(query="遥远语义星云", year_to=2000))
    bounded_ids = [i["catalog_id"] for i in bounded["items"]]
    assert "emby:movie:m1" in bounded_ids
    assert "calibre:book:undated" not in bounded_ids


def test_search_per_source_quota_exempts_exact_hits():
    """合并后每源默认限 max(3, limit//2)，精确命中不受限（P3-3）。"""
    with db.write_tx() as con:
        for i in range(8):
            repo.upsert_record(
                con,
                CatalogRecord(source="emby", source_item_id=f"ex{i}", kind="movie",
                              title="精确标题", year=2000 + i),
                NOW,
            )
        for i in range(10):
            repo.upsert_record(
                con,
                CatalogRecord(source="calibre", source_item_id=f"cq{i}", kind="book",
                              title="其他书", year=2010 + i),
                NOW,
            )
            repo.upsert_record(
                con,
                CatalogRecord(source="abs", source_item_id=f"aq{i}", kind="audiobook",
                              title="其他书", year=2010 + i),
                NOW,
            )
    with db.read_conn() as con:
        hits = [
            {"item": repo.get_active_item(con, f"calibre:book:cq{i}"), "score": 0.7}
            for i in range(10)
        ] + [
            {"item": repo.get_active_item(con, f"abs:audiobook:aq{i}"), "score": 0.6}
            for i in range(10)
        ]
        got = repo.search_items(con, query="精确标题", limit=10, semantic=hits)
    cap = max(3, 10 // 2)
    assert sum(i["matched_by"] == "exact" for i in got) == 8
    counts = Counter(i["source"] for i in got if i["matched_by"] == "semantic")
    assert counts["calibre"] == cap
    assert counts["abs"] == cap


def test_service_search_quota_keeps_mode_and_degraded():
    """服务层的 mode / degraded 语义不因每源配额而失效（P3-3）。"""
    with db.write_tx() as con:
        for source, kind in (("emby", "movie"), ("calibre", "book")):
            for i in range(30):
                repo.upsert_record(
                    con,
                    CatalogRecord(source=source, source_item_id=f"q{i}", kind=kind,
                                  title="配额查询词", year=2000 + i),
                    NOW,
                )
    got = asyncio.run(svc.search_family_media(query="配额查询词", limit=50))
    counts = Counter(i["source"] for i in got["items"])
    assert counts["emby"] == 25 and counts["calibre"] == 25
    assert got["mode"] in {"structured", "keyword", "semantic", "mixed"}
    assert isinstance(got["degraded"], list)


def test_stale_sync_state_is_degraded():
    """超过 24h 的同步状态必须报 stale，而不是被测试时钟掩盖。"""
    seed()
    old = (datetime.now(timezone.utc) - timedelta(days=2)).replace(microsecond=0).isoformat()
    with db.write_tx() as con:
        repo.write_sync_state(con, "emby", now=old, ok=True, counts={})
    got = asyncio.run(svc.search_family_media(query="肖申克"))
    assert any(
        d.get("source") == "emby" and d.get("reason") == "stale"
        for d in got["degraded"]
    )


def test_search_paginates_past_small_candidate_pool():
    """cursor 是 offset 封装：limit=2 时要能翻完 7 条，不能停在候选池上限。"""
    seed()
    rows = [
        CatalogRecord(
            source="emby", source_item_id=f"p{i}", kind="movie",
            title=f"系列片 {i}", year=2000 + i, genres=("翻页测试",),
        )
        for i in range(7)
    ]
    with db.write_tx() as con:
        for row in rows:
            repo.upsert_record(con, row, NOW)
    seen: list[str] = []
    cursor = None
    for _ in range(10):
        page = asyncio.run(svc.search_family_media(
            query="系列片", genre="翻页测试", limit=2, cursor=cursor,
        ))
        seen.extend(item["catalog_id"] for item in page["items"])
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 7
    assert len(set(seen)) == 7
    assert not cursor


def test_search_result_cap_is_visible_at_500():
    """520 条、limit=50：第 10 页必须报 result_cap 且不再给 cursor（P2-2）。"""
    seed()
    rows = [
        CatalogRecord(
            source="emby", source_item_id=f"cap{i}", kind="movie",
            title=f"批量片 {i:03d}", year=2000,
        )
        for i in range(520)
    ]
    with db.write_tx() as con:
        for row in rows:
            repo.upsert_record(con, row, NOW)
    seen: list[str] = []
    cursor = None
    pages = 0
    last = None
    while True:
        last = asyncio.run(svc.search_family_media(
            query="批量片", limit=50, cursor=cursor,
        ))
        pages += 1
        seen.extend(item["catalog_id"] for item in last["items"])
        cursor = last["next_cursor"]
        if not cursor:
            break
    assert pages == 10
    assert len(seen) == 500
    assert len(set(seen)) == 500
    assert any(d.get("reason") == "result_cap" for d in last["degraded"])
    assert cursor == ""
