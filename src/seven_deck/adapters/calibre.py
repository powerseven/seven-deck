from __future__ import annotations

import asyncio
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from ..models import AdapterResult, SearchHit, Signal
from ..registry import service_url
from .base import Adapter, AuthError, SearchError, WriteError, make_client


# Calibre-Web 的登录表单（实测）：用户名 + 密码 + csrf_token + next
_CSRF_RE = re.compile(r'name="csrf_token"[^>]*value="([^"]+)"')
_CSRF_RE_ALT = re.compile(r'value="([^"]+)"[^>]*name="csrf_token"')
SESSION_COOKIE = "session"


def _query(db_path: str, sql: str, args: tuple = ()) -> list[tuple] | None:
    """只读打开。库不存在或 schema 不符时返回 None，不抛。"""
    if not Path(db_path).exists():
        return None
    try:
        uri = f"file:{db_path}?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=3)
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()
    except Exception:
        return None


def _resolve(configured: str, *fallbacks: str) -> str | None:
    """优先用配置路径；本地开发时容器路径不存在，退回 NAS 挂载点。"""
    for candidate in (configured, *fallbacks):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _base(st: object) -> str:
    """Calibre-Web 取数地址：CW_URL 优先，CALIBRE_URL 兜底（评审 P2-2）。

    设置对象可以只有 `calibre_url`（测试/旧调用），所以按属性依次取，
    不假设 `Settings` 的 property 一定存在。
    """
    for name in ("effective_calibre_url", "cw_url", "calibre_url"):
        value = getattr(st, name, "")
        if value:
            return str(value).rstrip("/")
    return ""


def _csrf(html: str) -> str:
    m = _CSRF_RE.search(html) or _CSRF_RE_ALT.search(html)
    return m.group(1) if m else ""


def _session_cookie(resp) -> str:
    """从 Set-Cookie 里取出 session 的值（Flask 签名 cookie，整段带走）。

    登录成功时 Calibre-Web 在 **302 响应**上下发 `Set-Cookie: session=...`；
    客户端必须 `follow_redirects=False`，否则 httpx 跟到 `/` 后这里只看得到
    最终 200 的响应头，cookie 已丢失（评审 P1-1）。
    """
    for raw in resp.headers.get_list("set-cookie"):
        if raw.startswith(SESSION_COOKIE + "="):
            return raw.split(";", 1)[0].split("=", 1)[1]
    # 兜底：某些 httpx 版本/中间层已经把 Set-Cookie 收进 cookie jar。
    return str(resp.cookies.get(SESSION_COOKIE) or "")


def _cookie_header(resp) -> str:
    """把登录页下发的匿名 cookie 原样拼回 Cookie 头。

    Calibre-Web 的 `SESSION_COOKIE_DOMAIN` 常是 `.tinyseven.cc`，服务端用
    内网 IP 访问时 httpx/cookiejar 会因域不匹配把它丢掉，导致 POST 的 CSRF
    会话对不上。`book_session._cw_login()` 已验证过手动带回的做法，这里复用。
    """
    pairs = []
    for raw in resp.headers.get_list("set-cookie"):
        pair = raw.split(";", 1)[0].strip()
        if pair:
            pairs.append(pair)
    return "; ".join(pairs)


def _is_login_page(html: str) -> bool:
    """登录页的标志：密码输入框。已登录首页没有这个。"""
    return 'name="password"' in (html or "")


async def authenticate(st: object, username: str, password: str) -> dict:
    """替成员登录 Calibre-Web，返回一份可直接带走的会话 cookie。

    实测流程：GET /login 拿到 csrf_token 与匿名 session → POST /login
    （用户名/密码/csrf）→ 302 到 / 并换上带身份的 session cookie。
    那份 cookie 是 Flask 签名的（客户端自足），所以浏览器拿着它就是登录态。

    注意：这个版本的 Calibre-Web **密码错时回 401**（页面写着
    "Wrong Username or Password"），不是重定向回登录页——所以 401 就是
    「账号或密码不对」，别当成网络问题。
    """
    url = _base(st)
    if not url:
        raise WriteError("未配置 CW_URL / CALIBRE_URL")
    try:
        # 绝不跟随重定向：成功登录的 `session` 在 302 的 Set-Cookie 上，
        # 跟随到 `/` 后就取不到了（评审 P1-1）。
        async with make_client(st, follow_redirects=False) as client:
            page = await client.get(f"{url}/login")
            if page.status_code != 200:
                raise WriteError(f"Calibre-Web 登录页返回 HTTP {page.status_code}")
            csrf = _csrf(page.text)
            if not csrf:
                raise WriteError("Calibre-Web 登录页没拿到 csrf_token")
            headers = {"Referer": f"{url}/login"}
            anon = _cookie_header(page)
            if anon:
                headers["Cookie"] = anon
            resp = await client.post(
                f"{url}/login",
                data={
                    "username": username,
                    "password": password,
                    "csrf_token": csrf,
                    "submit": "",
                    "next": "",
                },
                headers=headers,
            )
    except (AuthError, WriteError):
        raise
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Calibre-Web：{type(exc).__name__}: {exc}") from exc
    if resp.status_code in (401, 403):
        raise AuthError("Calibre-Web 用户名或密码不对")
    if resp.status_code not in (200, 301, 302, 303):
        raise WriteError(f"Calibre-Web 登录返回 HTTP {resp.status_code}")
    location = (resp.headers.get("location") or "").lower()
    if resp.status_code in (301, 302, 303) and "login" in location:
        # 口令不对时有的版本/反代会 302 回登录页，而不是 401。
        raise AuthError("Calibre-Web 用户名或密码不对")
    cookie = _session_cookie(resp)
    if not cookie:
        if _is_login_page(resp.text):
            raise AuthError("Calibre-Web 用户名或密码不对")
        raise WriteError("Calibre-Web 登录后没有拿到会话 cookie")
    # 拿到 cookie 还不算数：带上它访问一次首页，弹回 /login 就是没登成。
    # 这次同样不能跟随重定向，否则失效会话会被最终 200 的登录页骗过（P1-2）。
    try:
        async with make_client(st, follow_redirects=False) as client:
            check = await client.get(
                f"{url}/", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"}
            )
        bad = (
            check.status_code in (301, 302, 303, 307, 308)
            or "login" in (check.headers.get("location") or "").lower()
            or (check.status_code == 200 and _is_login_page(check.text))
            or check.status_code != 200
        )
        if bad:
            raise AuthError("Calibre-Web 用户名或密码不对")
    except (AuthError, WriteError):
        raise
    except Exception:  # noqa: BLE001 - 复查网络失败不拦着（先让浏览器试）
        pass
    return {"token": cookie, "user_id": username, "server_id": ""}


async def session_username(st: object, token: str) -> str:
    """带这条 CW 会话 GET /，从用户区抠出用户名（抠不到返回空串）。"""
    url = _base(st)
    if not (url and token):
        return ""
    try:
        async with make_client(st, follow_redirects=False) as client:
            resp = await client.get(
                f"{url}/", headers={"Cookie": f"{SESSION_COOKIE}={token}"}
            )
            html = resp.text if resp.status_code == 200 and not _is_login_page(resp.text) else ""
    except Exception:  # noqa: BLE001 - 解析不了就当没身份
        return ""
    for pat in (
        r'<a[^>]*href="[^"]*logout[^"]*"[^>]*>([^<]{1,40})</a>',
        r'id="navbar-user"[^>]*>([^<]{1,40})<',
        r'<span[^>]*class="[^"]*user[^"]*"[^>]*>([^<]{1,40})</span>',
    ):
        m = re.search(pat, html, re.I)
        if m:
            return m.group(1).strip()
    return ""


async def check_session(st: object, token: str) -> bool:
    """这份会话 cookie 还认不认：带它 GET /，只有真拿到已登录首页才算数。

    失效会话会被 302 到 `/login`；必须 `follow_redirects=False`，否则 httpx
    跟随后拿到登录页的 200，会把失效会话判成有效（评审 P1-2）。
    """
    url = _base(st)
    if not (url and token):
        return False
    async with make_client(st, follow_redirects=False) as client:
        resp = await client.get(f"{url}/", headers={"Cookie": f"{SESSION_COOKIE}={token}"})
    if resp.status_code != 200:
        return False
    if "login" in (resp.headers.get("location") or "").lower():
        return False
    return not _is_login_page(resp.text)


@dataclass(frozen=True)
class CalibreBook:
    """书目统一形状：服务层不出现 Calibre 原始列名。"""

    book_id: str
    title: str
    author: str
    has_cover: bool


class BookSourceUnavailable(RuntimeError):
    """家庭书库不可读/缺表/schema 不符；调用方应降级或 502，不能当「没有书」。"""


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _meta_path(configured: str) -> str | None:
    return _resolve(
        configured,
        "/tmp/calibre/metadata.db",
        "/volume2/Books/calibre book/metadata.db",
    )


def _ro_query(db_path: str, sql: str, args: tuple = ()) -> list[tuple]:
    """只读查询；任何打不开/schema 不符都抛 `BookSourceUnavailable`。"""
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, timeout=3)
        try:
            con.execute("PRAGMA query_only=ON")
            return con.execute(sql, args).fetchall()
        finally:
            con.close()
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise BookSourceUnavailable(f"家庭书库不可读：{type(exc).__name__}") from exc


def _books_by_ids(meta_db: str, ids: list[str]) -> dict[str, CalibreBook]:
    if not ids:
        return {}
    out: dict[str, CalibreBook] = {}
    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        placeholders = ",".join("?" * len(chunk))
        rows = _ro_query(
            meta_db,
            "select id, title, sort, has_cover from books "
            f"where id in ({placeholders})",
            tuple(chunk),
        )
        if not rows:
            continue
        names: dict[int, list[str]] = {}
        for book_id, name in _ro_query(
            meta_db,
            "select l.book, a.name from books_authors_link l "
            "join authors a on a.id = l.author "
            f"where l.book in ({placeholders})",
            tuple(chunk),
        ):
            names.setdefault(int(book_id), []).append(str(name))
        for book_id, title, sort, has_cover in rows:
            bid = str(book_id)
            out[bid] = CalibreBook(
                book_id=bid,
                title=str(title or sort or ""),
                author="、".join(names.get(int(book_id), [])),
                has_cover=bool(has_cover),
            )
    return out


def _search_books(meta_db: str, query: str, offset: int, limit: int) -> tuple[list[CalibreBook], int]:
    q = (query or "").strip()
    where = ""
    args: tuple = ()
    if q:
        like = f"%{_escape_like(q)}%"
        where = (
            "where b.title like ? escape '\\' or b.sort like ? escape '\\' "
            "or a.name like ? escape '\\'"
        )
        args = (like, like, like)
    total_rows = _ro_query(
        meta_db,
        "select count(distinct b.id) from books b "
        "left join books_authors_link l on l.book = b.id "
        "left join authors a on a.id = l.author "
        + where,
        args,
    )
    total = int(total_rows[0][0]) if total_rows else 0
    rows = _ro_query(
        meta_db,
        "select distinct b.id, b.title, b.sort, b.has_cover from books b "
        "left join books_authors_link l on l.book = b.id "
        "left join authors a on a.id = l.author "
        + where
        + " order by b.sort, cast(b.id as integer) limit ? offset ?",
        args + (limit, offset),
    )
    ids = [str(row[0]) for row in rows]
    details = _books_by_ids(meta_db, ids)
    items = [
        details.get(str(bid))
        or CalibreBook(
            book_id=str(bid),
            title=str(title or sort or ""),
            author="",
            has_cover=bool(has_cover),
        )
        for bid, title, sort, has_cover in rows
    ]
    return items, total


class CalibreAdapter(Adapter):
    """Calibre 没有阅读进度（recon/calibre.md），只出统计信号，不产 ResumeItem。"""

    name = "calibre"

    async def search_books(
        self, query: str, offset: int = 0, limit: int = 20
    ) -> tuple[list[CalibreBook], int]:
        """按书名/排序名/作者只读搜索，分页在 SQL 内完成。"""
        meta_db = _meta_path(self.st.calibre_metadata_db)
        if meta_db is None:
            raise BookSourceUnavailable("家庭书库不存在或未挂载")
        return await asyncio.to_thread(_search_books, meta_db, query, offset, limit)

    async def books_by_ids(self, ids: list[str]) -> dict[str, CalibreBook]:
        """批量取书目元数据；空列表直接返回空。"""
        clean = [str(i) for i in ids if str(i)]
        if not clean:
            return {}
        meta_db = _meta_path(self.st.calibre_metadata_db)
        if meta_db is None:
            raise BookSourceUnavailable("家庭书库不存在或未挂载")
        return await asyncio.to_thread(_books_by_ids, meta_db, clean)

    async def run(self) -> AdapterResult:
        meta_db = _resolve(
            self.st.calibre_metadata_db,
            "/tmp/calibre/metadata.db",
            "/volume2/Books/calibre book/metadata.db",
        )
        app_db = _resolve(
            self.st.calibre_app_db,
            "/tmp/calibre/app.db",
            "/volume5/docker/calibre-web/calibre-web/app.db",
        )

        if meta_db is None:
            return self.down(f"读不到 metadata.db（{self.st.calibre_metadata_db}）")

        total_rows = _query(meta_db, "select count(*) from books")
        if total_rows is None:
            return self.down(f"metadata.db 不可读（{meta_db}）")

        total = total_rows[0][0]
        signals: list[Signal] = []

        isbn_rows = _query(
            meta_db, "select count(distinct book) from identifiers where type='isbn'"
        )
        isbn = isbn_rows[0][0] if isbn_rows else None

        read_rows = _query(app_db, "select count(*) from book_read_link where read_status = 1") if app_db else None
        read = read_rows[0][0] if read_rows else None

        parts = [f"{total} 本电子书"]
        if read is not None:
            parts.append(f"已读 {read}")
        if isbn is not None:
            missing = total - isbn
            parts.append(f"{missing} 本缺 ISBN" if missing > 0 else "书目信息完整")
            if missing > 0:
                signals.append(
                    Signal(
                        svc="Calibre-Web",
                        severity="info",
                        text=f"共 {total} 本，其中 {missing} 本缺 ISBN",
                        evidence="identifiers 表 type='isbn' 计数",
                    )
                )

        if not signals:
            signals.append(
                Signal(svc="Calibre-Web", severity="ok", text=" · ".join(parts), evidence="metadata.db")
            )

        return AdapterResult(name=self.name, ok=True, signals=signals)

    async def list_items(self, limit: int = 2000) -> list[dict]:
        """全部书目（书名+作者），给语义索引用（decisions/0020）。

        metadata.db 没有「简介」列可读（recon/calibre.md），概要留空——
        语义匹配靠书名与作者。
        """
        st = self.st
        meta_db = _resolve(
            st.calibre_metadata_db,
            "/tmp/calibre/metadata.db",
            "/volume2/Books/calibre book/metadata.db",
        )
        if meta_db is None:
            return []
        rows = _query(
            meta_db,
            "select b.id, b.title, b.sort from books b order by b.sort limit ?",
            (limit,),
        )
        if rows is None:
            raise SearchError(f"Calibre 全库清单失败（{meta_db}）")
        if not rows:
            return []
        ids = tuple(r[0] for r in rows)
        placeholders = ",".join("?" * len(ids))
        names: dict[int, list[str]] = {}
        for book_id, name in (
            _query(
                meta_db,
                f"select l.book, a.name from books_authors_link l "
                f"join authors a on a.id = l.author where l.book in ({placeholders})",
                ids,
            )
            or []
        ):
            names.setdefault(book_id, []).append(name)
        return [
            {
                "id": str(book_id),
                "title": title or sort or "",
                "subtitle": "、".join(names.get(book_id, [])) or "书",
                "overview": "",
                "year": None,
                "genres": [],
            }
            for book_id, title, sort in rows
            if title or sort
        ]

    async def search(self, query: str, limit: int = 10) -> list[SearchHit]:
        """直接查 metadata.db：这个版本的 `books` 表没有 authors 列，作者在关联表里
        （recon/calibre.md §6）。只读打开，查不到就返回空。"""
        st = self.st
        meta_db = _resolve(
            st.calibre_metadata_db,
            "/tmp/calibre/metadata.db",
            "/volume2/Books/calibre book/metadata.db",
        )
        if meta_db is None:
            return []

        like = f"%{query}%"
        rows = _query(
            meta_db,
            "select distinct b.id, b.title, b.sort from books b "
            "left join books_authors_link l on l.book = b.id "
            "left join authors a on a.id = l.author "
            "where b.title like ? or b.sort like ? or a.name like ? limit ?",
            (like, like, like, limit),
        )
        if rows is None:
            # 查不到 ≠ 库里没有：schema 不对、锁、权限都会走到这里，必须说出来
            raise SearchError(f"Calibre 查询失败（{meta_db}）")
        if not rows:
            return []

        names: dict[int, list[str]] = {}
        ids = tuple(r[0] for r in rows)
        placeholders = ",".join("?" * len(ids))
        for book_id, name in (
            _query(
                meta_db,
                f"select l.book, a.name from books_authors_link l "
                f"join authors a on a.id = l.author where l.book in ({placeholders})",
                ids,
            )
            or []
        ):
            names.setdefault(book_id, []).append(name)

        base = service_url("calibre")
        hits: list[SearchHit] = []
        for book_id, title, sort in rows:
            if not title:
                continue
            author = "、".join(names.get(book_id, []))
            hits.append(
                SearchHit(
                    source="calibre",
                    kind="book",
                    title=title,
                    subtitle=author or (sort or ""),
                    deep_link=f"{base}/book/{book_id}",
                    id=str(book_id),
                    image_url=f"{base}/cover/{book_id}",  # 实测要会话，前端 onerror 降级占位
                )
            )
        return hits
