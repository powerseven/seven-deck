# Calibre-Web 接口侦察

> 侦察时间：2026-10-20 09:00 CST（UTC+8）
> 基址：`https://book.tinyseven.cc:7777`（容器 `johngong-calibre-web`，镜像 `johngong/calibre-web:latest`）
> 认证：**两套并存** —— OPDS 走 HTTP Basic（`tinyseven:<CALIBRE_PASSWORD>`）；网页 JSON（`/ajax/*`）只认 **会话 Cookie**，Basic 无效
> 数据源：只读宿主机 SQLite —— 书目 `/volume2/Books/calibre book/metadata.db`（容器内 `/library/metadata.db`），应用库 `/volume5/docker/calibre-web/calibre-web/app.db`（容器内 `/config/calibre-web/app.db`）
> 只读约束：全程仅 GET 与 `mode=ro` 的 SQLite 打开，未提交任何表单（登录是建立会话的唯一写动作，见「坑」）

---

## 可用能力

### 1. 书目统计（直接读 `metadata.db`）

NAS 上有 `/usr/bin/python3`（SQLite 3.34.1）和 `/usr/bin/sqlite3`，用 python 的 `sqlite3` 以 URI 只读打开：

```bash
/usr/bin/ssh nas 'python3 -c "
import sqlite3
c=sqlite3.connect(\"file:/volume2/Books/calibre book/metadata.db?mode=ro\",uri=True).cursor()
print(c.execute(\"select count(*) from books\").fetchone())"'
```

实测结果：

| 指标 | 值 | 怎么算的 |
|---|---|---|
| 书总数 | **223** | `select count(*) from books` |
| 最近 30 天新增 | **0** | `books.pubdate >= 2026-09-20` |
| 最近 365 天新增 | **0** | 同上，`>= 2025-10-20` |
| 最近 730 天新增 | **155** | `>= 2024-10-20` |
| 有 ISBN 的书 | **158** | `select count(distinct book) from identifiers where type='isbn'` |
| `books.isbn` 非空 | **0** | 该列存在但**完全空** |
| 有封面 | 223 | `books.has_cover=1` |
| 作者 / 丛书 / 出版社 / 标签 | 216 / 75 / 88 / 333 | 各主表 count |
| `books.id` 范围 | 44 – 436 | 无 1–43，历史删除过 |

**「新增」要看的不是 `pubdate`。** `pubdate` 是出版日期（`max = 2023-07-03`，`min = 0101-01-01` 有脏数据），全库没有一本是近一年出版的。真正表示「入库时间」的是 **`books.timestamp`**：

```
按 timestamp 年份：2025→154、2024→3、2022→9、2021→55、2019→2（合计 223）
最近一次入库：2025-02-15（10 本，id 427–436）
```

即**这个库已经 20 个月没有新增任何书**。做「最近添加」卡片时，`pubdate` 和 `timestamp` 都得不出「近 30 天」的数据，必须接受 0 或改用「最近入库的 N 本」。

格式分布（`data` 表，一本书可多格式）：EPUB 183、PDF 49、MOBI 18、AZW3 15（去重后 183 本有 EPUB、49 本有 PDF）。

### 2. 阅读进度（`app.db` → `book_read_link`）

```bash
/usr/bin/ssh nas 'python3 -c "
import sqlite3
c=sqlite3.connect(\"file:/volume5/docker/calibre-web/calibre-web/app.db?mode=ro\",uri=True).cursor()
for r in c.execute(\"select * from book_read_link limit 5\"): print(r)"'
```

表结构：

```sql
CREATE TABLE book_read_link (
  id INTEGER NOT NULL,
  book_id INTEGER,
  user_id INTEGER,
  read_status INTEGER NOT NULL,
  last_modified DATETIME,
  last_time_started_reading DATETIME,
  times_started_reading INTEGER NOT NULL,
  PRIMARY KEY (id), FOREIGN KEY(user_id) REFERENCES user (id)
);
```

**实测：78 行，全部属于 `user_id=3`（tinyseven）。`read_status` 只有两个值：`1`（已读）77 条、`0`（未读）1 条。`2`（在读）零条。**

`last_time_started_reading` 全为 `NULL`，`times_started_reading` 全为 `0` —— 这两列在 Calibre-Web 里只有打开阅读器时才写，说明**从未用网页阅读器真正翻过书**。

再查 Kobo 侧的三张表（同步协议才有细粒度进度）：

| 表 | 行数 | 关键列实测 |
|---|---|---|
| `kobo_reading_state` | 78 | `user_id=3`，`last_modified` 2025-02-15 |
| `kobo_bookmark` | 78 | **`progress_percent` 全为 NULL**、`location_type` 全 NULL、`location_value` 全 NULL |
| `kobo_statistics` | 78 | `remaining_time_minutes` / `spent_reading_minutes` 全 NULL |
| `bookmark` | **0** | 传统书签，空 |
| `archived_book` | 0 | |
| `book_shelf_link` | 0 | 书架为空 |

**结论：Calibre-Web 侧没有任何「读到哪里了」的百分比数据。** 只有 77 本「已读」布尔标记，时间戳全部集中在 `2025-02-15 04:20 – 08:15`（约 4 小时批量勾完 78 本，明显是导入/批量标记，不是真实阅读行为）。

`kobo_reading_state` 的 78 行与 `book_read_link` 的 78 行 `book_id` 一一对应，说明是**勾选「已读」时连带写入的空壳记录**，不是同步来的阅读位置。

### 3. OPDS（可用，Basic Auth）

```bash
curl -sk -u 'tinyseven:<CALIBRE_PASSWORD>' https://book.tinyseven.cc:7777/opds
```

`200`，`content-type: application/atom+xml; charset=utf-8`（4875 B，14 个导航入口）：

| 入口 | 路径 | 说明 |
|---|---|---|
| 最近添加 | `/opds/new` | 60 条/页，`rel="next"` → `/opds/new?offset=60` |
| 字母排序 | `/opds/books` | |
| 热门 / 最高评分 / 随机 | `/opds/hot` `/opds/rated` `/opds/discover` | |
| **已读** | `/opds/readbooks` | 60 条/页，首条为「系统之美」 |
| 未读 | `/opds/unreadbooks` | 60 条/页，首条为「三体全集」 |
| 作者 / 出版社 / 分类 / 丛书 / 语言 / 评分 / 格式 | `/opds/author` 等 | |
| 搜索 | `/opds/search/{searchTerms}` | |

条目结构（`/opds/new` 首条）：

```xml
<title>最好的告别</title>
<author><name>[美] 阿图·葛文德</name></author>
<publisher><name>浙江人民出版社</name></publisher>
<published>2016-04-06T16:00:00+00:00</published>
<dcterms:language>zho</dcterms:language>
<link type="image/jpeg" href="/opds/cover/436" rel="http://opds-spec.org/image"/>
<link rel="http://opds-spec.org/acquisition" href="/opds/download/436/epub/"
      length="2097263" type="application/epub+zip"/>
```

- 分页**只认 `?offset=N`**，`?page=2` 无效（返回同一页）。60 条/页，`config_books_per_page=60`。
- 无 auth 时 `401`（含封面 `/opds/cover/{id}` 也 `401`）。
- `/opds/cover/436` → `200 image/jpeg`，72924 B。
- 注意 `<id>urn:uuid:…</id>` 是**书 UUID**，不是数字 id；数字 id 只在 `href` 里。

### 4. 网页 JSON 接口（`/ajax/listbooks`）—— 必须 Cookie，Basic 无效

```bash
# 1) 会话（唯一一次非 GET：POST /login）
curl -sk -c jar -o login.html "$B/login"
TOK=$(grep -oE 'name="csrf_token" value="[^"]+"' login.html | head -1 | sed 's/.*value="//;s/"$//')
curl -sk -b jar -c jar -d "csrf_token=$TOK" -d "username=tinyseven" \
     -d "password=***" -d "remember_me=on" -d "next=/" "$B/login"   # 302 → /
# 2) 之后
curl -sk -b jar "$B/ajax/listbooks"
```

验证结论：

| 请求 | 结果 |
|---|---|
| `GET /login` | `200`，HTML 内含 `<input name="csrf_token" value="ImMxMTg4…">` |
| `POST /login`（带 csrf） | `302` → `/`，下发 `session` + `remember_token`（均 HttpOnly） |
| `GET /ajax/listbooks` + Basic Auth | **`302` → `/login?next=%2Fajax%2Flistbooks`**（Basic 被无视） |
| `GET /ajax/listbooks` 裸请求 | `302` → `/login?next=%2Fajax%2Flistbooks` |
| `GET /ajax/listbooks` + Cookie | **`200 application/json`**，72351 B |
| `GET /ajax/book/{id}` + Cookie | **`401 Unauthorized Access`**（需要 `X-Requested-With: XMLHttpRequest` 或 POST） |
| `GET /ajax/bookmark/{id}/{fmt}` | `405 Method Not Allowed`（只接受 POST） |

`/ajax/listbooks` 响应：`{"totalNotFiltered":223,"total":223,"rows":[60 条]}`，每行 26 个字段（见字段对照）。分页参数实测：`?offset=60` 生效（首条 id 由 436 变 375），**`?length=` / `?start=` 无效**（`length=5` 仍返回 60 行）；`sort=` / `order=` 生效。

### 5. 直达链接（在线阅读）

```bash
curl -sk -b jar "$B/book/436"          # 200, 详情页
curl -sk -b jar "$B/read/436/epub"     # 200, epub 阅读器
```

| URL | 结果 |
|---|---|
| `/book/{id}` | `200 text/html`，`<title>Calibre-Web \| 最好的告别</title>`，详情页（16 KB） |
| `/read/{id}/{fmt}` | **`200 text/html`**，`<title>epub 阅读器 \| 最好的告别</title>`（20 KB）✅ 正确直达链接 |
| `/read/{id}/{fmt}/`（尾斜杠） | `404` |
| `/read/{id}` | `200` 但**不是阅读器**——是「已读书籍」列表页（94838 B，`<title>Calibre-Web \| 已读书籍 (77)</title>`），且**对任意 id 都返回同一页**（id=435/278/9999 结果雷同） |
| `/show/{id}` / `/show/{id}/{fmt}` | **`404`**（此版本无 `/show` 路由） |
| `/show/{id}/epub` | 特殊：`200 application/epub+zip` 直接下载 2 MB 文件，**不是阅读器** |
| `/view/{id}` | `404` |

详情页里真实的阅读链接是 `href="/read/436/epub"`，下载链接是 `/download/436/epub/436.epub`。

**注意：`/read/{id}` 是「已读书籍」的别名（伪直达链接），必须带格式段 `/{fmt}` 才进阅读器。** 这是最容易踩的坑。

---

### 6. 搜索（直接查 `metadata.db`）

Calibre-Web 自带 OPDS 搜索（`/opds/search/{searchTerms}`），但要 Basic 凭据、返回 Atom XML。
BFF 已经只读挂载了 `metadata.db`，直接查 SQL 更短，也不碰凭据。

```sql
select distinct b.id, b.title, b.sort
from books b
left join books_authors_link l on l.book = b.id
left join authors a on a.id = l.author
where b.title like ? or b.sort like ? or a.name like ?
limit ?
```

**这个版本的 `books` 表没有 `authors` 列**（`pragma table_info(books)` 实测 14 列：
`id/title/sort/timestamp/pubdate/series_index/author_sort/isbn/lccn/path/flags/uuid/has_cover/last_modified`）。
作者在 `books_authors_link` → `authors.name` 关联表里。
老版本 Calibre 把逗号分隔的作者 id 直接放在 `books.authors`，**在这台机器上会报 `no such column: authors`**。

实测命中（`limit=3`）：

| 关键词 | 命中 |
|---|---|
| `三体` | 1 本：三体全集（刘慈欣） |
| `存在` | 2 本：《存在与时间》释义（张汝伦）、我們在存在主義咖啡館…（莎拉．貝克威爾） |
| `经济` | 3 本：经济学原理（上下）/ 复杂经济学 / 解读中国经济（增订版） |

中文 `LIKE` 可用（UTF-8 逐字符匹配；ASCII 大小写不敏感）。

直达链接用 `/book/{id}`（详情页，实测 200）。`/read/{id}/{fmt}` 是真正的阅读器，
但 `fmt` 要另查 `data` 表，搜索结果里没有 → 搜索结果一律给 `/book/{id}`。

**但 `/book/{id}` 需要网页会话**：`config_anonbrowse=0`，未登录时返回 **302 → `/login?next=/book/44`**；
Basic 认证对网页无效（网页走 Cookie，Basic 只对 OPDS 有效，见坑 7）。
所以给出去的 Calibre 直达链接，用户第一次点会落在登录页，登录一次后同一链接就直达。

## 字段对照

书目（`metadata.db` → `books`，与 `/ajax/listbooks` rows 对得上）：

| 语义 | 实际字段 | 样例值 | 备注 |
|---|---|---|---|
| 书 ID | `books.id` | `436` | 直达链接用；从 44 起 |
| 书名 | `books.title` | `最好的告别` | |
| 排序名 | `books.sort` | `最好的告别` | |
| 出版日期 | `books.pubdate` | `2016-04-06 16:00:00+00:00` | **不是入库时间**；有 `0101-01-01` 脏数据 |
| **入库时间** | `books.timestamp` | `2025-02-15 08:32:46.776791+00:00` | 做「最近添加」用这个 |
| 最后修改 | `books.last_modified` | `2025-02-15 08:32:46+00:00` | |
| ISBN | `identifiers.val` where `type='isbn'` | `978754…` | **`books.isbn` 列 100% 为空** |
| 其他标识 | `identifiers.type` | `douban` 67 / `mobi-asin` 57 / `asin` 24 | 共 8 种 |
| 封面 | `books.has_cover` | `1` | 实际文件在书目录 `cover.jpg` |
| 相对路径 | `books.path` | `[Mei ] A Tu _Ge Wen De/Zui Hao De Gao Bie (436)` | 拼音化目录名 |
| UUID | `books.uuid` | `bf48eaa7-4e53-4e90-8ee1-828a6956cbfb` | OPDS `<id>` 用它 |
| 格式 | `data.format` | `EPUB` / `PDF` / `MOBI` / `AZW3` | `data.book` → `books.id` |
| 作者 | `authors.name` via `books_authors_link` | `秦晖`（16 本，最多） | |
| 丛书 / 序号 | `series.name` / `books.series_index` | `湛庐文化·心视界` / `1.0` | |

`/ajax/listbooks` 的一行（26 字段）中值得注意的：

| 语义 | 字段 | 样例 | 坑 |
|---|---|---|---|
| 标题 | `title` | `最好的告别` | |
| 作者 | `authors` | `[美] 阿图·葛文德` | 字符串，不是数组 |
| 阅读状态 | `read_status` | `true` / `false` | **布尔**，来自 `book_read_link`；首页 60 条里 21 条为 true |
| 入库时间 | `atom_timestamp` | `2026-10-19T17:10:41+00:00` | 与 `books.timestamp` **不一致**，是 OPDS 渲染时间 |
| 出版日期 | `pubdate` | **`""` 空串** | 有值也不在 JSON 里给出，需回表 |
| 标识符 | `identifiers` | **`""` 空串** | API 不暴露 ISBN |
| 语言 | `languages` | `中文` | 已本地化文案，非 ISO 码 |
| 封面 | `has_cover` | `1` | 取图：`/opds/cover/{id}` 或 `/cover/{id}/og` |

阅读进度（`app.db` → `book_read_link`）：

| 语义 | 实际字段 | 样例值 | 备注 |
|---|---|---|---|
| 用户 | `user_id` | `3`（tinyseven） | 只有这一个用户有记录 |
| 书 | `book_id` | `314` | 对应 `metadata.db` 的 `books.id` |
| **阅读状态** | `read_status` | `1` | `0`=未读、`1`=已读；**`2`=在读，实测 0 条** |
| 状态变更时间 | `last_modified` | `2025-02-15 04:20:35.632330` | 唯一的时间线索 |
| 开始阅读时间 | `last_time_started_reading` | **全 NULL** | 从未真正打开过阅读器 |
| 打开次数 | `times_started_reading` | **全 0** | 同上 |
| （Kobo）进度百分比 | `kobo_bookmark.progress_percent` | **全 NULL** | 有 78 行壳，无值 |

---

## 坑

1. **`books.isbn` 是死列，100% 为空。** ISBN 只在 `identifiers` 表（`type='isbn'`，158 本）。任何「有 ISBN 的数量」都必须走 `select count(distinct book) from identifiers where type='isbn'`。同理 `/ajax/listbooks` 的 `identifiers` 字段也返回空串。
2. **`pubdate` ≠ 入库时间。** 用 `pubdate` 算「最近 30 天新增」会得到 0，且会误判成「书都很旧」；真实入库时间是 `books.timestamp`，而这个值最新也只到 `2025-02-15`——**近 20 个月零新增**，卡片必须能优雅显示「最近没有新书」。
3. **`/ajax/*` 完全不认 HTTP Basic。** 拿 `-u user:pass` 请求会 `302` 跳登录页（不是 401），很容易被误判成「接口挂了」。必须 `GET /login` 取 `csrf_token` → `POST /login` 拿 `session`/`remember_token` Cookie。`remember_token` 有效期约 3 年（实测 `expires` 在 2027 年之后）。
4. **`/read/{id}` 是陷阱**：它返回 `200`，但内容是「已读书籍」列表页，且对任意 id 都一样，不做 404。真正的阅读器是 `/read/{id}/{fmt}`（**必须带格式段、不能有尾斜杠**）。`/show/{id}` 在这个版本直接 404。
5. **`/ajax/book/{id}` 即使带 Cookie 也返回 `401 "Unauthorized Access"`**，因为缺少 `X-Requested-With: XMLHttpRequest`（或需要 POST）。浏览器能通是因为 fetch 头不同。
6. **OPDS 只用 `?offset=` 分页**，`?page=` 静默无效（返回第 1 页），且不会报错。`/ajax/listbooks` 恰好相反：只认 `?offset=`，`?length=` / `?start=` 被忽略（`length=5` 仍返回 60 行）。
7. **OPDS 与网页是两套凭证**。OPDS 用 Basic（密码是明文（见 `.env`），注意 `!` 在 shell 里要单引号包住），网页用 Cookie。写适配器时是两条通路，不能复用。
8. **`kobo_*` 三张表是空壳。** 各 78 行看起来像有进度，实际 `progress_percent`/`location_*`/`spent_reading_minutes` 全 NULL。别被行数骗了——「78 条阅读进度」是假象。
9. **书目录名是拼音化的**（`Zui Hao De Gao Bie - [Mei ] A Tu _Ge Wen De`），`books.path` 里带数字 id 后缀 `(436)`，别自己从路径反解 id 之外的信息。
10. **`app.db` 里 `config_read_column=0`**（未启用自定义「阅读状态」列），所以已读状态只存在 `book_read_link`，不在 `metadata.db` 的任何自定义列里。想联合查询必须跨两个库（不同文件、不同连接，无法 join）。
11. `metadata.db` 的 `min(pubdate)` 是 `0101-01-01 00:00:00+00:00`——有书的出版日期是脏数据/占位，排序时会排到最前。
12. 宿主机 `sqlite3` 是 **3.34.1（2021 年）**，比容器里的新版旧。读 `metadata.db` 没问题，但如果将来遇到 `STRICT` 表或新函数会失败；且一定要注意用 `mode=ro` URI，避免写锁影响 Calibre-Web。

---

## 不可用 / 未验证

- **阅读进度百分比：不存在。** `book_read_link` 只有布尔「已读」；Kobo 侧的 `progress_percent` 全 NULL；`bookmark` 表 0 行。**无法做出「读到 63%」这类卡片**，最多做「已读 77 本 / 未读 146 本」。
- **「在读」状态为空**：`read_status=2` 零条，所以连「正在读哪本」都给不出来。
- **未验证** `/ajax/book/{id}` 加 `X-Requested-With` 后能否返回详情（需要 POST/PATCH 语义，遵守只读约束未试）。
- **未验证** Calibre-Web 的 Kobo 同步端点（`/kobo/<token>/v1/library/sync`）——`config_kobo_sync=0`，未启用。
- **未验证** `/opds/books` 以外的分类入口（作者/丛书等）的实际条目结构。
- **未做**：书架（`shelf`/`book_shelf_link` 均空）、下载记录（`downloads` 18 行，只记 book_id+user_id，无时间戳，无法做「最近下载」）。
- 本次唯一的非 GET 请求是 `POST /login`（建立只读会话所必需），未触发任何数据变更；`config_anonbrowse=0` 说明匿名浏览关闭，Cookie 是必需的。
