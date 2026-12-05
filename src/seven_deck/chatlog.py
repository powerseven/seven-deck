"""对话记忆（decisions/0033）：每人一份短的问答历史，追问能接上。

只做「最近几轮」，不做长期画像：
- 存 `.data/chat.json`，按人分桶，每人最多 40 条、每轮答案截断到 400 字；
- 只有走 LLM 的那条路会把历史拼进上下文；规则层照旧看单句；
- 换人不串台；说「新话题」就清掉。
"""

from __future__ import annotations

from typing import Any

from .repository import activity as act_repo

#: 每人保留多少条（用户 + 助手各算一条）≈ 最近 20 轮
MAX_ROWS = 40
#: 每条正文上限：记忆是给上下文用的，不需要整篇
MAX_CHARS = 400
#: 拼进模型上下文时最多带几轮
CONTEXT_TURNS = 8


def _load() -> dict[str, Any]:
    """兼容旧调用：从 SQLite 读全部对话记忆。"""
    return act_repo.chat_all()


def _save(data: dict[str, Any]) -> None:
    """兼容旧调用：整表同步到 SQLite。"""
    act_repo.chat_sync(data if isinstance(data, dict) else {}, limit=MAX_ROWS)


def _key(user: str) -> str:
    return (user or "").strip() or "anon"


def append(user: str, role: str, content: str) -> None:
    text = (content or "").strip()
    if not text:
        return
    act_repo.chat_append(_key(user), role, text[:MAX_CHARS], limit=MAX_ROWS)


def recent(user: str, limit: int = CONTEXT_TURNS) -> list[dict[str, str]]:
    """取最近若干条，返回 OpenAI messages 形状（只含 role/content）。"""
    return act_repo.chat_recent(_key(user), turns=limit)


def clear(user: str) -> bool:
    return act_repo.chat_clear(_key(user))
