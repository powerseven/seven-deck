from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import ROOT


def data_dir() -> Path:
    """写日志和临时数据的地方。

    默认是仓库目录下的 `.data/`：容器里 `/app` 就是 stack 目录，所以日志会留在 NAS 上。
    """
    raw = os.getenv("DECK_DATA_DIR", "").strip()
    d = Path(raw) if raw else ROOT / ".data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def record(
    tool: str,
    params: dict[str, Any],
    result: dict[str, Any],
    user: str = "",
    chain: str = "",
    step: int = 0,
) -> str:
    """把一次写操作记到 `.data/writes.log`，一行一条 JSON。

    写操作必须留痕：谁（哪个工具）、改了什么、改完是什么样子。
    多用户后再加上「页面上的哪个人」发起的（decisions/0011）。
    """
    line = {
        "ts": datetime.now().astimezone().isoformat(timespec="seconds"),
        "tool": tool,
        "params": params,
        "result": result,
    }
    if user:
        line["user"] = user
    if chain:
        # 任务链（decisions/0027）：同一条链的每一步共用 chain，step 是第几步
        line["chain"] = chain
        line["step"] = step
    path = data_dir() / "writes.log"
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
    return str(path)


def tail(limit: int = 20) -> list[dict[str, Any]]:
    """读最近几条写记录（给工具用：agent 可以问「刚才改了什么」）。"""
    path = data_dir() / "writes.log"
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows[-limit:]
