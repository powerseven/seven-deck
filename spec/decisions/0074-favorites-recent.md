> **编号说明（2026-11-29）**：本记录编号保留不变。另有历史 SSO 记录曾用同一编号，已顺延为 [0081](0081-subpath-app-host-matching.md)。

# 0074 · 收藏与最近播放：只写 deck 本地账

日期：2026-11-12 状态：已实施
前置：[0072](0072-music-page.md)、[0043](0043-player-history.md)（播放历史）、[0008](0008-write-tools.md)

## 背景

音乐页需要「我的收藏」和「最近播放」。最近播放已有 `plays.log`（0043）；
收藏没有。Emby 自己有 Favorites，但写它属于改上游状态。

## 决定

1. **收藏只存 deck 本地** `.data/favorites.json`，按 `user id` 分开，
   每条只留 `ref/title/sub/image`。**不写 Emby**——与 0039「播放不改上游状态」
   同一口径，避免两边对不上、也避免拿管理员 key 改到别人头上。
2. 接口：
   - `GET /api/music/favorites`
   - `POST /api/music/favorites {ref,on,title,sub,image}`（**绝对值**，重复调用结果一致）
   - `GET /api/music/recent?limit=` 复用 `plays.tail()`，只取 `src=emby`
3. 页面：侧栏「我的收藏」「最近播放」，播放条加 ♥ 按钮即时切换。
4. 写入是本地文件、幂等、无外部副作用，因此不走 0008 的「预览 → 确认」流程；
   但仍然是「只增改自有数据」，不删除任何媒体。

## 被否方案

- **写 Emby 的 Favorites**：需要管理员 key，且 `/Users/{id}/FavoriteItems` 只能
  改 key 主人的收藏（与 0039 记进度踩过的坑同源），多人场景会串号。
- **把收藏塞进播放历史文件**：两本账语义不同，混在一起后「最近在听」会被收藏污染。
- **收藏存浏览器 localStorage**：换设备/换浏览器就丢，且与「一人多设备」的
  使用方式冲突。
