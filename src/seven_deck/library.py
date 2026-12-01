"""三库条目 → WeKnora 索引的编排层（decisions/0020）。

规矩沿用 0008 的写工具四件套：

1. **先预览再执行**：`sync_index(apply=False)` 只报「现在 → 会变成什么样」，
   不动 WeKnora 一个字节；
2. **写绝对值**：目标状态就是「三库清单展开成的文档集合」，重复执行结果一样
   （在的更新、缺的建、多出的删）；
3. **写完复查、留痕**：apply 后重新列一遍文档核对数量，审计进 `.data/writes.log`。

删除只发生在 deck 自己的名字前缀（`deck-item::`）文档里，其他知识库永远不碰。
"""

from __future__ import annotations

import asyncio
from typing import Any

from . import audit
from .adapters.abs import AbsAdapter
from .adapters.base import WriteError
from .adapters.calibre import CalibreAdapter
from .adapters.emby import EmbyAdapter
from .adapters import weknora
from .config import settings

SOURCES = {
    "emby": EmbyAdapter,
    "abs": AbsAdapter,
    "calibre": CalibreAdapter,
}

# 三库与「点什么打开」的映射，给搜索结果补 deep_link 用
KIND_OF = {"emby": "video", "abs": "audio", "calibre": "book"}

# 一次并发建/改文档的宽度。340 条 × 串行 ≈ 40s，并发 5 → 10s 内。
_CONCURRENCY = 5


async def collect_items() -> tuple[list[dict], list[dict[str, str]]]:
    """三库清单拉一遍。某个库挂了只进 errors，其余照常（硬规则 3）。"""
    wanted = [(name, mod(settings)) for name, mod in SOURCES.items()]
    raw = await asyncio.gather(
        *(ad.list_items() for _, ad in wanted), return_exceptions=True
    )
    items: list[dict] = []
    errors: list[dict[str, str]] = []
    for (name, _), got in zip(wanted, raw):
        if isinstance(got, Exception):
            errors.append({"source": name, "error": f"{type(got).__name__}: {got}"})
            continue
        for it in got:
            it["source"] = name
            items.append(it)
    return items, errors


def build_docs(items: list[dict]) -> list[dict[str, str]]:
    """条目 → {ref_title, content}。ref_title 是三段式（适配器里定义）。"""
    docs = []
    for it in items:
        title = str(it.get("title") or "").strip()
        if not title or not it.get("id"):
            continue
        facts: list[str] = []
        if it.get("year"):
            facts.append(str(it["year"]))
        facts.extend(it.get("genres") or [])
        if it.get("subtitle"):
            facts.append(str(it["subtitle"]))
        docs.append(
            {
                "ref_title": weknora.doc_title(it["source"], str(it["id"]), title),
                "content": weknora.doc_content(title, str(it.get("overview") or ""), facts),
                "source": it["source"],
                "id": str(it["id"]),
            }
        )
    return docs


def _diff(desired: list[dict[str, str]], current: list[dict[str, str]]) -> dict[str, list]:
    """按三段式标题对账：缺的建、有的更新（正文变才动手）、陈旧的删。"""
    cur_by_title = {c["title"]: c for c in current}
    des_by_title = {d["ref_title"]: d for d in desired}
    creates = [d for d in desired if d["ref_title"] not in cur_by_title]
    updates = []
    for d in desired:
        cur = cur_by_title.get(d["ref_title"])
        if cur is None:
            continue
        # manual 文档把正文原样存档（实测 metadata.content）——两边都有正文且不同才更新；
        # 缺正文（非我们建的文档、或接口没回）当未知，不动它
        if cur.get("content") and cur["content"] != d["content"]:
            updates.append(d)
    deletes = [
        c
        for c in current
        if c["title"].startswith(weknora.DECK_REF_PREFIX) and c["title"] not in des_by_title
    ]
    return {"creates": creates, "updates": updates, "deletes": deletes}


async def sync_index(apply: bool = False, actor: str = "") -> dict[str, Any]:
    """把三库清单同步进 WeKnora 的 deck-library 知识库。

    apply=False 只回预览（含 per-source 错误与计数）；
    apply=True 才真的建/改/删，完成后重列核对，留一条审计。
    """
    items, src_errors = await collect_items()
    if not items:
        raise WriteError("三个库一个条目都拿不到，先看简报是不是整体降级了")

    docs = build_docs(items)

    if not apply:
        # 预览阶段：库里现在有几篇 deck 文档（不建库、不写）
        current: list[dict] = []
        kb_note = ""
        try:
            for k in await weknora.list_knowledge_bases(settings):
                if k["name"] == weknora.DECK_KB_NAME:
                    current = await weknora.kb_documents(settings, k["id"])
                    if not k["embedding_model_id"]:
                        kb_note = "现有库没配嵌入模型，apply 时会整库重建"
                    break
            else:
                kb_note = "知识库 deck-library 不存在，apply 时会先创建"
        except Exception as exc:  # noqa: BLE001
            kb_note = f"读现状失败：{type(exc).__name__}: {exc}"
        plan = _diff(docs, current)
        return {
            "ok": True,
            "applied": False,
            "tool": "sync_library_index",
            "before": {"knowledge_base": weknora.DECK_KB_NAME, "docs_total": len(current)},
            "after": {
                "knowledge_base": weknora.DECK_KB_NAME,
                "docs_total": len(docs),
                "creates": len(plan["creates"]),
                "updates": len(plan["updates"]),
                "deletes": len(plan["deletes"]),
            },
            "note": "这次只是预览，什么都没改。确认后加 apply=true 再调一次。" + (f"（{kb_note}）" if kb_note else ""),
            "source_errors": src_errors,
        }

    # ── apply ──
    kb = await weknora.ensure_deck_kb(settings)
    current = await weknora.kb_documents(settings, kb["id"])
    plan = _diff(docs, current)
    kid_of = {c["title"]: c["id"] for c in current}
    sem = asyncio.Semaphore(_CONCURRENCY)

    async def _run(kind: str, fn, *args) -> dict[str, Any]:
        async with sem:
            await fn(*args)
            return {"op": kind}

    tasks = [
        _run("create", weknora.create_manual_doc, settings, kb["id"], d["ref_title"], d["content"])
        for d in plan["creates"]
    ]
    tasks += [
        _run("update", weknora.update_manual_doc, settings, kid_of[d["ref_title"]], d["ref_title"], d["content"])
        for d in plan["updates"]
        if d["ref_title"] in kid_of
    ]
    del_ids = [kid_of[d["title"]] for d in plan["deletes"] if d["title"] in kid_of]
    tasks += [_run("delete", weknora.delete_doc, settings, i) for i in del_ids]

    results = await asyncio.gather(*tasks, return_exceptions=True)
    failures = [r for r in results if isinstance(r, Exception)]

    # 复查：重列一遍文档，核对条数与陈旧清理
    current = await weknora.kb_documents(settings, kb["id"])
    stale_left = sum(1 for c in current if c["title"].startswith(weknora.DECK_REF_PREFIX) and c["title"] not in {d["ref_title"] for d in docs})
    verified = not failures and stale_left == 0 and len(current) >= len(docs)

    out = {
        "ok": bool(verified),
        "applied": True,
        "tool": "sync_library_index",
        "knowledge_base": weknora.DECK_KB_NAME,
        "counts": {
            "docs_in_library": len(docs),
            "created": len(plan["creates"]),
            "updated": len(plan["updates"]),
            "deleted": len(del_ids),
            "docs_in_weknora_now": len(current),
            "stale_left": stale_left,
        },
        "verified": verified,
        "source_errors": src_errors,
    }
    if failures:
        out["failures"] = [f"{type(f).__name__}: {f}" for f in failures[:5]]
    audit.record(
        "sync_library_index",
        {
            "apply": True,
            "kb": weknora.DECK_KB_NAME,
            "creates": len(plan["creates"]),
            "updates": len(plan["updates"]),
            "deletes": len(del_ids),
        },
        {"ok": out["ok"], "verified": verified},
        user=actor,
    )
    return out
