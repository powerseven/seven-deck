"""三库条目 → WeKnora 索引的编排层（decisions/0020）。

规矩沿用 0008 的写工具四件套：

1. **先预览再执行**：`sync_index(apply=False)` 只报「现在 → 会变成什么样」，
   不动 WeKnora 一个字节；
2. **写绝对值**：目标状态就是「三库清单展开成的文档集合」，重复执行结果一样
   （在的更新、缺的建、多出的删）；
3. **写完复查、留痕**：apply 后重新列一遍文档核对数量，审计进状态库 audit 表（0084）。

删除只发生在 deck 自己的名字前缀（`deck-item::`）文档里，其他知识库永远不碰。
"""

from __future__ import annotations

import asyncio
from typing import Any

from . import audit
from .adapters.abs import AbsAdapter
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
    """旧 `/mcp` 的同步入口：委托 `services.media_sync`（唯一写者）。

    保留旧工具名/返回形状给管理员 `/mcp`，但不再有第二套 diff/写逻辑。
    预览仍是只读；apply 写 SQLite + WeKnora，并留一条 audit。
    """
    from .services import media_sync

    # 旧 `/mcp` 的契约是「在的更新、缺的建、多出的删」；Calibre 默认走增量
    # 游标时会永远看不到删除。这个入口必须强制全量，改由 media_sync 唯一执行
    # 对账（评审 P2-2）。默认 catalog_sync 的每日全量由
    # CATALOG_CALIBRE_FULL_HOURS 负责。
    report = await media_sync.run(apply=apply, source="all", full=True)
    index = report.get("index") or {}
    catalog = report.get("catalog") or {}
    desired = int(catalog.get("created", 0)) + int(catalog.get("updated", 0)) + int(
        catalog.get("unchanged", 0)
    )
    source_errors = report.get("source_errors") or []
    read_error = index.get("read_error") or {}
    if not apply:
        current_docs = int(index.get("current_docs", 0))
        creates = int(index.get("creates", 0))
        deletes = int(index.get("deletes", 0))
        return {
            "ok": not read_error and not source_errors,
            "applied": False,
            "tool": "sync_library_index",
            "before": {
                "knowledge_base": weknora.DECK_KB_NAME,
                "docs_total": current_docs,
            },
            "after": {
                "knowledge_base": weknora.DECK_KB_NAME,
                # 用 WeKnora 实际文档数推算，不再拿“本次计划涉及的条目数”
                # 冒充全库总数（评审 P2-2）。但预览没有 apply，写入/解析失败
                # 时这个数字会与真实结果不同，必须显式标注“推算”。
                "docs_total": max(0, current_docs + creates - deletes),
                "docs_total_estimated": True,
                "creates": creates,
                "updates": int(index.get("updates", 0)),
                "deletes": deletes,
            },
            "degraded": {
                **({"index_read_error": read_error} if read_error else {}),
                **({"source_errors": source_errors} if source_errors else {}),
            },
            "note": "这次只是预览，什么都没改。确认后加 apply=true 再调一次。"
            "after.docs_total 是预览推算值（docs_total_estimated=true），"
            "不是 apply 后的实测；apply 结果看 counts.docs_in_library。"
            + (f"（索引读取失败：{read_error}）" if read_error else ""),
            "source_errors": source_errors,
        }

    # 解析 pending 时文档还不能语义搜，别把 apply 报成完全成功。
    verified = (
        bool(index.get("verified"))
        and not source_errors
        and int(index.get("pending") or 0) == 0
    )
    out = {
        "ok": verified,
        "applied": True,
        "tool": "sync_library_index",
        "knowledge_base": weknora.DECK_KB_NAME,
        "counts": {
            # docs_in_library 是 WeKnora 现在真实存在的文档数；docs_expected
            # 才是本次 Catalog 目标条目数（评审 P2-2）。
            "docs_in_library": int(index.get("docs_now", 0)),
            "docs_expected": desired,
            "created": int(index.get("creates", 0)),
            "updated": int(index.get("updates", 0)),
            "deleted": int(index.get("deletes", 0)),
            "docs_in_weknora_now": int(index.get("docs_now", 0)),
            "stale_left": int(index.get("stale_left", 0)),
        },
        "verified": verified,
        "source_errors": source_errors,
        "index_pending": int(index.get("pending", 0)),
    }
    if index.get("failures"):
        out["failures"] = list(index["failures"])
    audit.record(
        "sync_library_index",
        {
            "apply": True,
            "kb": weknora.DECK_KB_NAME,
            "creates": out["counts"]["created"],
            "updates": out["counts"]["updated"],
            "deletes": out["counts"]["deleted"],
        },
        {"ok": out["ok"], "verified": verified},
        user=actor,
    )
    return out
