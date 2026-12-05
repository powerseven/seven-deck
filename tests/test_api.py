from fastapi.testclient import TestClient

from seven_deck.brief import build_brief, display
from seven_deck.main import app
from seven_deck.models import AdapterResult, ResumeItem, Signal
from seven_deck.snapshot import pick_latest

client = TestClient(app)


def test_health_ok():
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_health_is_liveness_only():
    resp = client.get("/api/health")
    assert resp.json() == {"ok": True}
    assert resp.headers["cache-control"] == "no-store"


def test_index_served():
    resp = client.get("/")
    assert resp.status_code == 200
    assert "七小站" in resp.text


def test_brief_degrades_without_500():
    """A4：一个源挂了，简报仍成立，只是把它列进 degraded。"""
    results = [
        AdapterResult(name="emby", ok=True, signals=[Signal("Emby", "ok", "库正常")]),
        AdapterResult(name="abs", ok=False, error="401 Unauthorized"),
    ]
    brief = build_brief(results, [])
    assert "Audiobookshelf" in [d["svc"] for d in brief["degraded"]]
    assert brief["headline"] == "1 / 2 个数据源在线"
    assert "连不上" in brief["lead"]


def test_brief_items_capped_and_sorted():
    results = [
        AdapterResult(
            name="x",
            ok=True,
            signals=[Signal("a", "ok", f"ok{i}") for i in range(6)]
            + [Signal("b", "warn", "warned")],
        )
    ]
    brief = build_brief(results, [])
    assert len(brief["items"]) == 5
    assert brief["items"][0]["severity"] == "warn"


def test_pick_latest_one_per_category():
    """修订后：每类只出一条，不再交错铺满。"""
    emby = AdapterResult(
        name="emby",
        ok=True,
        in_progress=2,
        items=[
            ResumeItem("emby", "video", "v0", progress=0.3),
            ResumeItem("emby", "video", "v1", progress=0.5),
            ResumeItem("emby", "audio", "m0", progress=None),
        ],
    )
    abs_ = AdapterResult(
        name="abs",
        ok=True,
        in_progress=6,
        items=[
            ResumeItem("abs", "audio", "a0", progress=0.4),
            ResumeItem("abs", "audio", "a1", progress=0.6),
        ],
    )
    picked = pick_latest([emby, abs_])
    titles = [p.title for p in picked]

    assert titles == ["v0", "m0", "a0"], "每类只取第一条（即最近的一条）"
    assert len(picked) == 3


def test_pick_latest_survives_missing_source():
    assert pick_latest([AdapterResult(name="emby", ok=False, error="boom")]) == []


def test_in_progress_counted_by_adapter_not_cards():
    """简报里的「N 个停在半途」必须来自适配器上报的真实总数，而不是卡片数。"""
    results = [
        AdapterResult(name="emby", ok=True, in_progress=24),
        AdapterResult(name="abs", ok=True, in_progress=6),
    ]
    total = sum(r.in_progress for r in results)
    brief = build_brief(results, [], total)
    assert brief["lead"].startswith("30 个内容停在半途")


def test_display_name_mapping():
    assert display("abs") == "Audiobookshelf"
    assert display("unknown") == "unknown"
