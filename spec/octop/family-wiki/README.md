# 家庭百科 · 按账号实例化手册

> 一份模板，按家庭成员实例化。每个 Octop 账号 = 一个专家 = 一个自定义 MCP 连接器
> = 一枚 `fmcp_` 令牌。**不共享**专家、连接器或令牌。
> 生产部署/配置变更需主人授权；本仓库不自动改生产。

## 1. 前置

- deck 已部署，家庭 MCP 已启用（`FAMILY_MCP_ENABLED=1`），状态库已迁移到 v3。
- `catalog_sync --apply` 至少成功跑过一次，`deck-library` 有家庭层文档。
- Octop 生产版本已完成预检：自定义 MCP 支持 headers、`streamable_http`、连接器按账号归属。
- 成员自己的 deck 账号已绑定本人 Emby/ABS/Calibre；ABS 有 `remote_id`。

## 2. 六步

1. **确认 deck 账号**：登录 deck，账号中心显示本人绑定；ABS 若要写进度，需要本人用户令牌。
2. **签发令牌**（在 deck 服务器上）：
   ```bash
   uv run python -m seven_deck.family_tokens issue \
     --user <deck-name> --label "octop:<octop-account>"
   ```
   明文只保存到密码管理器。**不要**写进本仓库、聊天、工单或截图。
3. **建 Octop 账号**：普通用户，非管理员；用该账号登录。
4. **建连接器**（在该账号下）：
   - 名称：`family-wiki-<成员 slug>`
   - URL：`{{FAMILY_MCP_URL}}`（建议 `http://<deck-lan>:9100/mcp/family`，仅内网；公网必须 TLS）
   - Header：`Authorization: Bearer {{FAMILY_MCP_TOKEN}}`
   - Transport：`streamable_http`
   - Visibility：`owner`
   - OAuth：关闭
   - 测试工具列表：应恰好 10 个。
5. **建专家**：
   - 名称：`家庭百科 · <成员>`
   - 套用 `SOUL.md`、`system-prompt.md`
   - 模型：`{{MODEL}}`；MBTI：`INFJ`；记忆：开启
   - 技能：空；禁止 terminal/shell/文件写入/浏览器/下载器/管理员 `/mcp`
   - `mcp_servers`：只选第 4 步自己的连接器
   - 确认 `is_shared=false`、`is_owner=true`（模板已统一用 `is_owner`；
     字段名仍须按生产 Octop 版本预检，见第 1 节）
6. **冒烟**（见 `verify.md` M3/M4/M8）：家庭有/无、个人进度、混合问题分段。

## 3. 令牌轮换 / 撤销

```bash
uv run python -m seven_deck.family_tokens list --user <deck-name>
uv run python -m seven_deck.family_tokens revoke --user <deck-name> --id <token-id-prefix>
```

轮换顺序：发新 token → 更新 Octop 连接器 header → 验证 → revoke 旧 token。
撤销后下一次请求 401；已建立会话不能继续用旧身份。

## 4. 隐私

- 家庭层全家可见；个人层只当前账号可见。
- 个人数据（进度/书架/收藏/备注）**不进 WeKnora**。
- 专家不共享；被问他人数据时必须拒绝。
- 审计不含备注正文与令牌。

## 5. 故障

| 现象 | 处理 |
|---|---|
| 401 | 检查 header 是否 `Bearer fmcp_`；token 是否被撤销 |
| 404 | `FAMILY_MCP_ENABLED=1`；重启 deck |
| `not_bound` | 让本人重新绑定 ABS；禁止用管理员 key 代写 |
| `degraded` | 看 `catalog_sync --status` 的 `last_error`，修源后重跑 |
| 工具数不是 10 | 连接器指向了管理员 `/mcp` 或旧版本；改回 `/mcp/family` |
| 连接器不可达 | 修 Octop 容器到 deck 的网络；不得改用共享 token |

## 6. 删除账号

先 `revoke` 该用户全部家庭令牌，再删专家/连接器/Octop 账号；deck 侧删除用户会级联
删除 `family_mcp_tokens` 与个人表。审计保留策略按 `spec/runbooks/family-wiki.md`。
