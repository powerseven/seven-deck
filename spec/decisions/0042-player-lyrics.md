# 0042 · 播放器歌词：Emby 音源内嵌 LRC，播放条上逐行显示

日期：2026-10-25 状态：已实施
前置：[0039](0039-inpage-player.md)（播放器代理）

## 背景

歌已经在页内播了（0039/0040/0041），但歌词还得切去别的应用看。
数据其实就在库里：实测音频 FLAC 内嵌 **Subtitle 流**（Codec=`lrc`
带时间轴、`text` 纯文本），不需要接任何外部歌词服务。

## 决定

1. **数据来源只认库内嵌歌词**：`/Users/{uid}/Items?Ids=…&Fields=MediaSources`
   找 `Subtitle/lrc` 字幕流，经通用字幕端点
   `/Videos/{id}/{ms}/Subtitles/{idx}/Stream.lrc` 取回（实测 200；
   `/Audio/{id}/lyrics` 那条 ffmpeg 路在这版 Emby 上 500，不用）。
2. **API**：`GET /api/player/emby/{ref}/lyrics` → `{"ok":true,"lines":[[秒,一句],…]}`
   （LRC 在后端解析成行；多时间戳一行按多个起点展开）。
   ABS 是说话的，直接回空行不显示。拿不到/没内嵌 → `lines: []`，
   页面不显示歌词区，如实不猜。

## 被否方案

- **接外部歌词 API（网易云/QQ）**：多一个外部依赖、版权泥潭，还得
  往 commit message 以外的地方写一张 key；而且库里已经有词，纯多余。
- **`/Audio/{id}/lyrics` 官方歌词端点**：实测走 ffmpeg 500（recon 已留）。
- **纯文本歌词**：库里 text 轨没有时间轴，体验差一截；有 lrc 就用 lrc，
  没有就不显示，不做降级合成。

## 后果

- Emby 歌开播时歌词盖在播放条上方，当前行加亮并自动滚；「词」按钮可收起。
- 库里没内嵌歌词的歌不受影响（按钮不出现）。
- 测试基线 231。
