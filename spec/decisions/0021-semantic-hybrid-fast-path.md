# 0021 · 语义检索换 hybrid-search 快路：6–18s → ~1.2s

日期：2026-10-23 状态：已上线
前置：[0020 跨库按意思搜](0020-phase3-semantic-search.md)

## 背景

0020 上线后真机暴露：`POST /api/v1/knowledge-search`（跨库语义检索）在
deck-library（2276 篇文档）上延迟 **2.4–18s 剧烈波动**，还撞过它的
8s 默认 HTTP 超时（表现为「语义检索不可用」假报错）。对这个库来说太慢。

## 实测（spec/recon/weknora.md 全程有真机回执）

| 端点 | 延迟 | 特点 |
|---|---|---|
| `POST /api/v1/knowledge-search`（跨库+rerank） | 2.4–18s | 重排后排序；回包无 title |
| 同端点带 `enable_rerank:false` 等开关 | 无效（rerank 照开） | 服务端吞掉开关 |
| `POST /api/v1/knowledge-bases/{id}/hybrid-search`（`query_text`） | **0.9–1.4s** | 无重排；**命中自带 `knowledge_title`**（省一次反查） |
| 同端点带 `enable_rerank:true` | ~4.7s | 可重排，留作质量升级的后路 |

hybrid 分数量级（实测）：关键词精确 ≈1.0；概念命中聚在 0.65–0.86；
杂音 <0.62。deck 侧设 0.60 下限卡尾巴，top-N 自己按分排
（服务端一次回全量候选 ~50 条，`limit` 参数不生效）。

## 决定

1. `semantic_search` 改走**单库 hybrid-search**：快一个数量级、命中自带
   title（多数场景省掉 `GET /knowledge/batch` 反查，反查只作标题缺失时的
   兜底）；检索类请求超时放宽到 25s（8s 会掐死慢查询）。
2. 检索最终的排序由**原始混合分**决定、无服务端重排。概念类查询的排序
   精度承认有所下降（实测「赛博朋克风格的科幻电影」top = 超能陆战队，
   重排版也没把黑客帝国顶上去）——用 1.2s 换这一点，不满意再开
   `enable_rerank:true` 的重排选项（~4.7s）。
3. 搜索响应的对外契约**不变**：`SearchHit` 形状、`mode`/`mode_note`、
   deep_link 规则都照 0020。

## 备选与落选

- **留在 knowledge-search 并放宽超时**：慢是常态不是抖动，放宽超时只是把
  等待合法化。落选。
- **deck 本地存向量（SQLite + 余弦）**：2276 条毫秒级可行，但嵌入模型必须
  自建（bge-m3 权重+推理全进 deck 进程），违背「新依赖要决策记录证明
  绕不开」——除非 WeKnora 暴露裸 embed 端点让 deck 只存向量。留作
  后续观察项：hybrid 快路跑一阵，质量/延迟仍不行再开新记录评估。
- **hybrid + 服务端重排**：~4.7s，排序改善有限（未实证），暂不上。

## 后果

- 搜索置顶质量对**概念类**问法略降、对**片名/关键词**问法无损（照样 1.0 封顶）；
- 延迟尾部最坏 ~6s（偶发），常见 2–3s；语义 miss 时 auto 并行字面搜不再叠加等待；
- `.env`、部署、MCP 工具清单、写工具四件套均不动。

## 同轮追加：搜索结果出封面卡

页面问「搜/找/有哪些…」时，`/api/ask` 响应带 `cards`（标题/副题/直达链接/
封面直链四字段，只展示、不携带写工具需要的 id）；前端渲染成可点击封面卡，
超出宽度横向滚动。封面直链实测：emby `Items/{id}/Images/Primary`
与 abs `api/items/{id}/cover` 免鉴权 200（与继续卡同一路子），
**calibre `/cover/{id}` 要会话**（实测跳登录页）→ 前端 `onerror` 降级
🎬 占位块。`SearchHit` 加可选 `image_url`（默认空，向后兼容）。
语义命中同样带封面（hybrid 要 `knowledge_id` → 拼 URL 即可，不用 tag）。
