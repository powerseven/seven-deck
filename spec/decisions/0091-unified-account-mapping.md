# 0091 · 统一账号映射：一张表、状态机与能力矩阵

> 状态：**实施中（待人工验收）**
> 关联：`0011`（多用户）、`0012`（SSO handoff）、`0017`（一站式登录）、`0079`（Emby Web 免登放弃）、`0084`（SQLite）、`0085`（安全边界）、`0087`（API 分层）、`0092`（Krea 别名）、`0093`（地址配置）
> 基线：`main@cc9b175`；工作分支 `feature/requirement-18-20261206-1858`
> 需求：统一账号管理（R1）、音乐/看书/听课/门户融合（R2–R5）、AI 检索（R7）

## 背景

Emby、ABS、Krea（现为 reader/七小书）、下载器与 MoviePilot 各有账号体系。deck 已有
`bindings` 表与 SSO handoff，但存在四个真实缺口：

1. `accounts.bind_user()` 只写 vault，没写 `remote_id`；管理员页面又通过下拉单独写
   `remote_id`，同一映射的两套 id 可能指向不同的人。
2. `bindings_snapshot()` 把 `internal_url`（内网 IP/端口）下发到浏览器，属于信息泄露。
3. `bindcheck.py` 写死内网 IP 与端口、在 async 路由里串行执行同步 `urllib`，最多 14 项 × 6s，
   而且只探端口，验不了凭据。
4. 页面把「有没有凭据」当唯一状态，无法表达「服务离线」「未配置」「映射冲突」「共享账号」；
   Emby 的免登在 `0079` 已放弃，页面却仍在暗示可免登录。

## 决策

1. **唯一映射存储**：继续用 `bindings` 表，不建第二张账号表、不引入 LDAP/OIDC/Authelia。
   迁移 `0002_binding_verification.sql` 只加列（可空/有默认），不改 0001：
   `verify_state`、`last_verified_at`、`last_used_at`、`source`；`probe_cache.status` 加一列。
   `db.SCHEMA_VERSION` 升到 2。
2. **两个 id 的一致性**：绑定成功后写 `remote_id = token_user_id`（仅 Emby/ABS 这类
   读进度与换票同身份的服务）；历史数据不一致时**不静默覆盖**，状态标 `mismatch`，
   页面提示重绑。`binding_of()` 保持返回 `remote_id`，不破坏进度读取；但**解绑必须
   同时清 `remote_id` 并删除空行**，否则账号中心显示未绑定、`/api/music` 与 `/api/now`
   仍按旧上游身份取数。旧管理员下拉只清 id 时标 `mismatch` 并写审计；此时
   `/api/music` 不再回退该行的 `token_user_id`，而是回退家庭默认库或 403。
   音乐数据面统一走 `music_effective_uid()`：本人映射 → `EMBY_USER_ID` 家庭默认库；
   只有 `EMBY_URL`/`EMBY_API_KEY`/默认 uid 都配齐才放行家庭库，否则门禁 403、页面
   显示绑定表单，不能出现「隐藏 gate + 空库」。
3. **账号中心就是现有 `/admin/users`**：不新增 `/account` 或 API 路由。能力目录放在
   `services/catalog.py`（纯数据），账号中心统一输出 5 个必需行 + 其余应用；`reader` 是
   `calibre` 的展示别名，不出现重复两行。页面展示的状态、能力、默认落点全部由服务端给。
4. **状态机**：`unconfigured / unbound / bound / stale / service_offline / unsupported`；
   `handoff_only`（Emby）是能力而不是状态，绑定成功仍显示「已绑定」+「仅跳转」。
   `shared` 读取时按上游身份统计，不落库，避免标记漂移。
5. **真实验证**：`bindcheck.verify_many()` 调各适配器 `check_*`，`asyncio.gather` 并发、
   单项 4s；401 → `auth_failed`，超时/网络 → `unreachable`；失败后有密码则静默重登一次。
   不再探端口、不再有内网 IP 字面量。
6. **安全边界**：账号中心响应移除 `internal_url`；`public_url` 先取显式
   `*_PUBLIC_URL` 的 origin，仍为空时回退 `services.yaml` 卡片 `url` 的 origin，绝不
   回退内网取数地址；仍为空才禁用「打开」。密码/令牌只进加密 vault；绑定/解绑/代绑/
   自动重登与身份修复都写 `audit`，不写秘密。
7. **能力如实标注**：Emby `handoff_only`；ABS / 看书 / qBittorrent / MoviePilot `full`。
   `/api/sso-apps` 与账号行同源，页面文案不得超出声明。

## 备选与不选理由

- **新建统一账号表/独立账号中心**：会与 `bindings`、vault、handoff 三套状态并存，迁移与
  回滚风险大；不选。
- **引入 OIDC/Authelia 做统一身份**：`0080` 已评估，需改各上游登录方式，超出本期；
  不选。
- **用 `internal_url` 判断能否打开**：正是泄露源；不选。
- **探端口当验证**：只能证明端口活着，不能证明凭据有效；不选。
- **自动修复不一致的 remote_id/token_user_id**：可能把进度指错人；不选。
- **把 Emby 标成免登录**：`0079` 已放弃，写 `full` 会误导用户；不选。

## 后果与风险

- 回滚：0002 只加列；但旧代码只认 schema v1，回滚必须先恢复部署前 DB 备份（或保留
  v2 代码只回滚页面），见 `spec/runbooks/db-restore.md`。
- `GET /api/me/bindings` 的 `internal_url` 是**移除字段**（安全修复）；仓库内无其它消费者，
  `tests/fixtures/route_manifest.json` 已同步。
- `probe_cache.status=''` 的旧行按 up 布尔回退为 up/down，不把未知显示成在线。
- 共享账号只标注，不阻止；进度不能宣称「个人独立」。
- Emby 注入仍可能失败，页面只承诺「仅跳转」。

## 验证

```bash
uv run pytest -q tests/test_account_hub.py tests/test_mapping_status.py \
  tests/test_sso.py tests/test_route_manifest.py tests/test_response_contract.py
uv run ruff check src tests
```

- 匿名 401、跨用户 403、管理员只看状态不看密码。
- 错误密码 401 且不落库、不覆盖旧凭据。
- ok/auth_failed/unreachable 三路状态正确；mismatch 标红、重绑修复。
- 代绑 `source=admin`、本人 `source=self`、解绑幂等且清 `remote_id`；审计无密码。
- 解绑后 `/api/music` 不再用旧 Emby uid（回退家庭默认库或 403）、`/api/now` 不再带旧 ABS 身份。
- `/music` 在 `bound=false/default_used=true` 时可进家庭库；未配置时显示 gate。
- reader/ting/pod 由前置 nginx `sub_filter` 注入「回七小站」入口（静态契约测试，
  真实页面留人工验收）。
- `binding.repair` 审计覆盖 bindcheck 静默重登与 ensure_token 身份回填。
