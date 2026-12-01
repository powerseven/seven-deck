# WeKnora 实测事实（recon）

> 拨号日期：2026-10-23。目标：`weknora.tinyseven.cc:7777`（前置分流 → 内网
> `http://192.168.31.231:18800`）。实例版本按 2026 年 Tencent/WeKnora 主干
> 内部结构（internal/router、API key 网关、图像 gallery）。所有结论都拨过真机。

## 登录（0019 已入表）

| 试 | 结果 |
|---|---|
| `POST /api/v1/auth/login` 体 `{"email","password"}` | 成功回 `{success,token,refresh_token,user}` |
| 邮箱格式不对 | **400**（`LoginRequest.Email` 字段校验），不是 401 |
| 邮箱对密码错 | 401 `{"success":false,"message":"Invalid email or password"}` |
| 前端存令牌 | `localStorage["weknora_token"]`（+`weknora_refresh_token`） |

## 鉴权（服务端调用）

三条通道（middleware/auth.go，真机验证第三条）：

1. `Authorization: Bearer <JWT>`（绑定面板那条路）；
2. **`X-API-Key: sk-…`**（管理员在后台建的长令牌——deck 用这个，与 EMBY_API_KEY 同模式）；
3. 未带 → 401 `{"error":"Unauthorized: missing authentication"}`。

## 知识库与文档 API

| 请求（内网 18800） | 结果 |
|---|---|
| `GET /api/v1/knowledge-bases` | 200 `{"data":[{id,name,embedding_model_id,…}]}`；租户里现有 1 个库「生技配电」（deck 不碰它） |
| `POST /api/v1/knowledge-bases` 体 `{name, description}` | 201，但 **`embedding_model_id` 为空** |
| `POST /api/v1/knowledge-bases` 体加 `embedding_model_id` | 201；模型 id 取 `GET /api/v1/models` 里 `type=Embedding` 的第一条（实例里是 BAAI/bge-m3 `57e4c744-…`） |
| `POST /api/v1/knowledge-bases/{id}/knowledge/manual` | 200 `{data:{id,…,parse_status:"p?"}}` |
| `PUT /api/v1/knowledge/manual/{id}` 同体 | 200 |
| `GET /api/v1/knowledge-bases/{id}/knowledge` | 200 `{"data":[{id,title,parse_status,metadata:{content,}}]}`；**一页默认只回 20 条**（`meta.total` 是全量），要 `?page=&page_size=` 翻到底；manual 的正文原样在 `metadata.content`，diff 靠它 |
| `GET /api/v1/knowledge-bases/{id}/knowledge?page=2&page_size=50` | 200 按发给；`page_size` 可放大（50 实测有效），`meta.page_size` 回显服务端实际页大小 |

## 坑

0. **列表不翻页会把长库截成 20 条**：deck-library 第一次同步 2276 条时
   只回看了 20 条，复查/幂等判断全烂，复跑又建出 2256 条重复（真踩）。
   `kb_documents` 现在 `page/page_size` 翻到底，页大小以 `meta.page_size`
   为准（服务端可能自设上限，不能拿自己请求的 size 当判据）。
| `GET /api/v1/knowledge/batch?ids=a,b` | 200 `{...}`；**单 id 有效，但逗号拼 `"a,b"` 会 200 + `data:[]` 静默回 0**——要重复参数 `?ids=a&ids=b`（真机二选一拨过） |
| `DELETE /api/v1/knowledge/{id}` | 200 |
| `DELETE /api/v1/knowledge-bases/{id}` | 200 |

## 坑

1. **建库必须显式给 `embedding_model_id`**：只给名字能建（201），但文档
   解析阶段直接 `parse_status=failed`，spans 里
   `EMBEDDING_PROVIDER_FAIL · failed to get embedding model: model ID cannot
   be empty`。Web UI 建库有默认模型所以踩不到；API 建库不给就挂。
2. **manual 文档要 `status:"publish"`**，draft 不进索引（types/knowledge.go）。
3. 解析是异步的：manual 建完立刻搜搜不到；轮询 `parse_status` 是
   `pending → processing → completed`（实测约 10s级；失败要看 spans）。

## 语义检索 API

> 0021 起语义层已切到下面的单库 hybrid-search（1.2s vs 6–18s），跨库
> knowledge-search 保留事实供回退。

| 请求 | 结果 |
|---|---|
| `POST /api/v1/knowledge-search` 体 `{"query","limit"}`（不带库 id） | **400**：「At least one knowledge_base_id, knowledge_base_ids, knowledge_ids, or scoped tag must be provided」 |
| 同上体 `{"query_text", …}` | 也 400（字段名就是 `query`，缺的是库范围） |
| 体 `{"query","limit","knowledge_base_ids":[kb]}` | 200 `{"data":[{knowledge_id, score, content…}],"meta":{"rerank":{…}}}` |
| 混合检索单库版 `POST /api/v1/knowledge-bases/{id}/hybrid-search` | 200；body 字段是 **`query_text`**（跨库版是 `query`，两个不一样） |
| 命中里 **没有 title 字段** | 只有 `knowledge_id` + `score` + `content`；title 要靠 `GET /knowledge/batch` 兜底解析 |
| rerank 生效痕迹 | `meta.rerank.applied=true`、`top_score`、`threshold=0.2`（re-ranker BAAI/bge-reranker-v2-m3） |

实测样本（真拨）：
`query="有哪些赛博朋克风格的科幻电影"`，两篇测试文档（黑客帝国/三体），
命中「黑客帝国」`score=0.909`，rerank `top_score=0.848`，「三体」没进前 5——
语义是真实生效的，不是关键词匹配。

### 单库 hybrid-search（0021 实测）

| 请求 | 结果 |
|---|---|
| `POST /api/v1/knowledge-bases/{id}/hybrid-search` `{"query_text": q}` | 200，**0.9–1.4s**；一次回全量候选（~50 条，`limit` 不生效），按 `score` 降序 |
| 命中字段 | `knowledge_id`、`score`（**字符串数字**）、**`knowledge_title`**（自带标题，不用反查）、`content/matched_content`、`match_type` |
| `{"query_text", "enable_rerank": true, "rerank_model_id": …}` | ~4.7s，重排生效（score 1.0/0.984…），默认不重排 |
| 分数量级 | 关键词精确 ≈1.0；概念命中聚 0.65–0.86；杂音 <0.62（deck 卡 0.60） |
| 跨库 knowledge-search 同场景 | 6–18s 波动，`enable_rerank:false` 等开关被服务端忽略 |

## 结论

deck 的语义层（decisions/0020）走：`knowledge-search`（跨库） +
`knowledge/batch`（回指）三段式标题 `deck-item::来源::id::显示名`；
入库用 `manual` 文档（publish）。每一步形状都有真机回执。
