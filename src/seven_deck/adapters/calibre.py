from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from ..models import AdapterResult, CatalogFetch, CatalogRecord, SearchHit, Signal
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


#: SQLite 默认变量上限 999；留出余量分批拼 IN (...)，大库不会因变量太多整源失败。
_IN_CHUNK = 400


def _query_ids(
    db_path: str, prefix: str, suffix: str, ids: tuple[int, ...], args: tuple = ()
) -> list[tuple] | None:
    """分批执行 `prefix IN (...) suffix`；任一批失败返回 None（调用方降级）。"""
    out: list[tuple] = []
    for start in range(0, len(ids), _IN_CHUNK):
        chunk = ids[start:start + _IN_CHUNK]
        marks = ",".join("?" * len(chunk))
        rows = _query(db_path, f"{prefix} IN ({marks}) {suffix}", (*args, *chunk))
        if rows is None:
            return None
        out.extend(rows)
    return out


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
    """从 Set-Cookie 里取出 session 的值（Flask 签名 cookie，整段带走）。"""
    for raw in resp.headers.get_list("set-cookie"):
        if raw.startswith(SESSION_COOKIE + "="):
            return raw.split(";", 1)[0].split("=", 1)[1]
    return ""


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
        # 必须关掉自动跟随：CW 的 POST /login 成功是 302 + Set-Cookie，跟随后
        # 最终响应不再带 Set-Cookie，会误报「登录后没有拿到会话 cookie」；
        # 失败时的 302 → /login 也会被跟随成 200 登录页，误导复查。
        async with make_client(st, follow_redirects=False) as client:
            page = await client.get(f"{url}/login")
            csrf = _csrf(page.text)
            if not csrf:
                raise WriteError("Calibre-Web 登录页没拿到 csrf_token")
            resp = await client.post(
                f"{url}/login",
                data={
                    "username": username,
                    "password": password,
                    "csrf_token": csrf,
                    "next": "/",
                },
                headers={"Referer": f"{url}/login"},
            )
    except (AuthError, WriteError):
        raise
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Calibre-Web：{type(exc).__name__}: {exc}") from exc
    if resp.status_code in (401, 403):
        raise AuthError("Calibre-Web 用户名或密码不对")
    if resp.status_code not in (200, 302):
        raise WriteError(f"Calibre-Web 登录返回 HTTP {resp.status_code}")
    cookie = _session_cookie(resp)
    if not cookie:
        raise WriteError("Calibre-Web 登录后没有拿到会话 cookie")
    # 拿到 cookie 还不算数：带上它访问一次首页，弹回 /login 就是没登成
    try:
        async with make_client(st, follow_redirects=False) as client:
            check = await client.get(f"{url}/", headers={"Cookie": f"{SESSION_COOKIE}={cookie}"})
        if check.status_code in (301, 302) or "/login" in (check.headers.get("location") or ""):
            raise AuthError("Calibre-Web 用户名或密码不对")
    except (AuthError, WriteError):
        raise
    except Exception:  # noqa: BLE001 - 复查失败不拦着（先让浏览器试）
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
            html = resp.text if resp.status_code == 200 else ""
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
    """这份会话 cookie 还认不认：带它 GET /，200 就是登录态（重定向到 /login 就是过期）。"""
    url = _base(st)
    if not (url and token):
        return False
    # 不能跟随：过期会话会 302 → /login，跟随后变成 200 登录页，会被误判成有效。
    async with make_client(st, follow_redirects=False) as client:
        resp = await client.get(f"{url}/", headers={"Cookie": f"{SESSION_COOKIE}={token}"})
    return resp.status_code == 200


class CalibreAdapter(Adapter):
    """Calibre 没有阅读进度（recon/calibre.md），只出统计信号，不产 ResumeItem。"""

    name = "calibre"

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

    async def fetch_catalog(
        self, *, full: bool = False, cursor: str | None = None
    ) -> CatalogFetch:
        """Calibre `metadata.db` 全字段读取（只读；decisions/0098）。

        `last_modified` 可用时做真增量，`full=True` 或游标为空时全量。
        comments 表可选：不存在或为空时简介留空，不阻塞。
        """
        st = self.st
        meta_db = _resolve(
            st.calibre_metadata_db,
            "/tmp/calibre/metadata.db",
            "/volume2/Books/calibre book/metadata.db",
        )
        if meta_db is None:
            return CatalogFetch(
                source="calibre", items=[], complete=False, full_snapshot=False,
                errors=[{"source": "calibre", "phase": "collect", "reason": "metadata_db_missing"}],
            )
        columns = {
            str(row[1]) for row in (_query(meta_db, "PRAGMA table_info(books)") or [])
        }
        if not columns:
            return CatalogFetch(
                source="calibre", items=[], complete=False, full_snapshot=False,
                errors=[{"source": "calibre", "phase": "collect", "reason": "metadata_db_unreadable"}],
            )
        has_modified = "last_modified" in columns
        # 游标是 `last_modified|id` 复合值：只按时间戳会漏掉同一秒内
        # last_modified 相同的书；旧格式（纯时间戳）仍兼容。
        incremental = bool(has_modified and cursor and not full)
        sql = "SELECT id, title, sort, pubdate, timestamp"
        sql += ", last_modified" if has_modified else ""
        sql += " FROM books"
        args: tuple = ()
        if incremental:
            last_mod, _, last_id = str(cursor).partition("|")
            try:
                last_id_int = int(last_id)
            except (TypeError, ValueError):
                last_id_int = 0
            if last_id and last_id_int > 0:
                sql += " WHERE (last_modified > ? OR (last_modified = ? AND id > ?))"
                args = (last_mod, last_mod, last_id_int)
            else:
                sql += " WHERE last_modified > ?"
                args = (last_mod if last_id else str(cursor),)
        sql += " ORDER BY id"
        rows = _query(meta_db, sql, args)
        if rows is None:
            return CatalogFetch(
                source="calibre", items=[], complete=False, full_snapshot=False,
                errors=[{"source": "calibre", "phase": "collect", "reason": "metadata_db_unreadable"}],
            )
        if not rows:
            # 增量空页也必须保留旧游标，否则下次会从全量重来。
            return CatalogFetch(
                source="calibre", items=[], complete=True,
                next_cursor=str(cursor or "") if incremental else "",
                full_snapshot=not incremental,
                groups={} if incremental else {"book": True},
            )
        ids = tuple(int(r[0]) for r in rows)
        # 辅助查询失败不能静默当成空值：那会把已有作者/标签/简介更新成空。
        # 失败时整组降级（complete=False + groups['book']=False），保留旧数据。
        aux_failed = False
        authors: dict[int, list[str]] = {}
        got = _query_ids(
            meta_db,
            "SELECT l.book, a.name FROM books_authors_link l JOIN authors a ON a.id=l.author "
            "WHERE l.book",
            "",
            ids,
        )
        if got is None:
            aux_failed = True
            got = []
        for book_id, name in got:
            authors.setdefault(int(book_id), []).append(str(name))
        series: dict[int, tuple[str, str]] = {}
        got = _query_ids(
            meta_db,
            "SELECT l.book, s.name, b.series_index FROM books_series_link l "
            "JOIN series s ON s.id=l.series JOIN books b ON b.id=l.book WHERE l.book",
            "",
            ids,
        )
        if got is None:
            aux_failed = True
            got = []
        for book_id, name, seq in got:
            series[int(book_id)] = (str(name or ""), str(seq if seq is not None else ""))
        tags: dict[int, list[str]] = {}
        got = _query_ids(
            meta_db,
            "SELECT l.book, t.name FROM books_tags_link l JOIN tags t ON t.id=l.tag "
            "WHERE l.book",
            "",
            ids,
        )
        if got is None:
            aux_failed = True
            got = []
        for book_id, name in got:
            tags.setdefault(int(book_id), []).append(str(name))
        publishers: dict[int, str] = {}
        got = _query_ids(
            meta_db,
            "SELECT l.book, p.name FROM books_publishers_link l JOIN publishers p ON p.id=l.publisher "
            "WHERE l.book",
            "",
            ids,
        )
        if got is None:
            aux_failed = True
            got = []
        for book_id, name in got:
            publishers[int(book_id)] = str(name or "")
        languages: dict[int, str] = {}
        got = _query_ids(
            meta_db,
            "SELECT l.book, g.lang_code FROM books_languages_link l JOIN languages g ON g.id=l.lang_code "
            "WHERE l.book",
            "",
            ids,
        )
        if got is None:
            aux_failed = True
            got = []
        for book_id, name in got:
            languages[int(book_id)] = str(name or "")
        identifiers: dict[int, dict[str, str]] = {}
        got = _query_ids(
            meta_db, "SELECT book, type, val FROM identifiers WHERE book", "", ids
        )
        if got is None:
            aux_failed = True
            got = []
        for book_id, typ, value in got:
            identifiers.setdefault(int(book_id), {})[str(typ)] = str(value)
        comments: dict[int, str] = {}
        comments_table = _query(
            meta_db, "SELECT name FROM sqlite_master WHERE type='table' AND name='comments'"
        )
        if comments_table is None:
            aux_failed = True
        elif comments_table:
            got = _query_ids(
                meta_db, "SELECT book, text FROM comments WHERE book", "", ids
            )
            if got is None:
                aux_failed = True
                got = []
            for book_id, text in got:
                comments[int(book_id)] = str(text or "")

        public = str(getattr(st, "calibre_public", "") or "").rstrip("/")
        out: list[CatalogRecord] = []
        invalid_keys: set[tuple[str, str]] = set()
        for row in rows:
            book_id = int(row[0])
            title = str(row[1] or row[2] or "").strip()
            if not title:
                # 有 id 但标题空：把键交给 media_sync 保护，不能静默当成
                # “书已下架”（评审 P1-1）。
                invalid_keys.add(("calibre", str(book_id)))
                continue
            pubdate = str(row[3] or "")
            year = int(pubdate[:4]) if pubdate[:4].isdigit() and pubdate[:4] != "0101" else None
            seq = series.get(book_id, ("", ""))
            out.append(
                CatalogRecord(
                    source="calibre",
                    source_item_id=str(book_id),
                    kind="book",
                    title=title,
                    sort_title=str(row[2] or ""),
                    subtitle="、".join(authors.get(book_id, [])) or "书",
                    year=year,
                    release_date=pubdate,
                    overview=comments.get(book_id, ""),
                    series_name=seq[0],
                    series_sequence=seq[1],
                    contributors=tuple(
                        {"role": "author", "name": name, "source_person_id": ""}
                        for name in authors.get(book_id, [])
                    ),
                    genres=tuple(tags.get(book_id, [])),
                    tags=tuple(tags.get(book_id, [])),
                    language=languages.get(book_id, ""),
                    publisher=publishers.get(book_id, ""),
                    identifiers=identifiers.get(book_id, {}),
                    cover_url=f"{public}/cover/{book_id}" if public else "",
                    deep_link=f"{public}/book/{book_id}" if public else "",
                    deep_link_level="item",
                    source_rev=str(
                        (row[5] if has_modified and len(row) > 5 else row[4]) or ""
                    ),
                )
            )
        next_cursor = ""
        if has_modified and len(rows[-1]) > 5 and rows[-1][5] is not None:
            next_cursor = f"{rows[-1][5]}|{rows[-1][0]}"
        if aux_failed:
            # 元数据不完整：不参与 missing 判定，宁可保留旧条目等下次全量。
            return CatalogFetch(
                source="calibre", items=out, complete=False,
                next_cursor=next_cursor, full_snapshot=False,
                groups={"book": False}, invalid_keys=invalid_keys,
                errors=[{"source": "calibre", "phase": "metadata",
                         "reason": "aux_query_failed"}],
            )
        return CatalogFetch(
            source="calibre", items=out, complete=True,
            next_cursor=next_cursor, full_snapshot=not incremental,
            groups={"book": True}, invalid_keys=invalid_keys,
        )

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
