# AGENTS.md — seven-deck 仓库指令

本文件是本仓库的**权威入口**。任何改动前先读这里，再读它指向的决策记录。

## 这个仓库是什么

Seven's Deck：NAS 的 AI 原生首页。把「导航页」从静态书签墙改造成一个**会自己写首页、卡片直达上次进度**的驾驶舱。

当前处于 **Phase 2（只读 MCP 工具层）**。简报与继续卡已上线；MCP 写工具、意图条任务流、跨库语义检索**尚未实现**，见 `spec/requirements.md` 的非目标清单。

## 架构不变量（不可随手推翻）

1. **单进程 BFF**。`FastAPI` 同时提供 API 与静态前端，不引入 Node 构建链。前端是原生 HTML/CSS/JS。
2. **适配器隔离**。每个外部服务一个 `adapters/<svc>.py`，只做「拉数据 + 归一化成内部模型」。**任何服务的响应字段名不得泄漏到 adapters 之外**。
3. **降级不阻塞**。任一服务不可用时，简报少一条、继续卡少一张，**绝不整页 500**。适配器必须捕获自己的异常并返回部分结果。
4. **简报是快照，不是实时**。生成后落盘 `.data/brief.json`，页面读快照。实时探测只用于健康点。
5. **没有 LLM 也能跑**。简报主体由规则生成；LLM 仅做可选润色，缺 key 时静默跳过。
6. **取数与输出分离**。`*_URL` 用于发请求（部署在 NAS 上必须是内网），`*_PUBLIC_URL` 用于写深链与封面（必须是公网）。混用会让首页在外网不可点，或让取数绕一圈公网。见 `spec/decisions/0005`。
7. **MCP 与首页同源**。读快照类工具只调 `snapshot.get_snapshot()`；搜索类工具走各适配器的 `search()`，同样不许直连服务 API。`MCP_TOKEN` 未配置时 `/mcp` 必须 404。见 `spec/decisions/0006`、`0007`。

## 工程约定

- Python 环境一律 `uv` 管理：`uv sync`，执行入口 `uv run python -m seven_deck`。**禁止裸敲 `python3`**。
- 新增外部依赖必须在对应的 decision record 里说明为什么不能自己写。
- 密钥走 `.env`（不入库）；`.env.example` 保持与代码可读字段同步。
- 测试：`uv run pytest -q`。涉及外部服务的适配器，测试用录制样本，不打真网。

## 决策记录规则

凡是改变**行为、契约、跨文件结构、部署拓扑、测试策略、持久化格式**的改动，必须在同一次改动里新建或更新 `spec/decisions/` 下的一条记录。

纯格式、纯改名、纯注释的改动豁免。

- 写入前先搜：有没有已在管的记录？有就改它，别开平行的第二份。
- 一条记录只拥有一件事。
- 记录里必须写**真实的备选方案和它为什么输**。编造的备选不算。
- 已在线上跑过的决策要改 → 新建记录并交叉链接，**不许改写历史**。

## 事实的归属

| 事实 | 唯一归属 |
|---|---|
| 架构分层、进程边界 | `spec/decisions/0001-*.md` |
| 简报内容口径 | `spec/decisions/0002-*.md` |
| 继续卡数据契约 | `spec/decisions/0003-*.md` |
| 部署拓扑、域名、端口 | `spec/decisions/0004-*.md` |
| MCP 工具层、鉴权、入口 | `spec/decisions/0006-*.md` |
| 跨库搜索工具与结果契约 | `spec/decisions/0007-*.md` |
| 各服务 API 实测事实 | `spec/recon/*.md` |
| 当前该做什么 | `spec/requirements.md` |
| 怎么跑、怎么改 | 本文件 |

## 交付前的四条硬门槛

**「容器起来了」不算交付。** 每一轮改动都必须走完这四步，任何一步红都不许说"完成"：

1. `docker ps` → `Up (healthy)`
2. 宿主内网 200：`curl http://127.0.0.1:9100/api/health`
3. Lucky 反代存在且启用（`GET /api/webservice/rules` 里搜到 `Remark`）
4. **公网 200 且内容正确**：`curl -sk https://deck.tinyseven.cc:7777/` 里能搜到 `Seven's Deck`

第 4 步是唯一能证明「用户在外面能用」的证据。只做到第 2 步等于把活丢回给用户。

Lucky 的具体 API 与加规则的正确姿势见 `spec/decisions/0004-deploy.md`。

## 已验证的运行命令

```bash
uv sync
uv run python -m seven_deck            # 默认 :9100
uv run python -m seven_deck.mcp_server # MCP stdio 入口（客户端拉起）
uv run pytest -q
```

### MCP 接入（Phase 2）

`.env` 配置 `MCP_TOKEN=<随机串>` 后重启，才会挂载 `/mcp`；留空时 `/mcp` 返回 404。

- 远端（Streamable HTTP）：`https://deck.tinyseven.cc:7777/mcp`
  请求头 `Authorization: Bearer <MCP_TOKEN>`。
- 本机（stdio）：命令 `uv`，参数 `run python -m seven_deck.mcp_server`，工作目录为本仓库。

工具只读：`get_brief` / `list_resume` / `list_services` / `check_health` / `get_deck` / `search_library`。
冷调用要等适配器（单请求超时 8s），客户端读取超时不要低于 30s。

部署：`compose.yaml`，dockge stack，Lucky 反代 `deck.tinyseven.cc:7777`。

```bash
# 推送到 NAS（必须比对 md5；不要用 base64 管道，会静默截断）
tar --no-xattrs --no-mac-metadata -czf /tmp/sd.tar.gz --exclude=.venv --exclude=.env .
md5 -q /tmp/sd.tar.gz
cat /tmp/sd.tar.gz | ssh nas 'cat > /tmp/sd.tar.gz && md5sum /tmp/sd.tar.gz'
ssh nas 'cd /volume5/docker/dockge/stacks/seven-deck && tar xzf /tmp/sd.tar.gz && rm /tmp/sd.tar.gz'
ssh nas 'cd /volume5/docker/dockge/stacks/seven-deck && /usr/local/bin/docker-compose -f compose.yaml -p seven-deck up -d --force-recreate'
```
