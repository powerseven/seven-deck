# 看书模块验收 runbook（decisions/0099）

> 本文件是**操作步骤**，不是验收结论。执行后把日期、执行人、环境、每步真实结果
> 记录到交付报告；未执行项单列，不能默认通过。

## 1. 本地真实起服（不写生产数据）

```bash
cd seven-deck
uv sync
export DECK_DATA_DIR="$(mktemp -d)"
export DECK_DB_PATH="$DECK_DATA_DIR/deck.db"
export DECK_PORT=9100
export WATCH_OFF=1
export READER_URL="http://127.0.0.1:3310"       # 可选桩
export CALIBRE_URL="http://127.0.0.1:8083"      # 可选桩
export READER_PUBLIC_URL="https://book.example"
export READER_BOOK_DEEPLINK=0
uv run python -m seven_deck
```

验证绑定时，CW 桩要按真实行为实现：`GET /login` 给 `csrf_token`，
`POST /login` 成功返回 `302 + Set-Cookie: session=...`、失败返回 `302 → /login`。
绑定代码必须关闭自动跟随（见 ADR 0099 §2.12），否则成功响应会丢掉 cookie。

另一终端：

```bash
curl -fsS http://127.0.0.1:9100/api/health
# 首账号自动 admin，密码 >= 10 位
curl -sS -c /tmp/deck.cookies -H 'Content-Type: application/json' \
  -H 'Origin: http://127.0.0.1:9100' \
  -d '{"name":"tinyseven","password":"change-me-12345"}' \
  http://127.0.0.1:9100/api/login
curl -sS -b /tmp/deck.cookies http://127.0.0.1:9100/api/bookshelf
```

### 1.1 书架 CRUD（需先有一本 Calibre 快照书）

用测试/本地同步写入一条 `catalog_items`（**不要复制生产整库**）：

```bash
uv run python - <<'PY'
from seven_deck import db
from seven_deck.models import CatalogRecord
from seven_deck.repository import media_catalog as repo
now = "2026-12-09T10:00:00+08:00"
with db.write_tx() as con:
    repo.upsert_record(con, CatalogRecord(
        source="calibre", source_item_id="484", kind="book", title="三体",
        year=2008, cover_url="https://book.example/cover/484",
        contributors=({"role": "author", "name": "刘慈欣"},),
    ), now)
    repo.write_sync_state(con, "calibre", now=now, ok=True, counts={"books": 1})
PY
```

```bash
BASE=http://127.0.0.1:9100
H=(-b /tmp/deck.cookies -H 'Content-Type: application/json' -H "Origin: $BASE")
curl -sS "${H[@]}" "$BASE/api/bookshelf/candidates?q=三体"
curl -sS "${H[@]}" -d '{"catalog_id":"calibre:book:484"}' "$BASE/api/bookshelf"
curl -sS "${H[@]}" -X PATCH \
  -d '{"status":"in_progress","progress_percent":42,"progress_text":"第 3 章","note":"读到红岸基地"}' \
  "$BASE/api/bookshelf/calibre:book:484"
curl -sS -b /tmp/deck.cookies "$BASE/api/bookshelf"
curl -sS "${H[@]}" -X DELETE "$BASE/api/bookshelf/calibre:book:484"
curl -sS "${H[@]}" -X DELETE "$BASE/api/bookshelf/calibre:book:484"   # removed=false
```

检查：

- `PATCH {"note":""}` 清空备注但保留书架行；`note:null` 同义；省略 note 不改。
- 旧 MCP 留下的 `status='none'` 行：`GET /api/bookshelf/{catalog_id}` 必须 404、
  列表不显示；重新 `POST /api/bookshelf` 且不传 `note` 时，先保留该 none 行自己的
  非空 `shelf.note`；只有它为空时才合并旧 `catalog_user_notes` 的非空备注；
  显式传 `note` 时以本次为准。两者都非空且 legacy 较旧时，新 `shelf.note` 不能回退。
- `GET /api/bookshelf?status=`（空值）按 400 处理，不能静默返回全部。
- 相同值重复 PATCH：`updated_at` / `last_read_at` 不变。
- `progress_percent` 为 `-1/101/"abc"/1.5/true` 时 400，且库中旧值不变。
- 第二个账号登录后 `GET /api/bookshelf` 看不到第一个人的条目；GET/PATCH 404，
  DELETE 在他人有行时 403；管理员也只能看自己的。
- 重启进程后记录仍在；`uv run python -m seven_deck.db_cli verify` 显示 version 4。

### 1.2 零写入 Calibre

CRUD 前后对临时/只读挂载的 `metadata.db`、`app.db` 计算 `sha256sum`，并检查
CW/reader 桩日志没有 `POST/PUT/PATCH/DELETE` 写到 Calibre。自动化侧另用
`bookshelf` 服务不 import 适配器、CRUD 不触发 `make_client` 来证伪。

## 2. R1 生产人工验收（主人 / 运维）

**前置**

1. 备份 `.data/deck.db`（含 `-wal` / `-shm`），记录 `PRAGMA user_version`，确认可恢复。
2. 核对生产 `.env`：
   - `READER_URL`（或 `KREA_URL`）= reader 前端内网 origin，**不带 `/reader/`**；
   - `CALIBRE_URL`（或 `CW_URL`）= Calibre-Web 内网 origin；
   - `READER_PUBLIC_URL`（或 `KREA_PUBLIC_URL` / `CALIBRE_PUBLIC_URL`）= book 公网 origin，
     不填内网/CGNAT；
   - `READER_BOOK_DEEPLINK=0`（未验证深链前）。
3. 重启 seven-deck，`GET /api/health` 200。

**步骤**

4. `tinyseven` 登录，账号中心重新绑定 Calibre 的 `tinyseven` 账密。
   期望：看书行 `configured=true`、`bound=true`、`status=bound`、
   `last_verified_at` 非空、`public_url` 是 book 公网 origin、`missing_config=[]`。
5. `GET /api/me/bindings/check?svc=reader` 返回 `bound`。
6. `GET /api/health/sso` 四步全 `ok`（deck 会话 / 账号映射 / 服务端登 CW / reader 认会话）。
7. 点首页看书入口或账号中心「打开」→ `/reader/`，页面显示 `tinyseven` 已登录，
   不出现登录框。记录 URL、时间、脱敏截图。

失败时记录失败 step 与 hint，按 hint 修 `.env` / CW-reader session key / Cookie 域；
**deck 不改 reader/Calibre 源码**，修完重跑 4–7。

### 2.1 配置组合与文案

- 只缺 `READER_URL`：看书行不再显示笼统「未配置」，账号中心显示缺「看书取数地址」，
  `/api/health/sso` 停在「reader 可达」。
- 只缺 `CALIBRE_URL`/`CW_URL`：显示缺「书库取数地址」，health 停在「服务端登 Calibre-Web」。
- 只缺公网 origin：显示「公网地址未配置」并禁用「打开」，不误报凭据错误。
- `last_verified_at` 为空时显示「从未验证」，不显示「密码错误」。

## 3. R2/R3/R4 首页验收

1. 首页出现独立「我的书架」，空态有「+ 添加书籍」；其它模块正常。
2. 搜索家庭书库、加入一本、刷新后仍在；已加入的候选显示「已在书架」。
3. 编辑状态/进度/备注，刷新回读一致；清空备注只清备注，不删行。
4. 点书：Network 先 `POST /api/handoff/reader`，再打开 `book 域 /deck-go` → `/reader/`；
   不出现裸跳绕过登录。
5. 深度验证：用一本已知书记录 Calibre book id 与书名，在已登录 reader 打开
   `/reader/read/<id>`。
   - 打开的是**对应书**：可设 `READER_BOOK_DEEPLINK=1` 并重启；
   - 打开书库首页/404：保持 `0`，在验收记录写「深链未验证/不通过」，不要声称 R4 通过。
6. 第二个家庭成员登录：看不到 `tinyseven` 的书架/进度/备注；`tinyseven` 也看不到对方的。
7. 停 reader/CW 或断网：书架仍从本地显示；点书 toast「阅读器暂时不可用」；
   Emby/ABS/音乐/听课/播客入口不受影响。
8. 390px 宽度无横向滚动；封面 404 有首字兜底；备注 `<img onerror=alert(1)>`
   只显示文本、不弹窗。

## 4. 排查入口

| 现象 | 先看 |
|---|---|
| 看书行未配置 | 账号中心 `missing_config`；`/api/health/sso` 第 3/4 步 hint |
| 已配置但进 reader 仍登录框 | `/api/health/sso` 第 4 步；CW 与 reader 的 `flask_session_key` / 挂载 `app.db`；Cookie 域与公网 origin |
| 选书页空白 | `catalog_sync --status`；`catalog_sync --apply --source calibre`；`freshness/hint` |
| 书架 503 | `uv run python -m seven_deck.db_cli verify`；备份与恢复见 `db-restore.md` |
| 点书 400 | handoff 返回 `not_configured`/`not_bound`/`bad_request`；不要裸跳 `/reader/` |
| 深链打开错书 | 先把 `READER_BOOK_DEEPLINK` 设回 `0`；记录 book id 与 reader 实际 URL |
