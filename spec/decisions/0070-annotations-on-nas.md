# 0070 · 划线与批注存到 NAS（而不是 Calibre 的库）

日期：2026-10-29｜状态：已上线

## 问题

`/folio/` 阅读页的划线、批注原先只存浏览器 `localStorage`
（`folio.ann.<书号>`）——换设备、清缓存就没了。用户问「calibre 数据库加个地方保存可以吗」。

## 为什么**不**写进 Calibre 的库

| 候选 | 否决原因 |
|---|---|
| `metadata.db`（calibre 原生库） | 那是 calibre 的自有 schema，`calibredb` 会做完整性检查、升级会改写结构；塞自定义表迟早被冲掉或让 calibre 报错。而且 deck 里是**只读挂载**，真要写得改成 rw，风险外溢到书库本身 |
| Calibre-Web 的 `app.db` | 同样是别人的库（flask-sqlalchemy），升级迁移可能丢表；同样只读挂载 |
| Calibre 自定义列（`#annotations`） | 每划一句就要 `calibredb set_metadata` 一次，重、还要重启/刷新才可见；且是「一本书一个字段」，与「一条条记录」的模型不匹配 |

结论：**数据放在自己的地盘**，按仓库既有惯例（`bookmarks.py`）用一份 JSON。

## 方案

### 存储（`src/seven_deck/annotations.py`）

`.data/annotations.json`，结构 `{ "<书号>": [ {id, cfi, text, note, type, color, index, created, updated} ] }`。

- 写入是**整本覆盖**（前端发当前全集）→ 幂等，重复执行结果一样；
- 原子写（tmp + replace）、`chmod 0600`；
- 上限：一本书 500 条、`text/note` 各 2000 字（**截断而不是拒绝**，避免一条脏数据让整次保存失败）；
- `type` 只收 `highlight|underline`，未知值退回 `highlight`；同 id 去重。

### 接口（`main.py`）

- `GET /api/annotations/{book_id}` → `{ok, items}`
- `PUT /api/annotations/{book_id}`，body `{items: [...]}` → `{ok, count}`

**鉴权不认 deck 的 cookie，认 Calibre 的会话**：阅读页跑在 book 域名下，用户登录的是书库。
所以把请求带来的 `session` cookie 拿去 `adapters.calibre.check_session()` 验一次
（`GET {calibre_url}/` 200 即有效），结果缓存 60 秒（浏览器每划一句都会写一次，
不能每次都打一趟 Calibre）。验不过 → 401。

### 同源（`infra/web-front/nginx.conf`，book 域 8398）

```nginx
location /folio-api/ {
    proxy_pass http://192.168.31.231:9100/api/annotations/;
}
```

浏览器视角是 `https://book.tinyseven.cc:7777/folio-api/222` —— **同源**，cookie 自动带上，
不需要给 deck 开 CORS、也不需要第二套密钥。

### 客户端（`/folio/`）

- 打开书：先读 `localStorage`（离线可用），再 `GET /folio-api/<书号>`
  - 服务端有条目 → **以服务端为准**，回写本地；
  - 服务端空、本地有 → 把本地**迁上去**（老数据无感迁移）；
- 任何改动：写本地 → 400ms 防抖 `PUT` 整本；
- 面板标题右侧显示 `已同步到 NAS` / `仅存在本机`，让状态可见。

## 实测（2026-10-29 23:40）

- `GET /folio-api/222` 匿名 **401**、带 Calibre cookie **200**；
- 浏览器端（无头 Chrome）：划一句 → 本地 1 条、提示「已同步到 NAS」；
- NAS 侧 `annotations.json` 出现该条（`rw-------`，874 B，字段完整）；
- **清掉 localStorage 再打开同一本书 → 自动从服务端取回 1 条**（证明不再依赖本机）；
- 全量测试 **320 passed**（新增 8 条：存储层 6 + 接口鉴权 2）。

## 备选与边界

- **备选：写进 Calibre 库** —— 见上表，全部否决（别人的 schema + 只读挂载 + 写放大）。
- **边界：按书号存，不分人。** 家里多人各读同一本书会共用一份划线。
  要按人分，需要把 Calibre 用户名一起带过来（现在只验会话有效性，不取用户名）。
- **冲突语义：整本最后写赢。** 两台设备同时改同一本书，后写的覆盖前面的。
  要行级合并就得回到 0065 那套 supabase + CRDT（做过，为省内存拆了）。
