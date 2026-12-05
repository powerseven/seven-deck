"""发布页（decisions/0048）：把 AI 生成的 HTML 挂到 `/pub/<slug>/` 下。

存储是磁盘，不是数据库：

    .data/pages/<slug>/
      index.html     页面本体（单文件，样式/脚本内联）
      meta.json      {slug, title, public, created, bytes}

两条边界：

1. **只做新建/覆盖，不做删除**（和 add_stack 同规矩；删除是危险操作，留给人）。
2. **发布页跑在隔离源里**：渲染时带 `CSP: sandbox`（无 allow-same-origin），
   所以页面拿不到 deck 的 cookie、调不了 deck 的 API——AI 写的脚本再野，
   也进不了驾驶舱同源。代价是发布页不能用同源相对路径取 deck 的文件。

访问规则：默认要 deck 登录；`public=true` 时任何人可看（slug 就是分享地址）。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .audit import data_dir, record
from .repository import library as lib_repo

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,40}$")
MAX_BYTES = 2 * 1024 * 1024  # 单页 2MB：够放 inline 的图/脚本，再多就该拆资源了


def pages_dir() -> Path:
    d = data_dir() / "pages"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _dir(slug: str) -> Path:
    return pages_dir() / slug


def _read_meta(slug: str) -> dict[str, Any] | None:
    p = _dir(slug) / "meta.json"
    if not p.exists():
        return None
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - 坏掉的 meta 当成没有，不炸页面
        return None
    return meta if isinstance(meta, dict) else None


def list_pages() -> list[dict[str, Any]]:
    """所有已发布页，最新的在前。

    DB 行只是候选：逐个确认 `pages/<slug>/index.html` 真实存在，避免删页/
    恢复失败留下的「幽灵页」点不开（评审 P2-2）。目录里有 HTML 但 DB 没行
    的旧页仍会列出，但 GET 不再顺手写库——修复应走显式迁移/发布流程。
    """
    root = pages_dir()
    rows = [
        r for r in lib_repo.pages_list()
        if (root / str(r["slug"]) / "index.html").is_file()
    ]
    known = {r["slug"] for r in rows}
    for d in root.iterdir():
        if d.name in known or not d.is_dir() or not (d / "index.html").exists():
            continue
        meta = _read_meta(d.name) or {}
        rows.append(
            {
                "slug": d.name,
                "title": str(meta.get("title") or d.name),
                "public": bool(meta.get("public")),
                "created": float(meta.get("created") or 0),
                "bytes": int(meta.get("bytes") or (d / "index.html").stat().st_size),
            }
        )
    rows.sort(key=lambda r: r["created"], reverse=True)
    return rows


def get_page(slug: str) -> dict[str, Any] | None:
    slug = str(slug or "").strip().lower()
    if not _SLUG.match(slug):
        return None
    f = _dir(slug) / "index.html"
    if not f.exists():
        return None
    meta = lib_repo.page_get(slug)
    if meta is None:
        # 只回退读 meta.json，不在 GET 里写 DB（评审 P2-2）。
        meta = _read_meta(slug) or {}
    return {
        "slug": slug,
        "title": str(meta.get("title") or slug),
        "public": bool(meta.get("public")),
        "html": f.read_text(encoding="utf-8"),
    }


def suggest_slug(title: str) -> str:
    """从标题里抠一个像样的 slug；中文标题抠不出来就退成时间戳名字。"""
    base = re.sub(r"[^a-z0-9]+", "-", str(title or "").lower()).strip("-")
    base = base[:32].strip("-")
    if len(base) >= 2 and _SLUG.match(base) and re.search(r"[a-z]", base):
        return base
    return "page-" + time.strftime("%m%d-%H%M%S")


def validate(slug: str, html: str) -> str:
    """返回空串表示能发布，否则一句给人看的原因。"""
    slug = str(slug or "").strip().lower()
    html = str(html or "")
    if not _SLUG.match(slug):
        return "地址名只许小写字母数字和横线（2-41 位），例如 my-report"
    if not html.strip():
        return "HTML 是空的"
    if len(html.encode("utf-8")) > MAX_BYTES:
        return f"HTML 太大（>{MAX_BYTES // 1024 // 1024}MB），先精简或把素材外链"
    low = html.lower()
    if "<html" not in low and "<body" not in low and "<div" not in low and "<!doctype" not in low:
        return "这不像一段 HTML（没找到 <html>/<body>/<div>）"
    return ""


def publish(
    slug: str, html: str, title: str = "", public: bool = False, actor: str = ""
) -> dict[str, Any]:
    """发布（或覆盖）一页。返回 {ok, slug, title, public, bytes, replaced}。"""
    slug = str(slug or "").strip().lower()
    html = str(html or "").strip()
    err = validate(slug, html)
    if err:
        return {"ok": False, "error": err}
    d = _dir(slug)
    replaced = (d / "index.html").exists()
    d.mkdir(parents=True, exist_ok=True)
    body = html + ("\n" if not html.endswith("\n") else "")
    (d / "index.html").write_text(body, encoding="utf-8")
    meta = {
        "slug": slug,
        "title": str(title or slug).strip()[:80] or slug,
        "public": bool(public),
        "created": time.time(),
        "bytes": len(body.encode("utf-8")),
    }
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    lib_repo.page_upsert({**meta, "updated": time.time()})
    record(
        "page.publish",
        {"slug": slug, "title": meta["title"], "public": meta["public"], "bytes": meta["bytes"]},
        {"ok": True, "replaced": replaced},
        user=actor,
    )
    return {
        "ok": True,
        "slug": slug,
        "title": meta["title"],
        "public": meta["public"],
        "bytes": meta["bytes"],
        "replaced": replaced,
        "url": f"/pub/{slug}/",
    }

# ── 2026-11-12：删除 / 回收站 / 恢复 ─────────────────────────────
# 设计：删除 = 把整个 <slug>/ 目录移到 pages-trash/<slug>-<时间戳>/
#      保留最近 10 份，超出的按名字（含时间戳）排序后清掉最旧的。
# 安全：slug 必须过 _SLUG 正则（不含 . / .. / 路径分隔符），杜绝路径穿越。

_TRASH_KEEP = 10


def trash_dir() -> Path:
    d = pages_dir().parent / "pages-trash"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _safe_slug(slug: str) -> str:
    slug = str(slug or "").strip().lower()
    if not _SLUG.match(slug):
        raise ValueError("invalid slug")
    return slug


def _prune_trash() -> None:
    """保留最近 _TRASH_KEEP 份，按目录名（尾部是时间戳）倒序。"""
    try:
        dirs = sorted([x for x in trash_dir().iterdir() if x.is_dir()], key=lambda x: x.name, reverse=True)
        for old in dirs[_TRASH_KEEP:]:
            import shutil
            shutil.rmtree(old, ignore_errors=True)
    except Exception:  # noqa: BLE001
        pass


def delete_page(slug: str) -> dict[str, Any] | None:
    """把页面移到回收站。返回 {'slug','trashed'} 或 None（不存在/非法）。"""
    try:
        slug = _safe_slug(slug)
    except ValueError:
        return None
    src = _dir(slug)
    if not src.exists():
        return None
    import datetime
    import shutil

    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = trash_dir() / ("%s-%s" % (slug, ts))
    try:
        shutil.move(str(src), str(dst))
    except Exception:  # noqa: BLE001
        return None
    lib_repo.page_delete(slug)
    _prune_trash()
    return {"slug": slug, "trashed": dst.name}


def list_trash() -> list[dict[str, Any]]:
    """回收站清单，最新在前。每项带原 slug 和时间。"""
    out: list[dict[str, Any]] = []
    try:
        for d in sorted([x for x in trash_dir().iterdir() if x.is_dir()], key=lambda x: x.name, reverse=True):
            name = d.name
            # <slug>-YYYYMMDD-HHMMSS
            title = name
            try:
                meta = d / "meta.json"
                if meta.exists():
                    import json as _json
                    m = _json.loads(meta.read_text(encoding="utf-8"))
                    title = str(m.get("title") or name)
            except Exception:  # noqa: BLE001
                pass
            out.append({"trashed": name, "title": title})
    except Exception:  # noqa: BLE001
        pass
    return out


def restore_page(trashed: str) -> dict[str, Any] | None:
    """从回收站恢复。trashed 形如 <slug>-YYYYMMDD-HHMMSS。"""
    import re as _re
    import shutil

    name = str(trashed or "").strip()
    # 严格：只允许 <slug>-<8位>-<6位>，禁止任何路径字符
    m = _re.match(r"^([a-z0-9][a-z0-9-]{1,40})-(\d{8})-(\d{6})$", name)
    if not m:
        return None
    slug = m.group(1)
    src = trash_dir() / name
    if not src.exists():
        return None
    dst = _dir(slug)
    if dst.exists():
        return None          # 同名页面还在，不覆盖
    try:
        shutil.move(str(src), str(dst))
    except Exception:  # noqa: BLE001
        return None
    meta = _read_meta(slug) or {}
    html = dst / "index.html"
    lib_repo.page_upsert(
        {
            "slug": slug,
            "title": str(meta.get("title") or slug),
            "public": bool(meta.get("public")),
            "created": float(meta.get("created") or time.time()),
            "bytes": int(meta.get("bytes") or (html.stat().st_size if html.exists() else 0)),
            "updated": time.time(),
        }
    )
    return {"slug": slug, "restored": name}
