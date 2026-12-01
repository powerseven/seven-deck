"""阅读页的划线与批注，落在 NAS 上（decisions/0070）。

为什么单开一份、不写进 Calibre 的库：

- `metadata.db` 是 calibre 自己的 schema，`calibredb` 会做完整性检查、
  升级时会改写结构 —— 往里塞自定义表迟早被冲掉或报错；
- Calibre-Web 的 `app.db` 同理，且 deck 里是**只读挂载**；
- 所以按仓库既有惯例（`bookmarks.py`）用一份 JSON：`.data/annotations.json`，
  `{ 书号: [ {id, cfi, text, note, type, color, index, created, updated} ] }`，
  原子写、0600。

谁可以读写：只放行**带有效 Calibre-Web 会话**的请求（见 main.py 的 `_calibre_ok`），
这样 annotation 跟书一样，是「登录了书库的人」才看得到。
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

from .audit import data_dir

_FILE = data_dir() / "annotations.json"

MAX_PER_BOOK = 500
MAX_TEXT = 2000
MAX_NOTE = 2000
TYPES = ("highlight", "underline")


class AnnotationError(ValueError):
    """条目字段不合法。"""


# ── 存盘 ────────────────────────────────────────────────────────────────

def _load() -> dict[str, list[dict[str, Any]]]:
    if not _FILE.exists():
        return {}
    try:
        raw = json.loads(_FILE.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return raw if isinstance(raw, dict) else {}


def _save(data: dict[str, list[dict[str, Any]]]) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_FILE)
    try:
        os.chmod(_FILE, 0o600)
    except OSError:  # noqa: BLE001 - 某些挂载点改不了就别挡道
        pass


# ── 校验 ────────────────────────────────────────────────────────────────

def _clean_book(book_id: str) -> str:
    b = (book_id or "").strip()
    if not b.isdigit() or len(b) > 12:
        raise AnnotationError("书号不合法")
    return b


def _clean_item(raw: Any, now: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise AnnotationError("条目必须是对象")
    cfi = str(raw.get("cfi") or "").strip()
    if not cfi or len(cfi) > 400:
        raise AnnotationError("缺少定位（cfi）")
    kind = str(raw.get("type") or "highlight")
    if kind not in TYPES:
        kind = "highlight"
    text = str(raw.get("text") or "")[:MAX_TEXT]
    note = str(raw.get("note") or "")[:MAX_NOTE]
    color = str(raw.get("color") or "#ffd84d")[:16]
    try:
        index = int(raw.get("index") or 0)
    except (TypeError, ValueError):
        index = 0
    ann_id = str(raw.get("id") or "").strip()[:32] or f"a{now}"
    try:
        created = int(raw.get("created") or now)
    except (TypeError, ValueError):
        created = now
    return {
        "id": ann_id, "cfi": cfi, "text": text, "note": note,
        "type": kind, "color": color, "index": index,
        "created": created, "updated": now,
    }


# ── 对外 ────────────────────────────────────────────────────────────────

def list_for(book_id: str) -> list[dict[str, Any]]:
    return _load().get(_clean_book(book_id), [])


def replace(book_id: str, items: list[Any]) -> list[dict[str, Any]]:
    """整本覆盖。重复执行结果一样（幂等），前端只管发当前全集。"""
    book = _clean_book(book_id)
    if not isinstance(items, list):
        raise AnnotationError("items 必须是数组")
    if len(items) > MAX_PER_BOOK:
        raise AnnotationError(f"一本书最多 {MAX_PER_BOOK} 条")
    now = int(time.time())
    cleaned, seen = [], set()
    for raw in items:
        item = _clean_item(raw, now)
        if item["id"] in seen:
            continue
        seen.add(item["id"])
        cleaned.append(item)
    data = _load()
    if cleaned:
        data[book] = cleaned
    else:
        data.pop(book, None)
    _save(data)
    return cleaned


def stats() -> dict[str, int]:
    """给首页/健康检查用：多少本书有划线、总条数。"""
    data = _load()
    return {"books": len(data), "items": sum(len(v) for v in data.values())}
