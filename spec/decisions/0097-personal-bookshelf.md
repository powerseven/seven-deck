# 0097 个人书架与阅读记录只存七小站

- 日期：2026-12-07
- 状态：已采纳（实现于七小站看书模块修复）
- 关联：`0084-sqlite-state.md`、`0092-reader-krea-alias.md`、
  `0096-reader-config-contract.md`

## 背景

主人要求「个人书架、阅读记录、备注」可见、可改，但家庭书库由 Calibre 容器
管理。Calibre-Web 自带书架与已读标记，却只有一份共享的 `tinyseven` 书库
账号；写进它会把所有人的个人数据混在一起，且会让七小站依赖容器内部表结构。

## 决策

1. **只存七小站 SQLite**：`migrations/0003_personal_books.sql` 新增
   `bookshelf_items`、`reading_records` 两张 additive 表（schema v3），主键
   `(user_id, book_id)`。不建 `books`/`authors` 全库镜像，不复制书文件。
2. **按 deck 登录用户隔离**：所有读写都带 `user_id=?`；跨用户访问统一 404，
   不泄露「存在但属于别人」。没有管理员查别人书架的接口。
3. **书目元数据只读**：`CalibreAdapter.search_books()` / `books_by_ids()` 以
   `mode=ro` + `PRAGMA query_only=ON` 查 `metadata.db`；分页在 SQL 内完成。
   库不可读时书架/记录列表用加入时的标题/作者快照降级（`degraded=true`），
   加书/选书返回 502，绝不把「库挂了」伪装成「没有书」。
4. **绝不写回 Calibre**：不写 `metadata.db`/`app.db`，不触发扫描，不写
   `book_read_link`/Kobo 表。加入书架只落标题/作者快照；封面 URL 按当前公网
   origin 派生，不落可能过期的绝对域名。
5. **个人书架与阅读记录生命周期独立**：移出书架不删记录；删除记录不移出书架。
   `PUT /api/reading-records/{id}` 是 upsert，重复提交只有一行。
6. **阅读跳转复用 handoff**：应用内路径固定 `/reader/read/{book_id}`，作为
   `POST /api/handoff/reader` 的 `then`；浏览器最终到
   `{book_public_origin}/reader/read/{id}`。不 iframe、不改 Reader、不用
   Calibre-Web 的 `/book/{id}` 冒充阅读器。
7. **首页独立模块**：`#mod-shelf` 位于「正在进行的」之后，首屏后异步加载；
   新增可见性 key `bookshelf`，旧 `visibility.modules` 通过 `modules_rev`
   补一次默认可见，用户保存过就尊重其关闭。
8. **隐私**：备注正文不进审计/日志；审计只记 `book_id` 与结果。个人数据响应
   一律 `Cache-Control: no-store`，不写浏览器 localStorage。

## 备选与不选理由

- **直接用 Calibre-Web 书架**：共享 `tinyseven` 账号，无法按七小站用户隔离；
  且会把个人数据写进容器，违反「不写回 Calibre」的确认决策。
- **继续用 JSON 文件**：并发写会丢数据，且没有事务；0084 已把状态收进 SQLite。
- **建全库镜像/全文索引**：223 本书规模不需要，且会制造同步与陈旧数据问题；
  书架只需要「当前页 + 用户已选」的少量实时查询。
- **在七小站重造阅读器**：Reader 已存在，重复实现成本高且偏离「轻门户」定位。
- **删除书架时级联删记录**：记录是用户手写的进度/备注，误移出不该丢；
  独立生命周期更符合可恢复预期。

## 回滚

additive 迁移不删旧数据；旧代码不能打开 v3 时按
`spec/runbooks/db-restore.md` 恢复迁移前备份，迁移文件本身不自动降级。

## 2026-12-07 返工补充：列表分页边界

三个列表接口（`GET /api/bookshelf`、`GET /api/reading-records`、
`GET /api/bookshelf/candidates`）共用 `services/bookshelf.py::paging()`：

- `offset` 只接受 ASCII 十进制整数，范围 `0–1,000,000`；超界/负数/非数字
  （含 `+1`、`1.0`、全角数字）一律 400，不把 Python int 直接绑进 SQLite
  `LIMIT/OFFSET`（否则 >2^63 会 `OverflowError` → 500）。
- `limit` 同样只接受 ASCII 十进制整数；书架/记录 1–100、候选 1–50，默认
  分别为 50/50/20。
- `sort=title` 也先校验分页参数再切片；失败响应沿用现有 `{error, hint}`
  形状，不新增错误码。

## 2026-12-07 返工补充 2：解析层超长数字

独立评审在 commit `4010e0a` 上复现出两类“合法 JSON/query 但 500”的解析层
输入，本补充把它们挡在业务层之前：

1. **超大 JSON 整数字面量**：Python 3.11+ 的 `json.loads()` 对超过 4300 位的
   整数字面量抛 `ValueError`（不是 `JSONDecodeError`）。`api/deps.py::read_model()`
   现在同时捕获这个 `ValueError`，统一返回 `400 bad_request`；至少覆盖
   `POST /api/bookshelf` 与 `PUT /api/reading-records/{book_id}`，失败发生在
   写库前，不覆盖旧记录。
2. **超长分页数字**：`services/bookshelf.py::paging()` 在 `int()` 前先去掉
   前导零、按有效数字位数拒绝超长串（offset 最多 7 位、limit 按各自最大值），
   因此 4301/5000 位的 `offset`/`limit` 不再触发整数转换上限的 500；三个列表
   接口仍统一 400，业务上限 `offset ≤ 1,000,000` 不变。

## 2026-12-12 返工补充 3：深层嵌套 JSON

`json.loads()` 对约 2 万层嵌套数组抛 `RecursionError`（既不是
`JSONDecodeError`，也不是 `ValueError`）。`api/deps.py::read_model()` 与
`publish_body()` 都把它归入解析层 `400 bad_request`，避免未登录的
`POST /api/login`、`POST /api/bookshelf`、`PUT /api/reading-records/{id}`
出现 500。失败发生在写库前，旧记录不变；
`tests/test_json_depth_boundary.py` 覆盖上述三个端点。
