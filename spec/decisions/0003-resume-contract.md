# 0003 · 继续卡的数据格式

- 状态：已采纳
- 日期：2026-10-20
- 分类：数据格式

## 问题

Emby、Audiobookshelf、Calibre 三个服务对「我上次看到哪」的表达完全不同：
Emby 用 100ns 的 `PlaybackPositionTicks`，ABS 用秒 `currentTime` + 0–1 的 `progress`，Calibre 根本没有进度。
如果让前端分别处理三套字段，每加一个服务就要改前端。

## 决定

所有适配器把结果统一成同一个 `ResumeItem`，前端只认这一种格式：

```python
ResumeItem:
  source: str        # "emby" | "abs"
  kind: str          # "video" | "audio"
  title: str
  subtitle: str      # 剧集信息 / 作者 / 章节
  image_url: str|None
  progress: float|None   # 0..1，None = 该服务不提供
  position_sec: float|None
  duration_sec: float|None
  deep_link: str     # 必须落到条目本身
  is_finished: bool
```

**三条硬规则：**

1. `progress is None` 时前端不画进度条，不显示百分比。**禁止用 0 代替未知**——Emby 音频的 `PlaybackPositionTicks` 恒为 0，当成 0% 会误导。
2. `deep_link` 必须直达条目。Emby 用 `?appstart=item-{id}_{serverId}`（`#!/item?id=` 实测回落首页），ABS 用 `/audiobookshelf/item/{id}`。
3. 单个条目取详情失败 → 跳过该条，不阻塞整组。

## 卡片数量：每类只出一条（2026-10-20 修订）

初版把所有停在半途的条目都塞进 `resume`（实测 34 条），首屏变成一面墙，反而看不出重点。
需求方明确要求：**按「服务 × 媒体类型」分组，每组只显示最近的一条。**

- 类别定义：`emby/video`、`emby/audio`、`abs/audio`，最多 3 张卡。
- 各服务的列表本身已按最近时间倒序（Emby `Items/Resume` 实测单调递减，ABS 按 `lastUpdate`），
  所以取每组第一个即可，不需要二次排序，也不需要为排序打 N+1 请求。
- 简报里的「N 个内容停在半途」统计的是**全部带进度的条目**，不是卡片数。两者独立。
- `emby/audio` 仍进卡片（作为「最近在听」），但 `progress=None` → 不画进度条，
  且**不计入**「停在半途」的统计。

## 备选方案与为什么没选它

**只做 Emby**
没选它，因为：有声书是用户真实使用时长最长的内容之一（ABS 385 条播放会话），砍掉等于首页最没用。

**用 Emby 的 `Filters=IsResumable` 而不是 `Items/Resume`**
没选它，因为：`IsResumable` 有 37 条，同一部剧会出现 8 张重复卡；`Resume` 是 Emby 已折叠成「每剧一张」的 24 条，正是首页要的那种列表。实测差集 13 条全在同剧非代表集。

**前端各自对接**
没选它，因为：字段名泄漏到页面，加服务要改两处，且无法在 BFF 统一做降级。

## 后果

- 换来：加服务只写一个适配器；前端零服务知识；`progress=None` 的语义清晰。
- 让渡：`ResumeItem` 无法表达服务特有信息（如 Emby 的 `SeasonId`）。需要时放进 `raw_extra`，前端不读。
- 让渡：每类只出一条意味着用户看不到「第二部在看的剧」。这是刻意的——首页给重点，
  完整列表属于服务本身。如需展开，后续加「查看全部」而不是把首页铺满。
- 已知空缺：Calibre 书籍无法进入继续卡（无进度数据）。这一类只出现在简报统计里，见 `0002`。
