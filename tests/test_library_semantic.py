# -*- coding: utf-8 -*-
"""Phase 3 语义搜（decisions/0020）：WeKnora 封装的形状 + 同步 diff + 搜索回落。

实测样本来自 2026-10-23 对 weknora.tinyseven.cc 的真实拨号
（建库缺 embedding_model_id 会卡 EMBEDDING_PROVIDER_FAIL；
search 回命中没有 title 只有 knowledge_id+score）。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from seven_deck.models import SearchHit
from seven_deck.search import search_all, search_semantic

ST = SimpleNamespace(
    weknora_url="http://weknora-test", weknora_api_key="sk-test",
    emby_public="https://emby.test", abs_public="https://abs.test",
    calibre_public="https://book.test", emby_url="http://emby.test", emby_key="k",
)


def patch_make_client(monkeypatch, mod, handler):
    monkeypatch.setattr(mod, "make_client", lambda st, **kw: httpx.AsyncClient(transport=httpx.MockTransport(handler)))


# ── 封装形状 ────────────────────────────────────────────────────────────

def test_ensure_deck_kb_creates_with_embedding_model(monkeypatch):
    from seven_deck.adapters import weknora as mod

    created = []

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/v1/models":
            return httpx.Response(200, json={"data": [
                {"id": "rer1", "name": "rr", "type": "Rerank"},
                {"id": "emb1", "name": "bge-m3", "type": "Embedding"},
            ]})
        if p == "/api/v1/knowledge-bases" and request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "kb9", "name": "别的库", "embedding_model_id": "e"}]})
        if p == "/api/v1/knowledge-bases" and request.method == "POST":
            created.append(json.loads(request.read().decode()))
            return httpx.Response(201, json={"data": {"id": "deckkb", "name": "deck-library"}})
        return httpx.Response(404, text="no")

    patch_make_client(monkeypatch, mod, handler)
    kb = asyncio.run(mod.ensure_deck_kb(ST))
    assert kb["id"] == "deckkb"
    assert created[0]["embedding_model_id"] == "emb1"  # 实测：缺这个文档解析必失败


def test_ensure_deck_kb_reuses_existing(monkeypatch):
    from seven_deck.adapters import weknora as mod

    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/knowledge-bases" and request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "dk", "name": "deck-library", "embedding_model_id": "e"}]})
        posts.append(1)
        return httpx.Response(404)

    patch_make_client(monkeypatch, mod, handler)
    kb = asyncio.run(mod.ensure_deck_kb(ST))
    assert kb["id"] == "dk"
    assert not posts  # 已存在就不建


def test_semantic_search_hybrid_shape(monkeypatch):
    """semantic_search 走单库 hybrid-search 快路：query_text 字段、带 knowledge_title、
    0.60 卡尾巴、按分排序取前 limit（实测 2026-10-23：1.2s 回 50 候选）。"""
    from seven_deck.adapters import weknora as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/v1/knowledge-bases/dk/hybrid-search" and request.method == "POST":
            body = json.loads(request.read().decode())
            assert "query_text" in body  # 实测：这个端点的字段名（跨库版才叫 query）
            assert request.headers.get("X-API-Key") == "sk-test"
            return httpx.Response(200, json={"data": [
                {"knowledge_id": "k1", "score": "0.9999", "knowledge_title": "deck-item::emby::42::黑客帝国"},
                {"knowledge_id": "k2", "score": "0.726", "knowledge_title": "deck-item::emby::7::银翼杀手"},
                {"knowledge_id": "k3", "score": "0.55", "knowledge_title": "deck-item::calibre::9::杂音"},  # 卡掉
                {"knowledge_id": "k4", "score": "0.88", "knowledge_title": ""},
            ], "success": True})
        # k4 标题缺失才反查
        if p == "/api/v1/knowledge/batch":
            got = list(request.url.params.get_list("ids"))
            assert got == ["k4"], got
            return httpx.Response(200, json={"data": [
                {"id": "k4", "title": "deck-item::abs::88::沙丘有声书", "knowledge_base_id": "dk"},
            ]})
        return httpx.Response(404, text="no")

    patch_make_client(monkeypatch, mod, handler)
    hits = asyncio.run(mod.semantic_search(ST, "赛博朋克科幻片", 5, ["dk"]))
    assert [h["knowledge_id"] for h in hits] == ["k1", "k4", "k2"]  # 按分排，杂音被卡
    assert hits[0]["title"] == "deck-item::emby::42::黑客帝国"  # 自带标题，不用反查
    assert len(hits) == 3 and hits[0]["score"] > 0.9


def test_kb_documents_paginates_to_the_end(monkeypatch):
    """实测：列表接口一页默认 20 条——不翻页就会把 2276 条当成 20 条，
    幂等判断烂掉、重跑建出几千条重复（线上真踩过）。"""
    from seven_deck.adapters import weknora as mod

    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        calls.append(params)
        page = int(params.get("page", "1"))
        size = int(params.get("page_size", "20"))
        # 模拟服务端把页大小钉在 20（total=25 → 两页），验证真的会翻页
        eff = min(size, 20)
        rows = [{"id": f"k{i}", "title": f"t{i}", "parse_status": "completed", "metadata": {"content": "c"}}
                for i in range(min(eff, 25 - (page - 1) * eff))]
        return httpx.Response(200, json={"data": rows, "meta": {"total": 25, "page": page, "page_size": eff}})

    patch_make_client(monkeypatch, mod, handler)
    docs = asyncio.run(mod.kb_documents(ST, "dk"))
    assert len(docs) == 25  # 两页拼到底，不是 20
    assert [dict(c).get("page") for c in calls] == ["1", "2"]


# ── 同步 diff ───────────────────────────────────────────────────────────

def test_diff_creates_updates_deletes():
    from seven_deck.adapters import weknora as mod
    from seven_deck.library import _diff

    t1 = mod.doc_title("emby", "42", "黑客帝国")
    t2 = mod.doc_title("calibre", "7", "三体")
    t3 = mod.doc_title("emby", "999", "已从库里删掉的")
    docs = [{"ref_title": t1, "content": "黑客帝国\n科幻", "source": "emby", "id": "42"},
            {"ref_title": t2, "content": "三体", "source": "calibre", "id": "7"}]
    current = [
        # t1 内容变了 → 更新
        {"id": "k1", "title": t1, "parse_status": "completed", "content": "黑客帝国\n旧简介"},
        # t2 一模一样 → 不动
        {"id": "k2", "title": t2, "parse_status": "completed", "content": "三体"},
        # t3 是我们的旧文档且清单里没有 → 删
        {"id": "k3", "title": t3, "parse_status": "completed", "content": "x"},
        # 别人的文档永远不碰
        {"id": "k4", "title": "生技配电手册", "parse_status": "completed", "content": "y"},
    ]
    plan = _diff(docs, current)
    assert [c["ref_title"] for c in plan["creates"]] == []  # t1/t2 都在
    assert [u["ref_title"] for u in plan["updates"]] == [t1]
    assert [d["id"] for d in plan["deletes"]] == ["k3"]  # k4 安全无恙


def test_sync_preview_and_apply(monkeypatch):
    """预览不改库；apply 走 建/删 并复查；留痕。"""
    import seven_deck.library as lib
    from seven_deck.adapters import weknora as mod

    head = {"kbs": [], "docs": {}, "deleted": []}

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/v1/models":
            return httpx.Response(200, json={"data": [{"id": "emb1", "name": "m", "type": "Embedding"}]})
        if p == "/api/v1/knowledge-bases":
            if request.method == "GET":
                return httpx.Response(200, json={"data": head["kbs"]})
            if request.method == "POST":
                kb = {"id": "dk", "name": "deck-library", "embedding_model_id": "emb1"}
                head["kbs"].append(kb)
                return httpx.Response(201, json={"data": kb})
        if p == "/api/v1/knowledge-bases/dk/knowledge" and request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": v, "title": t, "parse_status": "completed",
                                                       "metadata": {"content": c}} for t, (v, c) in head["docs"].items()]})
        if p.startswith(f"/api/v1/knowledge-bases/dk/knowledge/manual"):
            body = json.loads(request.read().decode())
            kid = f"kid-{len(head['docs']) + 1}"
            head["docs"][body["title"]] = (kid, body["content"])
            return httpx.Response(200, json={"data": {"id": kid}})
        if p.startswith("/api/v1/knowledge/manual/"):
            body = json.loads(request.read().decode())
            kid = p.rsplit("/", 1)[-1]
            for t, (v, c) in head["docs"].items():
                if v == kid:
                    head["docs"][t] = (v, body["content"])
            return httpx.Response(200, json={"data": {"id": kid}})
        if p.startswith("/api/v1/knowledge/") and request.method == "DELETE":
            kid = p.rsplit("/", 1)[-1]
            head["deleted"].append(kid)
            head["docs"] = {t: vc for t, vc in head["docs"].items() if vc[0] != kid}
            return httpx.Response(200, json={"success": True})
        if p.startswith("/api/v1/knowledge/batch"):
            return httpx.Response(200, json={"data": [
                {"id": v, "title": t, "knowledge_base_id": "dk"} for t, (v, c) in head["docs"].items()
            ]})
        return httpx.Response(404, text="no")

    patch_make_client(monkeypatch, mod, handler)
    items = [
        {"source": "emby", "id": "42", "title": "黑客帝国", "overview": "科幻", "year": 1999,
         "genres": ["科幻"], "subtitle": "电影"},
    ]

    async def fake_collect():
        return items, []

    monkeypatch.setattr(lib, "settings", ST)
    monkeypatch.setattr(lib, "collect_items", fake_collect)

    preview = asyncio.run(lib.sync_index(apply=False))
    assert preview["applied"] is False
    assert preview["before"]["knowledge_base"] == "deck-library"
    assert preview["after"]["creates"] == 1
    assert not head["kbs"]  # 预览连库都不建

    result = asyncio.run(lib.sync_index(apply=True))
    assert result["ok"] is True and result["verified"] is True
    assert result["counts"]["created"] == 1 and result["counts"]["docs_in_weknora_now"] == 1
    # 幂等：再跑一遍什么都不动
    again = asyncio.run(lib.sync_index(apply=True))
    assert again["ok"] is True
    assert again["counts"]["created"] == 0 and again["counts"]["updated"] == 0 and again["counts"]["deleted"] == 0


# ── 搜索模式与回落 ─────────────────────────────────────────────────────

def test_search_semantic_maps_hits_and_links(monkeypatch):
    from seven_deck.adapters import weknora as mod

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.path
        if p == "/api/v1/knowledge-bases":
            return httpx.Response(200, json={"data": [{"id": "dk", "name": "deck-library", "embedding_model_id": "e"}]})
        if p == "/api/v1/knowledge-bases/dk/hybrid-search":
            return httpx.Response(200, json={"data": [
                {"knowledge_id": "k1", "score": "0.8", "knowledge_title": "deck-item::abs::88::沙丘"}]})
        return httpx.Response(404)

    patch_make_client(monkeypatch, mod, handler)
    monkeypatch.setattr("seven_deck.search.settings", ST)
    hits, note = asyncio.run(search_semantic("科幻有声书", 5))
    assert not note, note
    assert len(hits) == 1
    assert hits[0].source == "abs" and hits[0].kind == "audio"
    assert hits[0].deep_link == "https://abs.test/audiobookshelf/item/88"


def test_search_all_semantic_hit_skips_rule(monkeypatch):
    """auto 模式语义命中时不再跑字面搜。"""
    import seven_deck.search as sm

    async def fake_sem(query, limit):
        return [SearchHit(source="emby", kind="video", title="黑客帝国", id="42",
                          deep_link="https://emby.test/web/index.html?appstart=item-42_k")], ""

    monkeypatch.setattr(sm, "search_semantic", fake_sem)
    out = asyncio.run(sm.search_all("赛博朋克电影", mode="auto"))
    assert out["mode"] == "semantic" and out["count"] == 1
    assert out["hits"][0]["deep_link"].endswith("appstart=item-42_k")  # 链接由语义层拼好，规则层不再碰


def test_search_all_falls_back_to_rule_with_note(monkeypatch):
    import seven_deck.search as sm

    async def fake_sem(query, limit):
        return [], "语义索引还没建：先调 sync_library_index（apply=true）"

    monkeypatch.setattr(sm, "search_semantic", fake_sem)

    class SEmby:
        def __init__(self, st):
            pass

        async def search(self, q, limit=10):
            return [SearchHit(source="emby", kind="video", title="黑客帝国", id="1")]

    monkeypatch.setattr(sm, "SEARCHABLE", {"emby": SEmby})  # 不让别的库真的打网络
    out = asyncio.run(sm.search_all("黑客帝国", mode="auto"))
    assert out["mode"] == "rule"
    assert "语义" in out.get("mode_note", "")
    assert out["count"] == 1
