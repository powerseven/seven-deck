# 0011 · 多用户：家里每人一个 deck 账号，进度各看各的

日期：2026-10-22 状态：已实施（第一阶段）

## 背景

deck 要给全家用。原先只有一个全局配置（`.env` 里的 `EMBY_USER_ID` / `ABS_USER_ID`），
所有人看到的进度都是同一个账号的——家里其他人打开首页，看到的全是 Seven 自己的续播。
另外，页面的提问入口要口令（MCP_TOKEN），对家里人来说是个莫名其妙的东西。

Emby 和 Audiobookshelf 上本来就各有 4 个账号（见 recon），家里人都有自己的应用账号。

## 决定

1. **deck 自己发账号**：姓名 + 密码，存 `.data/users.json`，密码用标准库
   PBKDF2-HMAC-SHA256（20 万轮 + 随机盐）。登录成功发 HttpOnly cookie（HMAC 签名，30 天），
   签名密钥在 `.data/session.key`（首次自动生成，不进 git）。
2. **第一个创建的账号自动是管理员**；此后账号只能由管理员添加。管理员不能删到只剩成员
   （必须留一个管理员）。成员用完面板里的「删除」即可。
3. **绑定**：管理员在成员管理里，为每个成员指定他自己的 Emby / Audiobookshelf 用户 id。
   - 读：`/api/deck` 快照、提问「我上次看到哪了」按绑定的人出进度；
   - 写：标记已看 / 收藏 / 设进度写到绑定的人的账号；
   - 留痕：`.data/writes.log` 加 `user` 字段，记页面上发起人的姓名；
   - 没绑定的账号走管理员的缺省配置（与旧行为一致）。
   - 绑定的是 **Emby/ABS 的用户 id**，不是应用密码——不需要也不收集应用密码。
4. **身份走 cookie，口令仍是另一条路**：页面上不再填 MCP_TOKEN；
   `/api/ask` 同时接受成员 cookie 或 Bearer 口令（curl / 自动化客户端用）。
   `/mcp` 与 MCP 工具本身不变：**永远是管理员缺省视角**（token 来的那个视角）。
5. **快照按人缓存**：缓存的 key 从单一一份改为按绑定指纹（`emby:<id>|abs:<id>`），
   TTL 不变（10 分钟）。MCP 的 `get_brief` / `list_resume` 等工具实现提到模块层
   （`mcp_tools.tool_*`），MCP 协议路由与页面 LLM 消费同一份实现，保证「工具只有一份」。

## 明确不做（这一阶段）

- **跨应用的免登录**：Emby / Audiobookshelf 的登录状态存在它们自己域名的 localStorage
  里，deck 无法跨站把「已登录」注入进去。点卡片后若该设备从没登录过应用，仍要登一次。
  把应用整个挂到 deck 域名下做代理可做到真免登录，但 Emby 前端写死绝对路径、
  升级易碎——留给下一轮做可行性验证（见 requirements 里「下一轮」）。
- 不做找回密码 / 邮箱 / 验证码：管理员当面重设。
- 不做删除类操作（沿用 0008）。

## 备选方案与落选原因

- **deck 当反向代理代注入身份**（真 SSO）：要把 Emby/ABS 挂到 deck 域名下并改写前端路径，
  WebSocket、封面 CDN 路径全要跟着改，服务端一升级就坏。收益（少登一次）配不上风险。
- **用 Authentik/Authelia 做 SSO**：NAS 上没装这类服务，且 Emby/ABS 只要一个
  「Reverse-Proxy 头即认证」的模式， Aber 修补面更广、运维更重；家里 4 个人，杀鸡用牛刀。
- **让每个成员在 deck 里填应用密码、由 deck 代登录拿 token**：Emby/ABS 的 token 永不过期地
  明文存在 deck 里，一旦 deck 或备份泄露等于交出全家账号；而管理员代为绑定只用到
  管理员本来就有的读权限，不需要存任何人的密码。落选。
- **只做「切换视角」不做登录**：任何人都能看到所有家庭成员的进度，隐私上不可接受。

## 数据与接口（一窥全貌）

- 存盘：`.data/users.json`（id、姓名、角色、哈希、绑定、创建时间）、`.data/session.key`。
- 新接口：`GET /api/bootstrap-status`、`POST /api/login`、`POST /api/logout`、
  `GET /api/me`；管理员：`GET/POST /api/users`、`PATCH/DELETE /api/users/{id}`、
  `GET /api/service-users`（列出 Emby/ABS 上的账号供挑选）。
- 页面：`/login` 独立页；首页未登录一律跳登录页；右上角显示当前用户，
  管理员多一个「成员管理」按钮。
- 测试：`tests/test_users.py`（账号、会话、权限、绑定）、conftest 隔离账号库。
