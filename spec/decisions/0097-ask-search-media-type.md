# 0097 · 首页问答：搜索带上媒体类型，结果按类型过滤

- 日期：2026-12-07
- 状态：已实施（本地提交，待主人验收）
- 交叉链接：[0007](0007-search-tools.md)（跨库搜索）、[0009](0009-page-ask.md)（页面提问入口）、[0010](0010-llm-ask.md)（LLM 兜底）、[0020](0020-phase3-semantic-search.md)（语义搜索）、[0021](0021-semantic-hybrid-fast-path.md)（语义快路）、[0096](0096-ask-nl-search-keywords.md)（关键词提取）

## 背景

主人问「二战的电影」，回复却给了 `环球地理Global Geography（有声书｜播客）` 和 `/pod/#/show/...` 链接；PR #19 修好「关于二战的电影」的关键词提取后仍是同样结果：关键词「二战」被拿去跨库搜索，**「电影」这个类型限定在检索层被丢掉了**。

`parse_intent()` 把这类问法认成 `kind=search, soft=True`，`_reply_search_cards()` 调 `search_all("二战")`；`search_all()` 同时搜 Emby（视频/音乐）、ABS（有声书/播客）、Calibre（电子书）并跑 WeKnora 语义检索。语义命中一部二战相关播客是完全可能的，但用户问的是电影，类型不对就不该当结果。

## 决定

### 1. 意图里同时带 `keywords` 和 `media_type`

`parse_intent()` 的 search 意图（显式「搜 X」与自然问法两条路）从**原句**识别媒体类型，放进 `media_type`；没有类型词时为 `None`。关键词提取原样保留，两者并存。

| 类型词 | `media_type` |
|---|---|
| 电影、影片、片子、电视剧、纪录片、剧集、剧 | `video` |
| 书、小说、电子书 | `book` |
| 有声书、有声读物、播客、音频 | `audio` |
| 音乐、歌曲、专辑、歌 | `music` |

- 复合词按最长匹配：「有声书」是音频，不会被拆成「书」；「电视剧」是视频。
- 一句里出现多个类型词时取**最后**一个：中文中心词通常在后面（「小说改编的电影」→ 电影，「电影里的音乐」→ 音乐）。
- 「听」只在没有类型名词时算音频提示；「好听」「听说」「听到」不算。
- 单字「歌」在「诗歌」「歌手」「歌唱」里不算音乐。

### 2. `_reply_search_cards()` 按类型限定检索与结果

类型 → 库与允许的 `SearchHit.kind`：

| `media_type` | `source` | 允许的 `kind` |
|---|---|---|
| `video` | `emby` | `video` |
| `book` | `calibre` | `book` |
| `audio` | `abs` | `audio` |
| `music` | `emby` | `audio`、`music`（Emby 的音乐条目就是 `Audio`） |

1. 每次 `search_all()`（整句与后续关键词）都带上 `source`，不搜无关的库；
2. 返回的 hits（字面 + `search_semantic`/WeKnora 命中）再按 `source` 与 `kind` 过滤一遍；
3. **过滤后为空算零命中**，继续试下一个关键词；全部为空时如实说「没搜到「原句」的类型」，提示换说法/换关键词，**不拿别的类型凑数**；
4. 确有同名的其它类型时只附一句「库里倒是有别的类型：…」，不输出它们的资源卡；
5. 成功时类型标签与命中一致：Emby 音乐条目标「音乐」、ABS 播客标「播客」、有声书标「有声书」、视频标「影音」、电子书标「电子书」。

### 3. 对外契约不变

只改 `ask.py` 内部：`parse_intent()` 多一个内部字段，`_reply_search_cards()` 多一个可选参数。`/api/ask` 的响应形状、MCP `search_library` 工具签名、首页 UI 都不动。

## 被否的方案

- **取消关键词提取、只按整句搜**：PR #19 解决的问题还在（整句永远零命中），而且类型限定仍在语义层丢失。
- **把类型词拼进检索词（「二战 电影」）**：Emby 的 `SearchTerm` 与 Calibre 的 `LIKE` 都是子串匹配，加上「电影」只会更容易零命中。
- **只在展示层扔掉不对的卡片**：检索仍然跨库跑、语义命中仍会挤掉正确结果，且「没搜到」的判断会出错。
- **给 `search_all()` 加 `kind` 参数并改适配器**：`kind` 是跨库统一后的字段，不是上游查询条件；`source` 参数已存在，足以表达「搜哪个库」。改 MCP 工具契约影响面更大。
- **只信 `source` 过滤**：语义索引回填的 source/kind 来自标题解析，仍可能错；必须再按 `kind` 核一遍。

## 兼容性与影响

| 位置 | 变更 | 兼容性 |
|---|---|---|
| `src/seven_deck/ask.py` `parse_intent()` | search 意图多带 `media_type` | `query`/`soft`/`keywords` 不变；内部字段 |
| `src/seven_deck/ask.py` `_reply_search_cards()` | 新增可选 `media_type`，按 source/kind 过滤 | 不传时行为与 0096 一致 |
| `src/seven_deck/ask.py` `search_media_type()`、`_hit_type_label()` | 新增 | 纯规则，无新依赖 |
| `tests/test_ask_search_type_filter.py` | 新增回归测试 | 不改既有测试 |

## 验证

- `uv run ruff check src tests`：All checks passed。
- `uv run pytest -q`：705 passed（基线 692 + 本次新增 13 条）。
- 新增测试覆盖：「二战的电影」「关于二战的电影」的意图同时带 `keywords=["二战"]` 与 `media_type=video`；mock `search_all` 返回 video+audio+book 混合命中时只出 video 卡、回复无 `/pod/`；播客/有声书、书/小说、音乐三类各自只保留对应类型；没说类型时仍跨库不过滤；类型过滤后为空时提示正确且不出错误卡片；两条 `/api/ask` 起服冒烟（有结果 / 无结果）验证页面拿到的回复与卡片。

## 已知限制

- 类型识别是词表启发式：生僻说法（「二战题材的长片」）可能认不出，此时退回跨库搜索，不误伤。
- 一句里同时问多种类型（「二战的书和电影」）只按最后一个类型搜；目前不做多类型并行。
- `search_all()` 语义命中非空时会优先返回语义结果；若语义结果恰好全是错类型，本轮会当作零命中换个关键词再试，而不是合并字面结果。要合并需另改 `search_all()` 的返回策略，不在本次范围。
