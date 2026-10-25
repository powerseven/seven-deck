"""Dockge 栈目录直读直写（decisions/0046）。

不走 Dockge 的 socket.io 协议（那要新依赖+账号凭据），走地面路线：
Dockge 的栈就是 `stacks/<名字>/compose.yaml`——deck 把这个目录挂进来：

- **读**：扫目录列出每份栈的 compose 服务与镜像，回答「现在跑什么/有什么」；
- **写**：只允许**新建**栈目录并落 compose.yaml。已有目录一律拒绝
  （AI 永远改不了/删不了别人的栈）；启动不碰——dockge 面板一刷就
  看得见新栈，用户在面板里点「启动」才算真跑起来，那一步就是
  天生的二次确认。

不做的事：不做删除、不做改名、不动已有 compose、不自己拉容器
（deck 容器里没有 docker，也不该有）。
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

import yaml

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")


def stacks_dir() -> Path:
    d = Path(os.getenv("DOCKGE_STACKS_DIR", "/nasstacks"))
    return d


def _env_of(svc: dict[str, Any]) -> list[str]:
    raw = svc.get("environment") or {}
    if isinstance(raw, dict):
        return [f"{k}={v}" for k, v in raw.items()][:6]
    return [str(x) for x in raw][:6]


def list_stacks() -> dict[str, Any]:
    """列出 stacks 目录下所有栈（读，一次目录扫描的事）。"""
    root = stacks_dir()
    out: list[dict[str, Any]] = []
    if root.is_dir():
        for d in sorted(root.iterdir()):
            names = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")
            cf = next((d / n for n in names if (d / n).exists()), None)
            if cf is None:
                continue
            services: list[dict[str, Any]] = []
            try:
                doc = yaml.safe_load(cf.read_text(encoding="utf-8")) or {}
                for sname, svc in (doc.get("services") or {}).items():
                    if not isinstance(svc, dict):
                        continue
                    services.append({
                        "name": str(sname),
                        "image": str(svc.get("image") or ""),
                        "ports": [str(p) for p in (svc.get("ports") or [])][:6],
                        "env": _env_of(svc),
                    })
            except Exception as exc:  # noqa: BLE001 - 解析不了的栈如实报
                services = [{"name": "?", "image": "", "ports": [], "env": [],
                             "error": f"compose 解析失败：{exc}"}]
            out.append({
                "name": d.name,
                "services": services,
                "updated": time.strftime("%Y-%m-%d", time.localtime(cf.stat().st_mtime)),
                "has_meta": (d / "meta.json").exists(),
            })
    ok = root.is_dir()
    return {"ok": ok, "count": len(out), "stacks": out,
            "note": "" if ok else "栈目录没挂上（DOCKGE_STACKS_DIR）"}


def validate(name: str, compose: str) -> str:
    """栈名与 compose 的基本检查（add_stack 与页面预览共用）。

    返回空串 = 能落盘；否则一句给人看的原因。不碰磁盘。
    """
    name = str(name or "").strip().lower()
    compose = str(compose or "").strip()
    if not _NAME.match(name):
        return "栈名只许小写字母数字和横线（2-41 位）"
    if not compose:
        return "compose 是空的"
    if len(compose.encode("utf-8")) > 60_000:
        return "compose 内容太长（>60KB），先精简"
    try:
        doc = yaml.safe_load(compose)
    except Exception as exc:  # noqa: BLE001
        return f"compose 解析失败：{exc}"
    services = (doc or {}).get("services") if isinstance(doc, dict) else None
    if not isinstance(services, dict) or not services:
        return "compose 里没有 services（dockge 栈至少要一个服务）"
    return ""


def add_stack(name: str, compose: str) -> dict[str, Any]:
    """落一份新栈。绝不碰已有目录；成功只说明「compose 文件已就位」，
    启动要用户在 Dockge 面板点（见头上说明）。"""
    name = str(name or "").strip().lower()
    compose = str(compose or "").strip() + "\n"
    err = validate(name, compose)
    if err:
        return {"ok": False, "error": err}
    root = stacks_dir()
    if not root.is_dir():
        return {"ok": False, "error": "栈目录没挂上（DOCKGE_STACKS_DIR），这次什么都没写"}
    target = root / name
    if target.exists():
        listing = sorted(x.name for x in target.iterdir())[:6]
        return {"ok": False,
                "error": f"栈「{name}」已存在（{', '.join(listing) or '空目录'}）——deck 永不改已有栈，换个名字"}
    target.mkdir(parents=True)
    (target / "compose.yaml").write_text(compose, encoding="utf-8")
    written = sorted(x.name for x in target.iterdir())
    return {"ok": True, "name": name, "files": written,
            "note": "compose 已落盘。去 Dockge 面板确认列表里出现它，点「启动」运行；"
                    "若没有出现，重启 dockge 容器会重新扫描栈目录。"}
