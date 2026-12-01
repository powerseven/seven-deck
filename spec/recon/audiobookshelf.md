# Audiobookshelf 接口侦察

> 侦察时间：2026-10-20 09:00 CST（UTC+8）
> 基址：`https://audiobook.tinyseven.cc:7777`，服务版本 **2.37.1**（来自首页 `window.__NUXT__.config.version`）
> 前端挂在子路径 **`/audiobookshelf`**（`routerBasePath:"/audiobookshelf"`），所有网页直达链接必须带这个前缀
> 认证：`Authorization: Bearer <API key>`（`type:"api"` 的长期 JWT，`expiresAt=null`，永不过期）
> 本次使用的 key 名 `download bot`，**归属用户 `tinyseven`（admin）**，不是 `root`
> 只读约束：全程仅 GET，未调用任何 PATCH/POST/DELETE

---

## 可用能力

### 1. `GET /api/users` —— 用户清单

```bash
curl -sk -H "Authorization: Bearer $AK" "$B/api/users"
```

4 个账号，`200`：

| username | type | id | lastSeen | mediaProgress |
|---|---|---|---|---|
| `root` | root | `ebef7026-4fc1-4025-8129-b1a4f610489d` | 2026-06-20 07:52 | **7 条** |
| `tinyseven` | admin | `be22d33c-832d-4f9d-86ba-57151ea81b11` | 2026-10-19 16:00 | 0 条 |
| `ghost` | user | `3dabaac0-9b8d-44e2-ba0f-e686bbf8ab7a` | 2023-07-23 | 0 条 |
| `guest` | user | `21a05324-9509-443e-bf25-4e0d5f788886` | 2023-11-08 | 0 条 |

**谁是真人在听**：`mediaProgress` 与 `playbackSessions` 全部落在 **`root`** 名下（385 条播放会话，2023-06-20 至 2026-02-07）；`tinyseven` 虽然 `lastSeen` 最新（2026-10-19），但**零收听记录**——它只是网页登录，不是听书的人。所以「继续收听」的目标用户是 **`root` / `ebef7026-4fc1-4025-8129-b1a4f610489d`**。

佐证（容器内只读 SQLite）：

```
mediaProgresses  → 7 行，userId 全部 = ebef7026-…（root）
playbackSessions → root 385 条 / ghost 4 条 / guest 1 条 / tinyseven 0 条
users            → 4 行，root lastSeen 2026-06-20 07:52
apiKeys          → 2 行，userId 均为 be22d33c-…（tinyseven）
```

### 2. 进度接口 —— 哪个能读、哪个读不到（核心结论）

**结论：能用 API 读到真人（root）的进度，但唯一可用的入口是 `GET /api/users/{id}`，不是任何 `/api/me/*`。**

逐个实测（同一把 key）：

| 请求 | 结果 | 说明 |
|---|---|---|
| `GET /api/me` | `200`，`id=be22d33c…`（tinyseven） | key 身份自证：key 属于 tinyseven |
| `GET /api/me/progress` | `200` `{"mediaProgress":[]}` | 空，因为 tinyseven 没听过书 |
| `GET /api/me/progress?userId=ebef7026…` | `200` `{"mediaProgress":[]}` | **query 参数被静默忽略**，不会越权到 root |
| `GET /api/me/items-in-progress?limit=10` | `200` `{"libraryItems":[]}` | 同上，空 |
| `GET /api/me/listening-sessions` | `200` `{"total":0,...,"sessions":[]}` | 空 |
| `GET /api/users/{rootId}/items-in-progress?limit=10` | **`404`** | 该路由**不存在**（不是权限问题） |
| `GET /api/users/{rootId}/progress` | **`404`** | 同上，不存在 |
| `GET /api/users/{rootId}/listening-sessions?itemsPerPage=5` | `200`，`total:385` | 能读！但这是**历史会话流水**，不是续播点 |
| `GET /api/users/{rootId}` | **`200`，`mediaProgress` 内嵌 7 条** | ✅ **这就是「继续收听」的正确入口** |

`GET /api/users/{id}` 原文片段（截取首条）：

```json
{"id":"ebef7026-4fc1-4025-8129-b1a4f610489d","username":"root","type":"root",
 "mediaProgress":[{"id":"25576bc6-…","libraryItemId":"8722dc33-01ed-4f29-9219-68c3c580fb16",
   "episodeId":"f06d45a7-…","mediaItemType":"podcastEpisode","duration":2740.192653,
   "progress":0.3763990823312378,"currentTime":1031.406,"isFinished":false,
   "hideFromContinueListening":false,"lastUpdate":1770470435615,
   "displayTitle":"#314 朱楼起、铁幕落：…","displaySubtitle":"声东击西"}, …6 条]}
```

7 条进度按 `lastUpdate` 倒序（真人真实续播点）：

| lastUpdate | 进度 | 媒体类型 | 书名 / 节目 | 章节定位 |
|---|---|---|---|---|
| 2026-02-07 21:20 | 37.6% | podcast | 声东击西 #314 | 单集，无章节 |
| 2025-12-30 07:23 | 40.3% | podcast | 东腔西调 Vol.131 | 单集，无章节 |
| 2025-12-29 20:52 | 82.0% | podcast | 东腔西调 Vol.135 | 单集，无章节 |
| 2025-12-11 14:13 | 82.7% | book | 五十本好书，一生的通识体系：徐瑾的通识课 | 第41讲 避免上当：钓鱼还是钓愚 |
| 2025-02-19 08:11 | 42.5% | book | 用得上的哲学-徐英瑾 | 第27章 |
| 2024-10-10 08:19 | 10.4% | book | 阶层固化与流动：无限人生书单第八季-严飞 | 01. 反思社会阶层固化的根源 - 《回归故里》 |
| 2024-10-10 07:50 | 30.4% | book | 21世纪伟大电影 / 阿郎 | 02 |

**为什么 `/api/me/*` 读不到**：ABS 的 `/api/me/*` 系列是以 **key 所属用户** 为作用域的（`apiKeys.userId` → `be22d33c…`），无法指定他人；而 `root` 从未生成过自己的 token（`GET /api/users` 返回 root 的 `token` 为 `""`），也没人用 root 登录来发 API key。

**可行替代（按推荐度排序）**：

1. **直接用 `GET /api/users/{rootId}`（推荐，零额外配置）** —— admin 权限的 key 可以读任意用户的 `mediaProgress`，实测已拿到完整 7 条。配合 `GET /api/items/{libraryItemId}` 取书名/章节即可拼出继续卡。**不需要**读数据库，也不需要新 token。
2. 读容器内 SQLite（仅在 API 不可用时兜底）：`/volume5/docker/audiobookshelf/config/absdatabase.sqlite`（容器内 `/config/absdatabase.sqlite`），表名是复数 **`mediaProgresses`**，且 `progress` 与 `libraryItemId` **不在列里**，塞在 `extraData` JSON 里：`{"libraryItemId":"…","progress":0.376…}`。宿主机 `sqlite3` / `python3`（3.34.1）**打不开该库**（见「坑」）。
3. 在 ABS 后台给 `root` 生成 token 后改用 `/api/me/progress`——**不推荐**：需要 root 的密码登录，且引入「token 属于谁」的隐式耦合，收益为零。

### 3. 条目详情（书名 / 作者 / 章节）

```bash
curl -sk -H "Authorization: Bearer $AK" "$B/api/items/e2e0c78c-89e6-46e4-9f91-341fee06f54c"
```

`200`，未加 `?expanded=1` 也有 167 KB（含 `tracks`/`chapters`/`audioFiles`）：

```json
{"id":"e2e0c78c-…","libraryId":"30c8fc96-…","mediaType":"book","addedAt":1726817260923,
 "media":{"duration":86555.615996,
   "metadata":{"title":"21世纪伟大电影","authors":[{"id":"75899107-…","name":"阿郎"}],
               "authorName":"阿郎","series":[{"id":"4785614e-…","name":"32电影电视","sequence":null}],
               "narrators":[],"genres":[],"isbn":null,"language":null},
   "chapters":[{"id":0,"start":0,"end":504.672,"title":"00 发刊词 阿郎"}, …71 条]}}
```

章节定位方式：`media.chapters` 是 `{start,end,title}`（秒），**进度条目本身不带章节名**，需按 `start <= currentTime < end` 客户端算。上面表格里的「第41讲 …」就是这么算出来的。

### 4. 封面

```bash
curl -sk -H "Authorization: Bearer $AK" "$B/api/items/{id}/cover"      # 200
curl -sk "$B/api/items/{id}/cover"                                      # 200，无需认证
curl -sk -H "Authorization: Bearer $AK" "$B/api/items/{id}/cover?width=300"   # 200，6248 B
```

响应头：`content-type: image/webp`、`cache-control: private, max-age=86400`，实测 400×225 WebP（9074 B）。`?width=` 有效。

**重要：该端点无认证也能取图**（连测 3 次均 `200 image/webp`）。前端可直接 `<img src>` 引用，不必经 BFF 代理（若要走代理注意透传 `Content-Type`，扩展名不是 jpg）。

### 5. 库统计

```bash
curl -sk -H "Authorization: Bearer $AK" "$B/api/libraries"
curl -sk -H "Authorization: Bearer $AK" "$B/api/libraries/{id}/items?limit=0"
curl -sk -H "Authorization: Bearer $AK" "$B/api/libraries/{id}/stats"
```

| 库名 | libraryId | mediaType | 条目数 (`total`) | 总时长 | 总大小 |
|---|---|---|---|---|---|
| 1哲学与心理学 | `98bee8c8-edf3-4bcf-85bf-91416ea976b2` | book | **82** | — | — |
| 播客 | `b5dce0c2-5c92-4934-9a14-f2dd5b3fe51c` | podcast | **7** | — | — |
| 2人文与历史 | `30c8fc96-e98c-4921-b905-2b6644803f94` | book | **90** | 4 779 062 s（≈55 天） | 125.8 GB |
| 合计 | | | **179** | | |

`/api/libraries/{id}/stats` 返回 `{largestItems, totalAuthors, authorsWithCount, totalGenres, genresWithCount, totalItems, longestItems, totalSize, totalDuration, numAudioTracks}`。与 SQLite 对账一致：`libraryItems=179`、`books=172`（82+90）、`podcasts=7`、`podcastEpisodes=2925`。

### 6. 直达链接

已验证（均 `200 text/html`，4136 B 的 Nuxt SPA 外壳）：

```
https://audiobook.tinyseven.cc:7777/audiobookshelf/item/{libraryItemId}
https://audiobook.tinyseven.cc:7777/audiobookshelf/library/{libraryId}
https://audiobook.tinyseven.cc:7777/audiobookshelf/          （裸 /audiobookshelf 会 301 补斜杠）
```

**限制：URL 无法指定播放时间点。** 已翻 2.37.1 的 `item-id` 页 chunk（`_nuxt/46fa208.js`），页面**不读任何 `$route.query`**，起始位置只来自登录用户的 `mediaProgress`（`getUserMediaProgress(libraryItemId)`）。所以 `?t=26293` 之类参数无效；直达链接只能「打开这本书」，续播点是自动的——这恰好符合我们的需求。

---

### 7. 搜索（按库 `?q=`）

```bash
curl -sk -H "Authorization: Bearer $AK" "$B/api/libraries/{id}/search?q=存在"
```

- **没有全局搜索**：`/api/search`（`?query=` 与 `?q=` 都试过）一律 404。
- 搜索是**按库**的：`GET /api/libraries/{id}/search?q=关键词` → 200，响应按类型分桶：
  `book[]` / `podcast[]` / `episodes[]` / `authors[]` / `narrators[]` / `series[]` / `tags[]` / `genres[]`。
- 每一桶的元素是 `{"libraryItem": {...}}`；书名、作者在 `libraryItem.media.metadata`
  （`title` / `authorName` / `seriesName` / `publishedYear`），`libraryItem.id` 用来拼直达链接。
- 播客命中的是**单集**（`episodes[]`），但 `media.metadata.title` 给的是**节目名**，
  `episodeTitle` 实测为 `null`。要单集标题得再拉一次详情（见 §3）。
- 中文关键词可用：实测「存在」「战争」「三体」都有命中。
- 查不到时返回**空桶**而不是 404；一个库挂了不影响其它库 → 搜索必须按库并发、分别容错。

### 写接口：这台机器上写不了（2026-10-21 实测）

- **没有 API 文档**：`/api/docs`、`/api/openapi.json`、`/api/swagger.json`、`/api-docs` 全部 404。
- **没有「改别人进度」的路由**：`/api/users/{id}/mediaProgress`、`/api/users/{id}/progress`、
  `/api/me/items/{id}/progress`、`/api/mediaProgress` 全部 404。
- 唯一能写的进度接口是 `/api/me/progress`，但它是「key 主人视角」——
  现在的 key 属于 tinyseven，而真人在 root 账号上听书。
  **写 tinyseven 的进度对首页没有任何意义**（首页读的是 root 的 `mediaProgress`）。
- 要写 root 的进度，只能给 root 单独生成 token（需要 root 密码登录），
  这是换凭据的决定，另开记录。

**结论**：这一版不做 Audiobookshelf 的写工具。

## 字段对照

进度条目（`GET /api/users/{id}` → `mediaProgress[]`）：

| 语义 | 实际字段 | 样例值 | 备注 |
|---|---|---|---|
| 条目 ID（拼直达链接用） | `libraryItemId` | `e2e0c78c-89e6-46e4-9f91-341fee06f54c` | 用于 `/audiobookshelf/item/{id}` 与 `/api/items/{id}` |
| 媒体类型 | `mediaItemType` | `book` / `podcastEpisode` | 与 `GET /api/items/{id}` 的 `mediaType`（`book`/`podcast`）不是一回事 |
| 当前播放位置 | `currentTime` | `26293.098` | **秒**（浮点），不是毫秒 |
| 总时长 | `duration` | `86555.615996` | 秒；可能为 0，需回落到 `media.duration` |
| 进度比例 | `progress` | `0.3037711383304705` | 0–1 浮点，**不是百分数**，显示时 ×100 |
| 最后更新时间 | `lastUpdate` | `1728517803853` | **epoch 毫秒** |
| 开始时间 | `startedAt` | `1728467094047` | epoch 毫秒 |
| 听完标记 | `isFinished` | `false` | 布尔（DB 里是 0/1） |
| 是否隐藏 | `hideFromContinueListening` | `false` | true 的条目应从继续卡剔除 |
| 完成时间 | `finishedAt` | `null` | 毫秒或 null |
| 播客单集 ID | `episodeId` | `f06d45a7-deeb-40f3-b127-26fed1a85c56` | 书籍为 `null` |
| 展示标题 | `displayTitle` | `#314 朱楼起、铁幕落：…` | **仅播客有**；书籍取 `media.metadata.title` |
| 展示副标题 | `displaySubtitle` | `声东击西` | 仅播客（节目名） |
| 电子书进度 | `ebookProgress` / `ebookLocation` | `0` / `null` | 未使用 |

媒体元数据（`GET /api/items/{libraryItemId}`）：

| 语义 | 实际嵌套路径 | 样例值 | 备注 |
|---|---|---|---|
| 书名 | `media.metadata.title` | `21世纪伟大电影` | |
| 副标题 | `media.metadata.subtitle` | `null` | 常空 |
| 作者（结构化） | `media.metadata.authors[].name` | `["阿郎"]` | 数组，可能空 |
| 作者（拼接串） | `media.metadata.authorName` | `阿郎` | 直接可显示 |
| 丛书 | `media.metadata.series[].name` / `.sequence` | `32电影电视` / `null` | |
| 章节名 | `media.chapters[].title` | `00 发刊词 阿郎` | 配合 `start`/`end`（秒）自行定位 |
| 单集标题（播客） | `media.episodes[]`（需 `?expanded=1`） | — | 本次未展开，进度条目已自带 `displayTitle` |
| 封面路径 | `media.coverPath` | `/audiobooks/2人文与历史/…/cover.jpg` | **不要**用它，用 `/api/items/{id}/cover` |
| 时长 | `media.duration` | `86555.615996` | 秒 |

库（`GET /api/libraries` → `libraries[]`）：`id` / `name` / `mediaType`（`book`|`podcast`）/ `folders[].fullPath` / `displayOrder` / `provider`（`openlibrary`|`itunes`|`google`）。

---

## 坑

1. **`/api/me/*` 是「key 所属用户」的视角，不是「真人」的视角。** 最容易踩的坑：`/api/me/progress` 返回 `{"mediaProgress":[]}`，看起来像「这站没在听书」，实际是 key 属于 `tinyseven`（0 条）而非 `root`（7 条）。判断服务是否「没数据」之前，先 `GET /api/me` 看 key 是谁。
2. **`/api/me/progress?userId=xxx` 不报错，静默忽略参数返回空**——支持 200 空数组，比 403 更有欺骗性。
3. **`/api/users/{id}/items-in-progress` 与 `/api/users/{id}/progress` 都是 404**，不是权限拒绝。别在这两个路径上做重试。
4. **`/api/users/{id}/listening-sessions` 不等于进度。** 它给的是 385 条历史流水（`startTime`/`currentTime`/`timeListening`/`date`），同一本书会重复多条；用它做继续卡会取到「已听完的旧会话」。续播点必须走 `mediaProgress`。
5. **网页在子路径 `/audiobookshelf`。** 根路径 `/item/{id}` 也返回 `200` + 同一份 SPA 外壳（`base href="/audiobookshelf/"`），但前端路由对不上，等于白屏。直达链接一定要写全 `/audiobookshelf/item/{id}`。
6. **`items?limit=0` 的 `limit` 被忽略**，仍然把 82/90 条 `results` 全塞回来（响应体巨大）。要计数只看 `total`，不要 `len(results)`，也别指望 `limit=0` 能瘦身。真正的瘦身参数是 `minified=1`（能去掉 `tracks` 等）。
7. **`GET /api/items/{id}` 不带 `?expanded=1` 也有 167 KB**（`tracks` + `audioFiles` 全量）。只要书名和章节的话没有更轻的端点，建议在 BFF 里缓存或按需截断。
8. **封面是 `image/webp` 且无认证可读。** 别按 `.jpg` 存文件、别假设需要 token、别硬编码 `Content-Type: image/jpeg`。
9. **宿主机 `sqlite3`（3.34.1）打不开 ABS 库**：`malformed database schema (update_library_items_author_names_on_book_authors_insert) - near "ORDER": syntax error`。容器内 `sqlite3` 命令也不存在。若必须读库，用容器内 Node + `NODE_PATH=/app/node_modules` 的 `sqlite3` 模块，并以 `OPEN_READONLY` 打开。
10. **`mediaProgresses` 表字段与 API 不一致**：表里没有 `libraryItemId` / `progress` / `lastUpdate`（只有 `updatedAt`），后两者在 `extraData` JSON 字符串里。照 API 字段写 SQL 会直接报错。
11. **`/api/stats`、`/api/status` 不存在（404）**；健康探测用 `/api/libraries`（无 auth 时 `401`，有 auth 时 `200`）。`/api/healthcheck` 不认 Bearer，返回 `401 Unauthorized`。
12. `apiKeys.lastUsedAt` 恒为 `null`，即使 key 一直在用——别拿它判断 key 是否失效。

---

## 不可用 / 未验证

- **无法通过 URL 指定播放时间点**（已用 bundle 反查确认前端不读 query），续播位置只能依赖登录用户的 `mediaProgress`。
- **未验证**：`root` 的登录密码 / 为 root 生成 API key 的流程（本次全程只读，未登录网页 UI）。
- **未验证**：`/api/items/{id}?expanded=1` 里播客 `media.episodes[]` 的完整结构（本次用进度条目自带的 `displayTitle` 已够用）。
- **未验证**：`/api/libraries/{id}/items` 的分页行为（只测了 `limit=0`，`limit` 被忽略）。
- **不可用**：`/api/me/items-in-progress` 对 root 身份无解（key 无法切换用户）；`/api/users/{id}/items-in-progress`、`/api/users/{id}/progress` 路由不存在。
- 本次未对任何写接口（PATCH/POST/DELETE）做探测，符合只读约束。
