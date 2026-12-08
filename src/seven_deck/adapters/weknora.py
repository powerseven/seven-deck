"""WeKnora 的代登录与验会话。

实测（recon，拨号 + 前端 chunk）：
- 登录是 ``POST /api/v1/auth/login``，请求体 ``{email, password}``；
- 哑凭据回 401 ``{"success":false,"message":"Invalid email or password","memberships":null}``；
- 成功回 ``{success:true, token:"<jwt>", refresh_token, user}``
  （前端登录视窗按 ``b.user && b.token`` 收下，用户名其实是邮箱）；
- 前端存 ``localStorage["weknora_token"]``（刷新令牌在 ``weknora_refresh_token``）。
"""

from __future__ import annotations

from typing import Any

import httpx

from .base import AuthError, WriteError, make_client

LOGIN_PATH = "/api/v1/auth/login"


async def authenticate(st: object, username: str, password: str) -> dict[str, Any]:
    """代登录 WeKnora（登录名是邮箱），返回它的令牌与刷新令牌。"""
    url = getattr(st, "weknora_url", "")
    if not url:
        raise WriteError("未配置 WEKNORA_URL")
    try:
        async with make_client(st) as client:
            resp = await client.post(f"{url}{LOGIN_PATH}", json={"email": username, "password": password})
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 WeKnora：{type(exc).__name__}: {exc}") from exc
    if resp.status_code in (400, 401):
        # 400 是字段校验（登录名必须是邮箱）；401 是真凭据错了
        if resp.status_code == 400:
            raise AuthError("WeKnora 的登录名必须是**邮箱**，请填邮箱再试")
        raise AuthError("WeKnora 的邮箱或密码不对（登录名填邮箱）")
    if resp.status_code != 200:
        raise WriteError(f"WeKnora 登录返回 HTTP {resp.status_code}")
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise WriteError("WeKnora 登录响应不是 JSON") from exc
    if not data.get("success", True):
        raise AuthError(f"WeKnora 拒绝了这次登录：{data.get('message') or '登录失败'}")
    token = (data.get("token") or "").removeprefix("Bearer ").strip()
    if not token:
        raise WriteError("WeKnora 登录响应里没有令牌")
    refresh = data.get("refresh_token") or ""
    user = data.get("user") or {}
    return {"token": token, "user_id": user.get("id") or username, "server_id": "", "refresh": refresh}


async def check_token(st: object, token: str, user_id: str = "") -> bool:
    """这份 JWT 还认不认：带它读一次自己（refreshFromAuthMe 走的同一条路）。"""
    url = getattr(st, "weknora_url", "")
    if not (url and token):
        return False
    try:
        async with make_client(st) as client:
            resp = await client.get(
                f"{url}/api/v1/auth/me",
                headers={"Authorization": f"Bearer {token}"},
            )
    except Exception:  # noqa: BLE001 - 抖动按「未知」处理
        return True
    return resp.status_code == 200


# ── 知识库客户端（Phase 3 跨库语义搜，decisions/0020）──────────────────────
# 实测（recon/weknora.md，2026-10）：API key 走 X-API-Key 头；
# 建库必须显式带 embedding_model_id（否则文档解析卡在
# EMBEDDING_PROVIDER_FAIL「model ID cannot be empty」）；
# 跨库语义检索是 POST /api/v1/knowledge-search，body 里必须给
# knowledge_base_ids，回包只有 knowledge_id + score + content 没有 title，
# 所以下面多带一个 docs_by_ids 兜回来。

DECK_KB_NAME = "deck-library"
DECK_REF_PREFIX = "deck-item::"


def _api_headers(st: object) -> dict[str, str]:
    key = getattr(st, "weknora_api_key", "")
    if not key:
        raise WriteError("未配置 WEKNORA_API_KEY（到 WeKnora 后台建一个 API Key 填进 .env）")
    return {"X-API-Key": key}


def _base(st: object) -> str:
    url = getattr(st, "weknora_url", "")
    if not url:
        raise WriteError("未配置 WEKNORA_URL")
    return url


async def list_models(st: object) -> list[dict[str, str]]:
    """模型配置列表，统一成 {id, name, type}。"""
    async with make_client(st) as client:
        resp = await client.get(f"{_base(st)}/api/v1/models", headers=_api_headers(st))
    resp.raise_for_status()
    return [
        {
            "id": m.get("id") or "",
            "name": m.get("name") or "",
            "type": (m.get("type") or m.get("model_type") or "").capitalize(),
        }
        for m in (resp.json().get("data") or [])
        if isinstance(m, dict) and m.get("id")
    ]


async def pick_embedding_model_info(st: object) -> dict[str, str]:
    """挑嵌入模型，返回 `{id, name}`；优先 bge-m3，否则第一个 Embedding。

    建库必须显式带 embedding_model_id（实测缺了文档解析必挂）。同时保留
    name 供 apply 报告记录“实际用了哪个模型”（评审 P3-1）。
    """
    embeddings = [m for m in await list_models(st) if m["type"].lower() == "embedding"]
    for model in embeddings:
        name = model["name"].casefold()
        if "bge-m3" in name or "bge_m3" in name:
            return {"id": model["id"], "name": model["name"]}
    if embeddings:
        return {"id": embeddings[0]["id"], "name": embeddings[0]["name"]}
    raise WriteError("WeKnora 里没有配置嵌入模型，先到 WeKnora 设置里加一个")


async def pick_embedding_model(st: object) -> str:
    """兼容旧调用：只返回嵌入模型 id。"""
    return (await pick_embedding_model_info(st))["id"]


async def embedding_model_name(st: object, model_id: str) -> str:
    """按 id 反查模型名；失败只返回空串，不影响同步（报告字段是尽力而为）。"""
    if not model_id:
        return ""
    try:
        for model in await list_models(st):
            if model["id"] == model_id:
                return model["name"]
    except Exception:  # noqa: BLE001 - 名称只用于报告，不阻塞写库
        return ""
    return ""


async def list_knowledge_bases(st: object) -> list[dict[str, str]]:
    """知识库列表，统一成 {id, name, embedding_model_id}。"""
    async with make_client(st) as client:
        resp = await client.get(f"{_base(st)}/api/v1/knowledge-bases", headers=_api_headers(st))
    resp.raise_for_status()
    return [
        {
            "id": kb.get("id") or "",
            "name": kb.get("name") or "",
            "embedding_model_id": kb.get("embedding_model_id") or "",
        }
        for kb in (resp.json().get("data") or [])
        if isinstance(kb, dict) and kb.get("id")
    ]


async def ensure_deck_kb(st: object) -> dict[str, str]:
    """确保 deck 的知识库存在。没有就建（这是同步 apply 的一部分，唯一出口）。"""
    for kb in await list_knowledge_bases(st):
        if kb["name"] == DECK_KB_NAME:
            return kb
    model = await pick_embedding_model_info(st)
    model_id = model["id"]
    async with make_client(st) as client:
        resp = await client.post(
            f"{_base(st)}/api/v1/knowledge-bases",
            headers=_api_headers(st),
            json={"name": DECK_KB_NAME, "description": "七小站 的三库条目索引（emby/abs/calibre）",
                  "embedding_model_id": model_id},
        )
    if resp.status_code not in (200, 201):
        raise WriteError(f"WeKnora 建知识库返回 HTTP {resp.status_code}")
    data = resp.json().get("data") or {}
    kb_id = data.get("id") or ""
    if not kb_id:
        raise WriteError("WeKnora 建知识库回包里没有 id")
    return {
        "id": kb_id, "name": DECK_KB_NAME,
        "embedding_model_id": model_id, "embedding_model": model["name"],
    }


async def kb_documents(st: object, kb_id: str) -> list[dict[str, str]]:
    """某个库下的**全部**文档列表，统一成 {id, title, parse_status, content}。

    实测列表接口一页默认只回 20 条（meta.total 是全量数），必须按
    page/page_size 翻到底——同步的对账拿半截清单会把已存在的文档再建一遍。
    manual 型文档的正文在 metadata.content 里，同步 diff 靠它比对。

    分页期间做 fail-closed 自检（评审 P2-3）：出现重复 id、翻页无进展、
    或最终条数少于服务端声明的 total 都直接抛错，让上层走 read_error，
    绝不把半截清单当成“全量”去 create/delete。
    """
    out: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    total: int | None = None
    pages = 1000
    async with make_client(st) as client:
        page, size = 1, 200  # 2276 条库 → 12 页；页越大来回越少
        for _ in range(pages):
            resp = await client.get(
                f"{_base(st)}/api/v1/knowledge-bases/{kb_id}/knowledge",
                headers=_api_headers(st),
                params={"page": page, "page_size": size},
            )
            resp.raise_for_status()
            payload = resp.json()
            rows = payload.get("data") or []
            if not isinstance(rows, list):
                rows = []
            for d in rows:
                if not isinstance(d, dict) or not d.get("id"):
                    continue
                kid = str(d["id"])
                if kid in seen_ids:
                    raise WriteError(
                        f"WeKnora 文档列表翻页重复 id={kid[:40]}；拒绝把半截清单当全量"
                    )
                seen_ids.add(kid)
                meta = d.get("metadata") or {}
                out.append(
                    {
                        "id": kid,
                        "title": d.get("title") or "",
                        "parse_status": d.get("parse_status") or "",
                        "content": meta.get("content") if isinstance(meta, dict) else None,
                    }
                )
            meta = payload.get("meta") or {}
            raw_total = meta.get("total")
            if isinstance(raw_total, int) and raw_total >= 0:
                total = raw_total
            elif isinstance(raw_total, str) and raw_total.isdigit():
                total = int(raw_total)
            eff = meta.get("page_size") or size
            try:
                eff = max(1, int(eff))
            except (TypeError, ValueError):
                eff = size
            # total 只有正数才是可靠终点；0/缺失时按空页/短页继续翻，
            # 否则 recon 记录的 `TotalRecordCount=0` 会只读第一页就收工。
            if total is not None and total > 0 and len(out) >= total:
                break
            if not rows:
                break
            if total is None and len(rows) < eff:
                break
            page += 1
        else:
            raise WriteError(f"WEKNORA 文档列表翻页超过 {pages} 页，拒绝继续")
    if total is not None and total > 0 and len(out) < total:
        raise WriteError(
            f"WeKnora 文档列表只拿到 {len(out)}/{total} 条，拒绝按半截清单对账"
        )
    return out


def doc_title(source: str, item_id: str, title: str) -> str:
    """文档标题三段式：`deck-item::来源::id::显示名`。

    检索命中回包没有 title（recon/weknora.md），deck 靠 id 反查文档拿回
    标题与人眼的名字；显示名放标题里也让嵌入多一层语义。
    """
    return f"{DECK_REF_PREFIX}{source}::{item_id}::{title}"


def doc_content(title: str, overview: str, facts: list[str]) -> str:
    """给 WeKnora 吃的文档正文：第一行是显示标题，简介与标签随后。"""
    lines = [title]
    if overview:
        lines.append(overview.strip())
    if facts:
        lines.append("、".join(f for f in facts if f))
    return "\n".join(lines)


def parse_ref_title(full: str) -> tuple[str, str, str]:
    """把三段式标题拆回 (source, item_id, display_title)。不像我们格式的返回空。"""
    if not full.startswith(DECK_REF_PREFIX):
        return "", "", ""
    parts = full[len(DECK_REF_PREFIX):].split("::", 2)
    if len(parts) != 3 or not parts[0] or not parts[1]:
        return "", "", ""
    return parts[0], parts[1], parts[2]


async def create_manual_doc(st: object, kb_id: str, title: str, content: str) -> str:
    """建一篇 manual 文档（status=publish 才进索引，draft 不搜不到）。"""
    async with make_client(st) as client:
        resp = await client.post(
            f"{_base(st)}/api/v1/knowledge-bases/{kb_id}/knowledge/manual",
            headers=_api_headers(st),
            json={"title": title, "content": content, "status": "publish"},
        )
    if resp.status_code != 200:
        raise WriteError(f"WeKnora 建文档返回 HTTP {resp.status_code}")
    data = resp.json().get("data") or {}
    kid = data.get("id") or ""
    if not kid:
        raise WriteError("WeKnora 建文档回包里没有 id")
    return kid


async def update_manual_doc(st: object, kid: str, title: str, content: str) -> None:
    """改一篇 manual 文档。"""
    async with make_client(st) as client:
        resp = await client.put(
            f"{_base(st)}/api/v1/knowledge/manual/{kid}",
            headers=_api_headers(st),
            json={"title": title, "content": content, "status": "publish"},
        )
    if resp.status_code != 200:
        raise WriteError(f"WeKnora 更新文档返回 HTTP {resp.status_code}")


async def delete_doc(st: object, kid: str) -> None:
    """删一篇文档。只用于 deck 自己知识库里的陈旧条目（decisions/0020）。"""
    async with make_client(st) as client:
        resp = await client.delete(f"{_base(st)}/api/v1/knowledge/{kid}", headers=_api_headers(st))
    if resp.status_code != 200:
        raise WriteError(f"WeKnora 删文档返回 HTTP {resp.status_code}")


async def semantic_search(st: object, query: str, limit: int, kb_ids: list[str]) -> list[dict[str, Any]]:
    """单库混合检索，统一成 [{knowledge_id, score, title}]。

    走 `POST /knowledge-bases/{id}/hybrid-search`（body 字段 `query_text`）：
    实测它比跨库 knowledge-search 快一个数量级（1.2s vs 6–18s），命中里
    自带 `knowledge_title`（多数情况不用再反查 docs_by_ids）。
    分数量级（实测）：关键词精确 ≈1.0，概念命中聚在 0.65–0.86，
    杂音 <0.62，下面 0.60 卡掉尾巴；top-N 自己按分排（服务端回全量候选）。
    服务端开着 rerank 会再 +3.5s，快路不开——质量不满意再议。
    """
    if not (kb_ids):
        raise WriteError("语义检索要 knowledge_base_ids，先同步一次建 deck-library 库")
    # 检索耗时随库大小有抖动（实测 1–6s），8s 默认超时会把慢查询掐死
    async with make_client(st, timeout=httpx.Timeout(25.0, connect=4.0)) as client:
        resp = await client.post(
            f"{_base(st)}/api/v1/knowledge-bases/{kb_ids[0]}/hybrid-search",
            headers=_api_headers(st),
            json={"query_text": query},
        )
    if resp.status_code != 200:
        raise WriteError(f"WeKnora 混合检索返回 HTTP {resp.status_code}")
    data = resp.json().get("data") or []
    out = []
    for hit in data:
        if not (isinstance(hit, dict) and hit.get("knowledge_id")):
            continue
        score = float(hit.get("score") or 0.0)
        if score < 0.60:
            continue
        out.append(
            {
                "knowledge_id": hit["knowledge_id"],
                "score": score,
                "title": hit.get("knowledge_title") or "",
            }
        )
    out.sort(key=lambda h: -h["score"])
    return out[: max(1, int(limit))]


async def docs_by_ids(st: object, ids: list[str]) -> list[dict[str, str]]:
    """按 id 批量取文档（解析成 {id, title, knowledge_base_id}）。

    实测：ids 要**重复参数**（`?ids=a&ids=b`），逗号拼一个会静默回 0 条——
    已在真机上踩过（recon/weknora.md）。
    """
    if not ids:
        return []
    async with make_client(st) as client:
        resp = await client.get(
            f"{_base(st)}/api/v1/knowledge/batch", headers=_api_headers(st), params={"ids": list(ids)}
        )
    if resp.status_code != 200:
        raise WriteError(f"WeKnora 文档批量读取返回 HTTP {resp.status_code}")
    out = []
    for d in resp.json().get("data") or []:
        if not (isinstance(d, dict) and d.get("id")):
            continue
        meta = d.get("metadata") if isinstance(d.get("metadata"), dict) else {}
        out.append({
            "id": d.get("id") or "",
            "title": d.get("title") or "",
            "knowledge_base_id": d.get("knowledge_base_id") or "",
            # 列表接口若没回正文，同步复查可用 batch 补；batch 也不回时为 None。
            "content": meta.get("content"),
        })
    return out
