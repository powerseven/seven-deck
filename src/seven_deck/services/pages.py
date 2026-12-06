"""发布页业务服务（decisions/0048/0087）。"""

from __future__ import annotations

from .. import pages as _impl


def suggest_slug(title: str) -> str:
    return _impl.suggest_slug(title)


async def publish_body_form(form) -> dict:
    """把 multipart/urlencoded 表单归一成发布请求形状。"""
    import inspect

    html = form.get("html")
    if html is None:
        up = form.get("file")
        if up is not None and hasattr(up, "read"):
            html = up.read()
            if inspect.isawaitable(html):
                html = await html
            if isinstance(html, bytes):
                html = html.decode("utf-8", "replace")
    return {
        "html": html or "",
        "title": form.get("title") or "",
        "slug": form.get("slug") or "",
        "public": str(form.get("public") or "").lower() in ("1", "true", "yes", "on"),
    }


def __getattr__(name: str):
    return getattr(_impl, name)
