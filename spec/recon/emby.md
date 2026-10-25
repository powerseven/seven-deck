# Emby 接口侦察

> 侦察时间：2026-10-20
> 基址：`https://emby.tinyseven.cc:7777`（自签证书，必须 `curl -k`）
> 认证：`?api_key=0f9c33794a5d4461afb8b363f8618935` 查询参数
> 服务端：Emby `4.9.3.0`，`ServerId` = `d318095040d94e2898f5127eac8fa349`，ServerName `amilys-embyserver`
> 说明：本文件只记录实测事实。所有 curl 均在本机直连公网域名执行。响应样例中的长文本已截断，字段名与类型保持原样。

## 可用能力

### 1. 服务身份（免认证）

```bash
curl -sk "https://emby.tinyseven.cc:7777/System/Info/Public"
```

```json
{"LocalAddresses":[],"RemoteAddresses":[],"ServerName":"amilys-embyserver","Version":"4.9.3.0","Id":"d318095040d94e2898f5127eac8fa349"}
```

`Id` 就是后续直达链接要用的 `serverId`。注意 `/System/Info/Public` 的 `ServerName` 是小写 `amilys-embyserver`，而 Web 页面标题显示 `amilys-Media Serverserver`——展示名不要从这里取。

同一接口的认证版本（要 key，返回完整信息）：

```bash
curl -sk "https://emby.tinyseven.cc:7777/emby/system/info?api_key=$K"
```

→ `200`，多出 `OperatingSystem: "Linux"`、`HasPendingRestart: false`。无 key 访问返回 `401`。

### 2. 用户列表

```bash
curl -sk "https://emby.tinyseven.cc:7777/Users?api_key=$K"
```

返回 **4 个用户**（数组，非包装对象）：

| Name | Id | LastActivityDate | LastLoginDate | DateCreated |
|---|---|---|---|---|
| `ghost` | `0426561841d2462f8c6618e13213a004` | `2026-09-29T12:14:43.7407211Z` | `2025-11-23T13:43:29Z` | `2024-09-18T15:34:31Z` |
| `grace` | `bbfba93ad4ad472ab4d311130ad7b0f7` | `2026-06-28T03:28:22.2019069Z` | `2026-06-20T07:39:23Z` | `2026-06-20T07:34:48Z` |
| `kiwi` | `5eb30d12b24a4cf6b2d987b27b4d2b91` | `2026-09-04T06:53:57.8508480Z` | `2026-08-16T16:48:17Z` | `2026-08-11T09:48:52Z` |
| **`tinyseven`** | **`01d7cb83469b4f868bc76b7ec9e2d9b2`** | **`2026-10-17T00:55:50.6817391Z`** | `2026-09-08T16:42:27Z` | `2024-09-17T03:16:46Z` |

**真人主账号 = `tinyseven`，`Id` = `01d7cb83469b4f868bc76b7ec9e2d9b2`。** 判据：`LastActivityDate` 最新（侦察日为 10-20，该账号 10-17 有活动，其余都落后一个多月），且 `DateCreated` 最早（2024-09-17，服务器初始账号）。

`ghost` 的 `LastActivityDate`（09-29）比 `kiwi`（09-04）新，单看时间会误判；必须叠加"创建最早 + 名字是本人常用 ID"。另外 `/Sessions` 里只有 `tinyseven` 有真实客户端会话（`DeviceName: "PKH110"`, `Client: "Emby for Android"`），可作第二判据。

4 个账号的 `HasPassword` 都是 `true`；`IsDisabled` 字段不存在（返回 `null`），不能用它筛"启用中"。

### 3. 继续观看（核心）

```bash
curl -sk "https://emby.tinyseven.cc:7777/Users/01d7cb83469b4f868bc76b7ec9e2d9b2/Items/Resume?Limit=10&MediaTypes=Video&api_key=$K"
```

**非空**，`TotalRecordCount: 24`，本次取回 10 条。真实响应第一条（原文，未删字段）：

```json
{
  "Name": "第2期（四）：大鹏回应张踩铃戏份一剪梅",
  "ServerId": "d318095040d94e2898f5127eac8fa349",
  "Id": "1811422",
  "RunTimeTicks": 73618400000,
  "IndexNumber": 8,
  "ParentIndexNumber": 2,
  "IsFolder": false,
  "Type": "Episode",
  "ParentLogoItemId": "1180080",
  "ParentBackdropItemId": "1180080",
  "ParentBackdropImageTags": ["2aa60e1f91d72c1b483627d0a7900234"],
  "UserData": {
    "PlayedPercentage": 30.808928202731927,
    "PlaybackPositionTicks": 22681040000,
    "PlayCount": 0,
    "IsFavorite": false,
    "Played": false
  },
  "SeriesName": "喜剧之王单口季",
  "SeriesId": "1180080",
  "SeasonId": "1811405",
  "SeriesPrimaryImageTag": "5d993943b20542eff03539d3326e49c0",
  "SeasonName": "季 2",
  "ImageTags": { "Primary": "aab4f8725e589629a5307f934c3c5f1a" },
  "BackdropImageTags": [],
  "ParentLogoImageTag": "35bfce43c5ead6802fe16f976e976ed8",
  "MediaType": "Video"
}
```

电影条目（`Type: "Movie"`）没有 `SeriesName` / `SeriesId` / `SeasonId` / `ParentIndexNumber` / `IndexNumber` / `SeriesPrimaryImageTag` 这些键（不是 `null`，是**整个键缺失**）。

**列表接口不含"最近播放时间"。** `UserData` 里只有 `PlayedPercentage`、`PlaybackPositionTicks`、`PlayCount`、`IsFavorite`、`Played`——没有 `LastPlayedDate`。加 `Fields=LastPlayedDate`、`Fields=UserData`、`Fields=LastPlayedDate,DatePlayed` 都试过，列表里仍然是 `LastPlayedDate: null`（顶层也没有）。这个字段只在**单条** `/Users/{uid}/Items/{id}` 的 `UserData` 里出现。

**但 Resume 默认就按最近播放时间倒序。** 实测把 24 条逐条查 `/Users/{uid}/Items/{id}` 拿到 `UserData.LastPlayedDate`，顺序完全单调递减（`2026-10-07` → `2026-09-28` → `2026-09-10` → … → `2024-09-17`），无需二次排序，也无需为了排序多打 24 个请求。

`Limit` 生效，上限没探到（`Limit=1000` 仍返回全部 24）。

### 4. Resume 与 `Filters=IsResumable` 的差异（重要）

```bash
curl -sk "https://emby.tinyseven.cc:7777/Users/$U/Items?Recursive=true&Filters=IsResumable&SortBy=DatePlayed&SortOrder=Descending&Limit=200&api_key=$K"
```

`TotalRecordCount: 37`（`Episode: 25`, `Movie: 12`），比 Resume 的 24 条更多。**Resume 是 IsResumable 的严格子集**（实测 `set(Resume) ⊆ set(IsResumable)`，差集 13 条全部只在 IsResumable 出现）。

多出来的 13 条集中在"同一剧集的非代表集"：例如《权力的游戏》只有 S7:E2 进 Resume，S8:E2 / S7:E7 / S3:E5 / S4:E10 / S2:E9 / S2:E6 / S2:E3 / S1:E8 都只在 IsResumable；《黄子华栋笃笑》只有 S20:E3 进 Resume，S20:E7 / S20:E0 在外。

结论：**Resume 是 Emby 自己做过"每部剧只留一张卡"折叠的列表，正是首页要继续卡的那种列表，应当直接用 Resume。** IsResumable 会给出同一部剧的 8 张重复卡。

`Filters=IsResumable` + `SortBy=DatePlayed` 的两个额外坑：不返回 `LastPlayedDate`（同列表接口限制），且 `SortBy=DatePlayed` 实际排序结果与 Resume 顺序一致但不含 `LastPlayedDate` 字段可校验。

### 5. 图片

```bash
curl -sk -o /tmp/img1.jpg -D - \
  "https://emby.tinyseven.cc:7777/Items/2007359/Images/Primary?maxHeight=300&api_key=$K"
```

```
HTTP/2 200
content-type: image/jpeg
content-length: 63660
```

落地文件 `file` 判定为 `JPEG image data, JFIF standard 1.01, 213x300`——`maxHeight=300` 生效，等比缩放（宽 213）。

四种情况实测：

| 请求 | 状态 | Content-Type |
|---|---|---|
| `?maxHeight=300&api_key=...` | 200 | `image/jpeg` |
| `?maxHeight=300&tag={ImageTags.Primary}&api_key=...` | 200（带 `cache-control: public, max-age=31536000`） | `image/jpeg` |
| `?maxHeight=300`（**完全不带 key**） | 200 | `image/jpeg` |
| `/Items/999999999/Images/Primary?maxHeight=300&api_key=...`（不存在的 id） | **500** | 文本 |

两个必须注意的点：

1. **图片接口对匿名开放**，不传 `api_key` 也能 200 返回。这意味着前端 `<img src>` 可以不带 key，不会把 key 泄漏到 HTML 里。但带 `tag=` 才能拿到 `max-age=31536000` 的强缓存，不带 tag 只有 `cache-control: public`（无 max-age）。
2. **id 不存在时返回 500 而不是 404**，`<img>` 的 `onerror` 必须兜底，否则控制台一片红。
3. 分集自带 `ImageTags.Primary`（实测 24 条视频 = 12 Episode + 12 Movie，**24 条全部都有** `ImageTags.Primary`），不必回退到剧集海报。若某条缺失，回退路径是 `/Items/{SeriesId}/Images/Primary?tag={SeriesPrimaryImageTag}`，实测剧集图 200 / `image/jpeg` / 61418 字节。注意 12 条 Episode 全都有 `SeriesPrimaryImageTag`，12 条 Movie **全都没有**（0/12），电影分支不要引用这个键。

### 6. 直达链接（点开就续播）

**先说结论：`#!/item?id=...` 这种 hashbang 形式无效，别用。**

实测对照（全部在真实已登录浏览器会话里跑，用 Chrome CDP 读最终 DOM）：

| URL | 服务端 | 前端最终落地 |
|---|---|---|
| `/web/index.html#!/item?id=2007359&serverId={sid}` | 200 | **回落到 `/home`**，日志 `appRouter - processing path: /web#!/home` |
| `/web/index.html#/item?id=2007359&serverId={sid}` | 200 | 仍是 home，无详情 |
| `/web/index.html#!/item?id=2007359`（无 serverId） | 200 | 空白页 |
| `/web/item?id=2007359` | **500** `Access to the path '/dashboard-ui/item' is denied.` | — |
| `/web/index.html/item?id=2007359` | **404** | — |
| **`/web/index.html?appstart=item-2007359_{sid}`** | 200 | **直达条目详情页** ✅ |

有效形式的实测证据（`?appstart=item-...`）：

- 最终 URL 变成 `/web/index.html?appstart=item-2007359_d3180...#!/item?id=2007359&serverId=d318095040d94e2898f5127eac8fa349`
- 页面 DOM 里出现 `itemView`，正文含 `夜王 / 6.8 / 2026 / 2小时12分钟 ... 恢复播放 ... 剩余 1小时26分钟`
- 出现 `.btnPlay`，按钮文案是 **「恢复播放」**（说明后端已按 `PlaybackPositionTicks` 定位到 34.8% 处）

再看 `?appstart=play-{id}_{sid}`，这个是直接起播并**自动跳到进度位**：

```bash
curl -sk -o /dev/null -w "%{http_code}\n" \
  "https://emby.tinyseven.cc:7777/web/index.html?appstart=play-2007359_d318095040d94e2898f5127eac8fa349"
```

→ 200。浏览器里落地到 `#!/videoosd/videoosd.html`，`<video>` 元素实测：

```json
{"currentTime":2770,"duration":7968,"paused":true,"src":"blob:https://emby.tinyseven.cc:7777/5cfc37c1-..."}
```

`currentTime` 2770 秒 = `PlaybackPositionTicks` 27703460000 / 10^7 = 2770.346 秒，**精确对上**。`duration` 7968 秒 = `RunTimeTicks` 79663360000 / 10^7。所以 play 形式确实是"点开就在上次的位置"。

`serverId` 可省：`?appstart=item-2007359`（不带 `_sid`）实测也能落到详情页，前端自己补全了 `serverId=d318095040d94e2898f5127eac8fa349`。但**建议仍带上**，多用户/多服务器场景下省一次发现流程。

最终推荐（二选一，都验证过）：

```
详情页（可见"恢复播放"按钮）：
https://emby.tinyseven.cc:7777/web/index.html?appstart=item-{ItemId}_{ServerId}

直接起播并续播（会立刻进全屏播放器，不推荐做卡片默认行为）：
https://emby.tinyseven.cc:7777/web/index.html?appstart=play-{ItemId}_{ServerId}
```

`appstart` 的解析规则来自前端源码（`web/modules/approuter.js` 的 `invokeShortcut`，已实际拉到源码确认）：`item-{id}_{serverId}` / `library-{id}_{serverId}` / `play-{id}_{serverId}`，下划线分隔 id 与 serverId。

### 7. 库容量

```bash
curl -sk "https://emby.tinyseven.cc:7777/Items/Counts?api_key=$K"
```

```json
{"MovieCount":621,"SeriesCount":29,"EpisodeCount":1241,"GameCount":0,"ArtistCount":0,
 "ProgramCount":0,"GameSystemCount":0,"TrailerCount":0,"SongCount":6010,"AlbumCount":510,
 "MusicVideoCount":0,"BoxSetCount":0,"BookCount":0,"ItemCount":0}
```

| 类型 | 数量 |
|---|---|
| 电影 Movie | **621** |
| 剧集 Series | **29** |
| 单集 Episode | **1241** |
| 歌曲 Song | **6010** |
| 专辑 Album | **510** |
| 其他（游戏/预告/书本/合集/音乐视频） | 全 0 |

用 `Recursive=true&IncludeItemTypes=...` 逐个核对，四个数完全一致：

```bash
curl -sk "https://emby.tinyseven.cc:7777/Items?Recursive=true&IncludeItemTypes=Movie&Limit=1&api_key=$K"
# TotalRecordCount: 621
```

`Movie=621 / Series=29 / Episode=1241 / Audio=6010` 一一吻合，`Items/Counts` 可信，**首选它**（一次请求拿到全部，不用 4 次）。`ItemCount: 0` 是无意义的噪声字段，别用。

### 8. 音乐续播

```bash
curl -sk "https://emby.tinyseven.cc:7777/Users/$U/Items/Resume?Limit=10&MediaTypes=Audio&api_key=$K"
```

→ `{"Items":[],"TotalRecordCount":0}`，**空**。

换写法复核，结果是稳定的、可复现的行为：

| 参数 | Total | 类型分布 |
|---|---|---|
| `MediaTypes=Audio` | **0** | — |
| `MediaTypes=audio`（小写） | **0** | — |
| `IncludeItemTypes=Audio` | **0** | — |
| `MediaTypes=Video,Audio` | **112** | Episode 18 / Audio 82 / Movie 12 |
| `MediaTypes=Audio,Video` | 112 | 同上（顺序无关） |

**关键结论：单写 `Audio` 会返回 0 条，但 `Video,Audio` 会返回 82 条 Audio——这是 Emby 4.9.3 的实际行为，不是没有数据。** 该账号确实有 82 条"听到一半"的曲目。

但这 82 条 **`PlaybackPositionTicks` 全是 0，且没有 `PlayedPercentage` 键**：

```json
{"Name":"睡吧","Type":"Audio","Id":"111730","RunTimeTicks":2290000000,
 "UserData":{"PlaybackPositionTicks":0,"PlayCount":0,"IsFavorite":false,"Played":false},
 "Album":"独家记忆 (香港版)","AlbumId":"116900","Artists":["陈小春"], ...}
```

也就是说：**音乐有"继续听"条目，但没有可用的秒级进度**。音频条目出现在 Resume 里更像"最近播放过的曲目"，`PlaybackPositionTicks=0` 意味着点开会从头播。做音乐续播卡时不要把进度条画出来（会是 0%），也不要用它算百分比（没有 `PlayedPercentage` 键，除零）。

顺带一个反例：`MediaTypes=Music` 返回 `TotalRecordCount: 1049`（Episode 4 / Audio 44 / Movie 2，其余被分页截断）——`Music` 不是合法 MediaType，被当成了未知值处理，返回大量无关条目。只用 `Video` / `Audio` / `Video,Audio`。

### 9. 搜索（`SearchTerm`）

```bash
curl -sk "https://emby.tinyseven.cc:7777/Users/$U/Items?Recursive=true&SearchTerm=matrix&IncludeItemTypes=Movie,Episode,Audio&Limit=10&api_key=$K"
```

| 关键词 | 命中（不设类型过滤时） |
|---|---|
| `matrix` | MusicArtist 1 + Movie 2（黑客帝国 / 黑客帝国3） |
| `bbc` | Movie 2（BBC地平线…）+ Studio + Tag |
| `黑客帝国` | Movie 2 |
| `三体` | 0（本库没有这本书） |

两个实测坑：

1. **加了 `IncludeItemTypes` 之后 `TotalRecordCount` 恒为 0**，但 `Items` 确实按类型过滤好了。总数不可用，只能数 `Items` 长度。
2. **服务端是「先取 `Limit` 条、再按类型过滤」**：搜 `bbc` 时 `Limit=10` 最终只出 2 部电影（名额被 Tag/Studio 占掉）。要「最多 N 条媒体」，请求时把 `Limit` 放大、回来自己截断。

中文关键词可用（`黑客帝国` 命中 2 条；库里没有的词返回 0 条，不报错）。
`/SearchHints` 不存在（404），别试。
搜索结果里的 `ProductionYear` 常常是 `null`（本库电影没写年份），别当成 0。

### 10. 写接口（改播放位置 / 已看 / 收藏）

**先找 API 规范，不要猜路由**：Emby 自带两份规范文件，GET 就能拿到：

```bash
curl -sk "https://emby.tinyseven.cc:7777/emby/openapi.json"   # OpenAPI 3.0.1，3.4 MB
curl -sk "https://emby.tinyseven.cc:7777/swagger.json"         # Swagger 2.0，2.5 MB
```

从规范里筛出与「用户状态」相关的写路由（`paths` 共 426 条）：

| 方法 | 路由 | 作用 |
|---|---|---|
| POST | `/Users/{UserId}/Items/{ItemId}/UserData` | 改用户数据：`Played` / `PlaybackPositionTicks` / `PlayedPercentage` / `IsFavorite` / `PlayCount` / `LastPlayedDate` / `Key` / `ItemId` / `ServerId` |
| POST | `/Users/{UserId}/PlayedItems/{Id}` | 标记已看（可带 `DatePlayed`） |
| POST | `/Users/{UserId}/PlayedItems/{Id}/Delete` | 取消已看 |
| POST | `/Users/{UserId}/FavoriteItems/{Id}` | 收藏 |
| POST | `/Users/{UserId}/FavoriteItems/{Id}/Delete` | 取消收藏 |
| POST | `/Users/{UserId}/PlayingItems/{Id}/Progress` | 上报播放进度，**要 `MediaSourceId` 查询参数**，比 UserData 麻烦 |

实测（2026-10-21，对一条在看的剧集）：

- `POST /Users/{uid}/Items/{id}/UserData` body `{"PlaybackPositionTicks": 22681040}`
  → 立刻生效，重读 `UserData.PlaybackPositionTicks` 对得上（误差 0）。
  ticks 是 100ns 为单位，所以秒数 × 1e7。
- `POST /Users/{uid}/PlayedItems/{id}` → `UserData.Played` 变 `true`；
  `POST .../PlayedItems/{id}/Delete` → 变回 `false`。
- `POST /Users/{uid}/FavoriteItems/{id}` → `UserData.IsFavorite` 变 `true`，`/Delete` 变回 `false`。

**用 GET 探路由会得到误导性的 404**：上面这些全是 POST 路由，
拿 GET 去试一律返回「找不到文件」（不是 405），所以「404 = 路由不存在」的推断在这里是错的。
查规范最省事。

**偶尔会返回没有 `UserData` 的条目**（2026-10-21 在 NAS 容器里遇到过一次，
同一时刻用公网地址读是正常的）。这时 `PlaybackPositionTicks` 整个不存在，
**不能当成 0 秒**——预览里写「现在是 0 秒」会让人以为进度被清空了。
工具层遇到这种情况直接报错。

## 字段对照

| 语义 | 实际字段 | 样例值 | 备注 |
|---|---|---|---|
| 条目唯一 id | `Id` | `"1811422"` | 字符串，非 Guid |
| 服务器 id（直达链接用） | `ServerId` | `"d318095040d94e2898f5127eac8fa349"` | 每条 Resume 都自带 |
| 条目类型 | `Type` | `"Episode"` / `"Movie"` / `"Audio"` | 电影无 `SeriesName` 等键 |
| 显示标题 | `Name` | `"第2期（四）：大鹏回应张踩铃戏份一剪梅"` | 电影/单曲都用这个 |
| 所属剧名 | `SeriesName` | `"喜剧之王单口季"` | **电影无此键** |
| 所属剧 id | `SeriesId` | `"1180080"` | 用于回退海报 |
| 季名 | `SeasonName` | `"季 2"` | 中文，可直接展示 |
| 季号 | `ParentIndexNumber` | `2` | 电影无此键 |
| 集号 | `IndexNumber` | `8` | 电影无此键 |
| 总时长 | `RunTimeTicks` | `73618400000` | **100ns 单位**，÷1e7 得秒 |
| 已播位置 | `UserData.PlaybackPositionTicks` | `22681040000` | **100ns 单位**，÷1e7 = 2268.1 秒 |
| 已播百分比 | `UserData.PlayedPercentage` | `30.808928202731927` | 0–100 的 float，非 0–1；**Audio 无此键** |
| 是否看完 | `UserData.Played` | `false` | 注意 `Played=true` 也可能出现在 Resume 里（实测 S1:E10 `Played: true` 仍在列表） |
| 播放次数 | `UserData.PlayCount` | `0` | 与 Resume 是否出现无强相关 |
| 最近播放时间 | `UserData.LastPlayedDate` | `"2026-10-07T08:47:50.0000000Z"` | **仅单条详情有；列表接口取不到** |
| 条目主图 | `ImageTags.Primary` | `"aab4f8725e589629a5307f934c3c5f1a"` | 可能缺失 |
| 剧集海报 | `SeriesPrimaryImageTag` | `"5d993943b20542eff03539d3326e49c0"` | 电影无此键 |
| 图片尺寸限制 | `maxHeight`（请求参数） | `300` | 等比缩放，实测出 213×300 |
| 用户活动时间 | `LastActivityDate`（Users） | `"2026-10-17T00:55:50.6817391Z"` | 顶层字段，用于挑主账号 |
| 库计数 | `MovieCount` / `SeriesCount` / `EpisodeCount` / `SongCount` | `621` / `29` / `1241` / `6010` | `ItemCount` 恒 0，无用 |

## 坑

**1. `/Users/Me` 直接 500，无法用 API key 反查用户**

```bash
curl -sk "https://emby.tinyseven.cc:7777/Users/Me?api_key=$K"
# → 500  "Unrecognized Guid format."
```

带 `X-Emby-Token` 头、带完整 `X-Emby-Authorization: MediaBrowser Client="x", Device="y", ...` 也都是同样 500。这个 key 是管理员 key（能读所有用户的 Resume），但服务端解析不出它"属于谁"。

**正确做法**：不要假设 key 绑定某个用户。先 `GET /Users` 拿列表，按 `LastActivityDate` 最大 + `DateCreated` 最早挑主账号，把 `Id` 落进 `.env`（如 `EMBY_USER_ID`）。`Resume` 必须显式带 `{uid}`。

**2. `#!/item?id=` 直达链接是死的，服务端还返回 200 骗人**

`/web/index.html#!/item?id=...` 服务端给 200，但前端路由解析成 `/web#!/home` 直接回首页——**HTTP 状态码完全看不出问题**，必须用浏览器读 DOM 才发现。同源的 `/web/item?id=` 更糟：500 且响应体是 `Access to the path '/dashboard-ui/item' is denied.`（把内部路径 `/dashboard-ui/` 泄漏出来了，别把这段展示给用户）。

**正确做法**：用 `?appstart=item-{id}_{serverId}`，已实测直达详情且带"恢复播放"。

**3. Resume 列表没有 `LastPlayedDate`，加 `Fields` 也拿不到**

`Fields=LastPlayedDate` / `Fields=UserData` / `Fields=LastPlayedDate,DatePlayed` 三种写法在 `Resume` 和 `Users/{uid}/Items` 上都返回 `null`。只有 `/Users/{uid}/Items/{id}` 单条详情里 `UserData.LastPlayedDate` 有值。

**正确做法**：不要为了拿时间戳去打 N+1（24 条 = 24 个请求）。Resume 本身已按该时间倒序，`items[0]` 就是最近在看的。只有详情页要显示"上次看到 X 月 X 日"时才拉单条。

**4. 单写 `MediaTypes=Audio` 返回 0，写 `Video,Audio` 却返回 82 条 Audio**

同一个用户、同一时刻，`MediaTypes=Audio` → 0 条，`MediaTypes=Video,Audio` → 82 条 Audio（`IncludeItemTypes=Audio` 也是 0）。这是 4.9.3 的过滤怪癖，不是数据为空。

**正确做法**：要音频就请求 `MediaTypes=Video,Audio` 然后在客户端按 `Type` 分流。别信"单类型过滤"。

**5. Audio 条目 `PlaybackPositionTicks` 恒 0 且无 `PlayedPercentage`**

82 条音频无一例外。若前端按 `PlayedPercentage / 100` 画进度条会显示 0%，按 `PlayedPercentage` 直接读会 `KeyError`。

**正确做法**：Audio 分支不画进度、不算百分比，只展示"最近在听"。

**6. `Played=true` 的条目也会出现在 Resume 里**

实测 `1975653`（西部世界 S1:E10）`UserData.Played: true` 但 `PlaybackPositionTicks: 2141680000`（3.9%）、仍在 Resume 第一位附近。

**正确做法**：不要用 `Played` 过滤 Resume，那是 Emby 自己的判断结果；只在展示层用它决定是否显示"已看完"角标。

**7. 图片对匿名开放，且坏 id 返回 500 而非 404**

不带 `api_key` 也能 200 拿到图；`/Items/999999999/Images/Primary` 返回 **500**。

**做法**：前端 `<img>` 不必带 key（不泄漏 token），但必须写 `onerror` 兜底，否则库里条目被删后整页一片 500。

**8. `Items/Counts` 的 `ItemCount` 恒为 0**

看了会以为"库是空的"。其余 5 个分类型字段都是准的（已与 `Recursive` 查询逐一对过）。只用分类型字段。

## 不可用 / 未验证

- **`/Users/Me` 不可用**，500 `Unrecognized Guid format.`。已确认不是 header 写法问题（`api_key` / `X-Emby-Token` / `X-Emby-Authorization` 全试过）。因此"用 key 自动识别当前用户"这条路断了，必须显式配置 `userId`。
- **Resume 无 `LastPlayedDate`**，列表级时间戳取不到。替代：Resume 顺序即时间倒序（已用 24 条全量校验单调递减）。
- **`Shows/NextUp` 返回 0 条**（`/Shows/NextUp?UserId={uid}&Limit=3` → `{"Items":[],"TotalRecordCount":0}`）。"看完自动推下一集"这条能力在本库当前数据下**无法验证**，不确定是库结构问题还是该账号所有剧都没有"下一集"。
- **`PlaybackInfo` / 直链播放流未做端到端验证**。`POST /Items/{id}/PlaybackInfo?UserId=...` 返回 200 且含 `MediaSources`、`Chapters`（8 个章节点），但未去拉 `.m3u8` / `stream` 实际字节。本次只验证到"Web 播放器能起播并跳到 2770 秒"这一步。
- **音频进度不可用**（`PlaybackPositionTicks` 全 0）。"音乐续播进度"这条需求在本服务上做不出来，只能做"最近在听"。
- **`SeriesName` 缺失时的兜底未验证**：所有 Episode 都有 `SeriesName`，没造出缺失样本。
- **未测多用户并发**：`ghost` / `grace` / `kiwi` 三个账号的 Resume 全为 0 条，无法验证"切用户后 Resume 是否正确隔离"。
- **未验证 key 是否会过期**：本次全程未出现 401，但也没有跨天实测。

## 手记 · 音乐全文搜索（2026-10-25，decisions/0041 实测）

一句话点歌接 Emby 歌库时踩出的实测事实：

- **`/Users/{uid}/Items` 这版 Emby 不干活**：无论带不带 `IncludeItemTypes=Audio`、
  `searchTerm`、`ArtistIds`，恒返回同一批 **10 个 `CollectionFolder`**
  （电影片、记录片（剧集）、剧集（国内）、演唱会、播放列表、合集…），
  条件参数全部被无视。`/Artists?searchTerm=…` 反而正常。
- **能干活的是 `/Items` 端点**（带 `UserId` + `Recursive=true`）：
  `IncludeItemTypes=Audio&searchTerm=X` 返回真实曲目（Type=Audio），
  `ArtistIds=<歌手id>&SortBy=SortName` 返回该歌手全部歌。换端点后
  「爱在西元前」→ 1 首精确命中，「周杰伦」→ 12 首真歌。
- 本机没有《American Collection》这类带引号的英文标题可作负样本：
  全文搜「american」命中 Green Day《American Idiot》等真歌，说明
  端点换对后词面即真实匹配；previouse 版全噪声是端点问题，不是数据问题。
