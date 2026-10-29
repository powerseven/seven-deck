# 0063 · Kavita 网页读书入表：服务卡 + 免登录 + 8410 前置

日期：2026-10-29 状态：已实施

## 背景

Kavita 当天上线（见工作区 `REFERENCE-kavita.md`）：自建网页读书，
`read.tinyseven.cc:7777`，替代微信读书网页版做家里的核心阅读端。
按七小站的规矩，它要走完两件事：

1. **上首页服务目录**（services.yaml 一条）；
2. **纳入「应用绑定」**（0017 的一张表），tinyseven 及家人在 deck 里绑一次，
   之后点卡片免登录直达。

## 决定

1. **`services.yaml` 加 `kavita` 卡片**（媒体组，health 走内网
   `http://192.168.31.231:5100/api/health`——该端点实测免鉴权 200）。
2. **`sso.py` 表加一行**（kind=`localstorage`，host=`read.`）：
   `adapters/kavita.py` 两个函数——
   - 登录：`POST /api/Account/login`（{username,password} → 401=密码错），
     响应是**整包 User**；
   - 验票：`GET /api/Library` 带 Bearer，204=有效 / 401=失效。
3. **注入要写整包用户，不是裸 token**。Kavita 前端
   （`UI/Web/.../account.service.ts`，实测源码）把登录响应整包存
   `localStorage["kavita-user"]`（key 常量 `userKey='kavita-user'`，只剥
   `authKeys`），另存 `kavita-lastlogin`=用户名。只写裸 token 会让界面按
   「半个用户」渲染（preferences/theme/页大小全缺）。
   为此给 0017 的机制补了一块通用拼图：
   - `authenticate` 返回 `extra` = 登录响应剥掉 token/refreshToken/authKeys
     的 JSON 包；**extra 里绝不含令牌**——令牌永远走 token/refresh 占位符
     现取现写，避免凭据库换令牌后注入的包里还躺着旧令牌。
   - `vault.py` 的密文 blob 与 `get_credential` 增加 `extra` 字段（老密文
     没有该键，读出来空串，注入走兜底）；`main.py` 的注入占位符加 `{extra}`。
   - 兜底：extra 缺失时注入的 user 对象退化为
     `{id, username, token, refreshToken, roles:["Login"]}`（登录态还在，
     只是少了偏好）。
4. **播种**：`.env` 配 `KAVITA_USER`/`KAVITA_PASSWORD` 时给管理员播一次
   （`vault.seed_kavita`，挂进启动播种循环）。`_seed_with_password` 的
   适配器选择从 if/elif 改成 `import_module(f".adapters.{svc}")` 按表名直取，
   并顺手把 refresh/extra 也存进凭据（此前只存 token，MoviePilot/Calibre
   不受影响，Kavita 必须要 refreshToken——access token 约 3 天过期，
   前端靠 refreshToken 自续）。
5. **分流前置加 `read.tinyseven.cc` → 8410**：nginx server block
   （`/deck-go` → deck:9100，其余 → `192.168.31.231:5100`，带 WebSocket
   升级头——Kavita 前端用 SignalR）；compose 给 web-front 加 `8410:8410`；
   Lucky 的 `read.tinyseven.cc` 规则从直指 5100 改指 8410。

## 备选方案与落选原因

- **只注入裸 token（最小 user 对象）**：源码上看 guards 大概率不炸，但
  preferences/theme/globalPageSize 全缺，界面行为无从保证；浏览器实测在
  本环境跑不起来（沙箱起不了 Chromium，Target crashed），没有实证就不赌。
  落选——改为整包注入，与 Kavita 客户端自己的持久化行为完全一致。
- **让帮手页在浏览器里现登录（browser_login）**：Kavita 的 JWT 不绑
  IP/UA，服务端换的令牌浏览器直接能用，没必要让密码过浏览器。落选。
- **read 域不走前置、Lucky 直指 5100**：那样 `/deck-go` 不在 read 域上，
  帮手页写不了 read 域的 localStorage（0012 的老问题）。落选。
- **把整包用户塞进 token_user_id 之类的既有字段**：字段语义会被污染，
  下游（审计/展示）全都要防。落选——正大光明加 `extra` 字段，
  且它本来就在 AppSpec 的占位符文档里欠着实现。

## 数据与接口

- 新文件：`adapters/kavita.py`。
- 改动：`sso.py`（表 + `_kavita_inject`）、`vault.py`（extra 字段、
  `seed_kavita`、播种泛化）、`main.py`（`{extra}` 占位符、绑定存 extra、
  启动播种）、`config.py`（`KAVITA_URL`/`KAVITA_USER`/`KAVITA_PASSWORD`）、
  `services.yaml`、`.env.example`、`infra/web-front/nginx.conf`（8410）、
  `compose.yaml`（8410 端口）。
- 测试：`test_sso_apps.py` 新增 Kavita 登录形状/注入形状两例，
  `sso-apps` 清单断言 14 → 15。
- 部署动作（非代码）：NAS `.env` 补 KAVITA 三项；Lucky 规则 Locations 改
  `http://192.168.31.231:8410`。

## 后果

- 绑定面板多一行「Kavita」；tinyseven 播种后开箱即用，家人各绑各的号
  （Kavita 支持多用户、各自进度）。
- Kavita 升级若改了登录端点/存储键，配方要跟（同 0017 的风险声明；
  出处都写在 `adapters/kavita.py` 注释里）。
- `read.tinyseven.cc` 的流量从此经过 web-front 哑管道（与 emby/book/mp
  同模式）；出问题时可临时把 Lucky 规则改回直指 5100 回滚。

## 后续（2026-10-29 晚）：慢的诊断与前置优化

用户反馈「很慢很慢」。诊断（证据在工作区日志）：服务端不慢（API 2-8ms、
CPU 0.58%）；瓶颈在传输层——① 前置与 Kavita 都不压缩，838KB 的 main.js
裸传；② Kavita 的 Cache-Control 是坏值 `max-age=1.00:00:00`（C# TimeSpan
漏出），浏览器按无效处理 → 冷启动重拉全部 JS；③ 封面接口无缓存头 → 每次
刷书架重下全部封面；④ 书库里有 542MB/459MB 图册与多本 100MB+ 教材，
Kavita 的 EPUB 阅读器要整本下载才能翻页。

处置（只动 web-front 前置，Kavita 本体没动）：
- 全局 `gzip`（文本类，视频图片不碰）：main.js 838KB → 280KB。
- Kavita 块新增两个 location：指纹静态资源盖 30 天缓存、`/api/Image/`
  盖 7 天缓存（都先 `proxy_hide_header Cache-Control` 盖掉坏头）。
- 热重载生效（`nginx -s reload`），公网实测 `content-encoding: gzip` +
  `max-age=2592000`。
- 未做：SignalR 的 WebSocket 是否穿 Lucky 未最终证实（hub 路径没探到，
  前端在懒加载 chunk 里）；长轮询兜底在跑，日志未见异常风暴。

## 结局（2026-10-29 当日）：Kavita 下线

用户实测后反馈三个痛点：中文排版不舒服、操作别扭、整体不值——
本条部署的 Kavita 与它的免登录接入**当日全部撤下**（容器 down、
read 域规则删除、卡片/SSO/播种摘除；数据目录原样保留在
`stacks/kavita/`，随时可 re-up）。上位方案见 [0064](0064-readest-web-reader.md)。
本条作为历史记录保留：extra 字段机制（vault/main/sso 的通用拼图）
保留在代码里，测试改挂到既有应用上。
