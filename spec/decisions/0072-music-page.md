> **编号说明（2026-11-29）**：本记录编号保留不变。另有历史 SSO 记录曾用同一编号，已顺延为 [0079](0079-emby-web-sso-not-pursued.md)。

# 0072 · 独立音乐页 `/music`：库浏览 + 复用既有播放器

日期：2026-11-11 状态：已实施
前置：[0039](0039-inpage-player.md)（页面内播放器）、[0040](0040-page-player-queue.md)（队列）、
[0042](0042-player-lyrics.md)（歌词）、[0043](0043-player-history.md)（播放历史）、
[0050](0050-player-response-shape.md)（响应形状）、[0005](0005-internal-vs-public.md)（取数/输出地址分离）

## 背景

首页的播放条已经能听歌（0039–0044），但**没有「看库」的地方**：只能从首页卡片点进去播，
没法按专辑/艺人浏览，也没有搜索。日常想「挑一张粤语老专辑听」只能开 Emby。

调研了 Navidrome、Feishin、Sonora、Musly 等开源方案：它们要么要求另建一套音乐索引
（与 Emby 双份维护），要么是独立桌面/移动客户端，无法嵌进七小站。结论是**在 deck 内做
一个独立页**，后端复用 Emby 适配器，播放复用 0039/0050 的 `/api/player/...`。

## 决定

1. **新增独立页 `/music`**，不改造首页。`main.py` 注册 `GET /music` 返回
   `web/music.html`（`FileResponse`），并加入「HTML 不缓存」名单。
2. **只读 API 四个**，全部走登录门（`_current_user`，未登录 401）：
   - `GET /api/music/albums?sort=SortName|DateCreated|ProductionYear&limit&start`
   - `GET /api/music/artists?limit`
   - `GET /api/music/albums/{id}` → 专辑元信息 + 曲目表（碟号+轨号排序）
   - `GET /api/music/artists/{id}/albums`
   - `GET /api/music/search?q=&limit`（复用 0041 的 `music_search`）
3. **字段不出适配器**（硬规则 2）。`adapters/emby.py` 新增
   `music_albums` / `music_artists` / `music_album` / `music_artist_albums`，
   只回内部形状：`ref / title / sub / year / image / count / tracks[]`。
   页面不认识任何 Emby 原始字段名。
4. **播放仍然只走 `/api/player/...`**（0039/0050）。页面拿到的 `ref` 直接拼
   `/api/player/emby/{ref}/1`，`resolve` 白名单里没有上游地址与令牌。
5. **封面用 `emby_public`**，不带 `api_key`（与首页 `normalize()` 的做法一致）。
6. **深/浅色跟随系统**：CSS 变量 + `prefers-color-scheme`，页面上可手动锁
   `auto / light / dark`，存 `localStorage['deck.music.theme']`。不引入外部字体/图标。
7. **不引入构建链**（硬规则 1）：`web/music.html` 单文件，内联 CSS/JS，
   符合 0055 的 CSP（`script-src 'self' 'unsafe-inline'`）。
8. 页面能力：最近添加/全部专辑/艺人、专辑详情、搜索、播放/暂停/上一首/下一首、
   随机、单曲循环、队列抽屉、歌词滚动、音量、播放历史上报。

## 被否方案

- **部署 Navidrome + Feishin**：需要第二次索引同一批文件，标签/封面/歌单都要两处维护；
  Feishin 是独立客户端，不能嵌进七小站，还会多一套账号。
- **改造首页成为音乐优先**：首页是「驾驶舱」，影视/书/服务都在上面；音乐只占一块，
  改成音乐优先会牺牲其他入口。独立页互不影响。
- **前端直连 Emby 取数**：会把 `EMBY_API_KEY` 送进浏览器，且外网要绕一圈公网，
  违反 0005 与 0039 的「令牌不出后端」。
- **用 Jellyfin/Emby 自带 Web UI 嵌 iframe**：CSP `frame-ancestors 'none'` 且体验不统一，
  与「简洁好用」的目标相悖。
- **播放列表读写**：本期只做只读浏览与播放；建/改歌单涉及写操作，按 0008 需要预览与
  `writes.log`，留到 P2 单独设计。

## 验证

- `uv run pytest -q` 全绿（新增页面不改变既有行为）。
- 手工：登录后 `/music` 能列专辑、进专辑、点歌播放；深浅色切换即时生效；
  未登录访问 `/api/music/*` 返回 401。
