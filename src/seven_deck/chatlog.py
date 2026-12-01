"""对话记忆（decisions/0033）：每人一份短的问答历史，追问能接上。

只做「最近几轮」，不做长期画像：
- 存 `.data/chat.json`，按人分桶，每人最多 40 条、每轮答案截断到 400 字；
- 只有走 LLM 的那条路会把历史拼进上下文；规则层照旧看单句；
- 换人不串台；说「新话题」就清掉。
"""

from __future__ import annotations

import json
from typing import Any

from .audit import data_dir

#: 每人保留多少条（用户 + 助手各算一条）≈ 最近 20 轮
MAX_ROWS = 40
#: 每条正文上限：记忆是给上下文用的，不需要整篇
MAX_CHARS = 400
#: 拼进模型上下文时最多带几轮
CONTEXT_TURNS = 8


def _path():
    return data_dir() / "chat.json"


def _load() -> dict[str, Any]:
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 文件坏了当没有，别影响提问
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(data: dict[str, Any]) -> None:
    tmp = _path().with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_path())


def _key(user: str) -> str:
    return (user or "").strip() or "anon"


def append(user: str, role: str, content: str) -> None:
    text = (content or "").strip()
    if not text:
        return
    data = _load()
    rows = data.get(_key(user))
    rows = rows if isinstance(rows, list) else []
    rows.append({"role": role, "content": text[:MAX_CHARS]})
    data[_key(user)] = rows[-MAX_ROWS:]
    _save(data)


def recent(user: str, limit: int = CONTEXT_TURNS) -> list[dict[str, str]]:
    """取最近若干条，返回 OpenAI messages 形状（只含 role/content）。"""
    rows = _load().get(_key(user))
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows[-(limit * 2):]:
        if isinstance(row, dict) and row.get("role") in ("user", "assistant"):
            out.append({"role": row["role"], "content": str(row.get("content") or "")})
    return out


def clear(user: str) -> bool:
    data = _load()
    if _key(user) not in data:
        return False
    data.pop(_key(user), None)
    _save(data)
    return True
