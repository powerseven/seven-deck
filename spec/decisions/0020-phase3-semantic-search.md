# 0020 · Phase 3 跨库按意思搜：三库清单进 WeKnora 索引，搜索加语义层

日期：2026-10-23 状态：已实施
前置：[0007 跨库搜索](0007-cross-library-search.md)、0019（WeKnora 已入表）

## 背景

0007 的跨库搜索是**字面匹配**：搜「黑客帝国」必须打全这三个字。你在
WeKnora（0019 入表）里配好了 bge-m3 嵌入模型与 reranker，具备把「按意思抓」
变成现实的全部条件——需求文件里也早写明这是 Phase 3 的地盘。

## 决定

1. **索引就建在 deck 自己的知识库里**：`deck-library`（WeKnora 里一个独立
   KB，与「生技配电」互不越界）。同步（`sync_library_index`）把三个库的
   全部条目（Emby 电影/剧集单集、ABS 有声书、Calibre 书）展开成文档：
   - 标题三段式 `deck-item::来源::id::显示名`——语义检索命中回包**没有
     title 只有 `knowledge_id`**（recon/weknora.md），deck 靠三段式标题+
     `GET /knowledge/batch` 兜回「是什么、点开是哪条」；
   - 正文 = 显示标题 + 简介 + 年份/类型/作者（这些是让人搜得到的语义）。
2. **同步沿用写工具四件套**（0008）：默认只预览（不建库不写）；`apply=true`
   才建/改/删；写的是绝对值（重跑一遍 = created 0/updated 0/deleted 0，
   有测试）；写完重列 checklist；留痕 `.data/writes.log`。删除只发生在
   `deck-item::` 前缀的陈旧文档里，其他人的文档永远不碰。
   工具名 `sync_library_index` 进 MCP（`destructiveHint=true`），LLM 路由
   也能点它，照旧只能拿预览。
3. **搜索层加 `mode`**（`search_library`）：
   - `auto`（默认）：语义索引可用就按意思搜；没命中或不可用 → 自动退回
     字面搜，退回原因写 `mode_note`；响应里 `mode` 说明实际用了哪种；
   - `rule`：0007 的原行为，永远可用；
   - `semantic`：只要语义结果。
4. **钥匙**：`WEKNORA_API_KEY`（管理员在 WeKnora 后台建的长令牌，与
   EMBY_API_KEY 同模式）。没配钥匙 = `auto` 行为与今天完全一致。
   绑定的 JWT 不取代这把钥匙——语义索引是服务行为，不该跟某个人的
   会话过期绑死。
5. **建库必须带 `embedding_model_id`**：从 `GET /api/v1/models` 挑第一个
   Embedding 型模型；不给它 WeKnora 会建库成功但所有文档解析必挂
   （EMBEDDING_PROVIDER_FAIL，recon 里的坑 1）。这条已固化在
   `ensure_deck_kb`。

## 备选方案与落选原因

- **Deck 自己算嵌入、自己存向量库**：要在 deck 进程里跑嵌入模型或引入
  向量库依赖，与「新依赖必须有决策记录证明绕不开」直接冲突，而且
  WeKnora 已经把「文档 → 嵌入 → 混合检索 + rerank」整条管好了，自己再
  造一遍等于第二份实现（0007 引言里警告过的坑）。落选。
- **LLM 重排字面结果冒充语义**：`LLM_*` 没配就退化成纯字面，纯 UI 层
  把戏；且回答质量随模型抖动。规则层退回虽是本仓库的美德，但**语义层
  的职责应该落在「确定性的检索基建」（WeKnora）**而不是另一个模型的
  即兴发挥。落选。
- **把条目全文喂给 WeKnora 摘要生成**：340 条 × 一次模型调用，纯浪费
  （条目本身就是一句话级文字），且引入摘要漂移。落选——文档就是
  标题+简介+标签原文。
- **向量库查询不带库范围**：`knowledge-search` 没给 `knowledge_base_ids`
  直接 400（实测），deck 每次都钉死在 deck-library 的 id 上，不会
  「按意思搜」到用户的个人文档——这既是权限边界也是行为边界。

## 后果与验收（requirements.md H35–H40）

- `SearchHit` 形状没变（0007 的承诺），语义命中与字面命中同格式；
- 新增 MCP 工具：`sync_library_index`（写）；`search_library` 多了 `mode`
  参数（向后兼容，B 的工具清单从 6→8：`search_library`、`recent_writes`、
  `sync_library_index`、原有读写工具都已列在 tools/list）；
- 语义命中带的 `deep_link` 与字面命中同一套规则（emby 带 serverId）；
- **索引滞后是已知特性**：条目改动后到下次同步之间，语义搜的是旧状态；
  字面搜永远实时。同步工具随时可手动重跑（幂等）。
- 测试 8 个新增（`tests/test_library_semantic.py`），全套 119 绿；
- 实测真相归 `spec/recon/weknora.md`。
