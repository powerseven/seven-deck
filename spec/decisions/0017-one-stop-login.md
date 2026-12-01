# 0017 · 一站式登录：一张表说清每个应用怎么登录、怎么注入

日期：2026-10-22 状态：已实施

## 背景

前面几轮（0012～0016）每加一个应用免登录，都要在好几个地方各写一遍：
票据白名单、凭据库的 if/elif、绑定接口、帮手页的注入 JS、页面的绑定行与卡片识别、
nginx 前置的 server block、Lucky 的规则。Emby/ABS/Calibre/MoviePilot 四家下来，
同一件事写了四遍——而且已经因此出过 bug（`audiobook.tinyseven.cc` 里含
`book.tinyseven.cc` 子串，ABS 的卡被判成 Calibre，点进去跑到 book 域）。

这轮的目标不是再加一个应用，而是把「加一个应用」变成**只写两处**：
一个适配器 + 表里一行。其余全部由表驱动。

## 决定

1. **新增 `src/seven_deck/sso.py`：唯一样板**。每个应用一条 `AppSpec`：
   主机名片段（页面识别用）、公网/内网地址、注入方式、落点白名单与默认落点、
   注入 JS 模板、浏览器侧登录 JS、代登录/验会话的函数引用。
2. **三种注入方式**（`kind`）：
   - `localstorage`：服务端代登录拿到令牌 → 帮手页写进该域 localStorage；
   - `cookie`：同上，只是写 cookie（HttpOnly 的也能写：服务端只看值）；
   - `browser_login`：会话**绑在客户端**（IP/UA）的应用——服务端换的会话给浏览器
     用不了（Calibre-Web 实测如此），改成让浏览器自己在本域登一次，账号密码
     只在这一跳里出现一次。
3. **全部改成按表走**：票据白名单（`handoff`）、凭据库（`vault.ensure_token`）、
   绑定接口与帮手页（`main`）、页面的绑定行与卡片识别（`/api/sso-apps` 喂给前端）。
   加一个应用 = 写个 `adapters/<应用>.py`（两个函数）+ 表里加一条；**页面不用改**。
4. **模板渲染不用 `str.format`**：模板里全是 JS，花括号会被 format 当字段名。
   改用只认已知占位符的替换（`sso.render`）。
5. **这一轮接上的应用**（机制都从前端代码/实测里读出来，不是猜的）：

   | 应用 | 方式 | 配方出处 |
   |---|---|---|
   | qBittorrent | cookie | `POST api/v2/auth/login` → SID cookie（前端 `scripts/login.js`） |
   | Stirling PDF | localstorage | `POST /api/v1/auth/login` → `session.access_token` → `localStorage["stirling_jwt"]` |
   | Lucky | localstorage | `POST /api/login` → `ret==0` 的 token → `localStorage["lucky"].token` |
   | File Station（DSM 系） | browser_login | `GET /webapi/entry.cgi?api=SYNO.API.Auth…&format=cookie`（浏览器自己收 cookie） |
   | Dockge | browser_login | 登录走 socket.io（`emit('login')`）→ JWT 存 `storage().token` |

6. **MoviePilot 补上「用户档案」**：只写 `localStorage["auth"]`（令牌）时，界面按
   「没有档案」渲染，看着像普通用户。现在同时写 `localStorage["user"]`
   （`superUser/userID/userName/avatar/level/permissions`，形状照它自己的前端）。
7. **分流前置**（`infra/web-front/nginx.conf`）加四个 server block：
   qb→8401、pdf→8402、file→8403、docker→8404；Lucky 对应四条规则改指这些端口。

## 备选方案与落选原因

- **继续一个应用一套代码**：已经出过 bug，且每加一个应用要改六个地方。落选。
- **做成插件式的「应用适配器市场」**：现在这规模（九个）不值当；一张表加个
  「从 YAML 读」已经是同类做法，且类型安全。落选。
- **服务端统一代理所有应用（deck 当大网关）**：视频/音频流要穿 Python 进程，
  播放路径上多一个 GC 抖动源。落选——继续用 nginx 前置做哑管道。
- **Dockge 也用服务端登录**：它的登录只走 socket.io（`/api/auth/login` 是 404），
  服务端没有 socket 客户端依赖。落选——改成浏览器侧登录（页面加载它自己的
  `/socket.io/socket.io.js` 登录）。
- **把应用口令统一收进 deck 的 `.env` 播种**：只有管理员那一份能这样；家人的账号
  仍然要各自绑。保留播种（管理员开箱即用）+ 自助绑定（各人各的）两层。

## 数据与接口

- 新模块：`sso.py`（表 + 渲染 + 解析）、`adapters/qbittorrent.py`（代登录）、
  `adapters/stirling.py`、`adapters/lucky.py`、`adapters/dsm.py`。
- 新接口：`GET /api/sso-apps`（应用清单：key、名字、主机名片段、落点前缀）。
- 配置：新增 `PDF_URL` / `LUCKY_URL` / `DSM_URL`（内网取数地址）。
- 测试：103 个用例全绿（含表驱动后的回归）；新应用的配方靠浏览器实点验证。

## 后果

- 换来：加应用的成本从「改六处」降到「写一个适配器 + 一行表」；
  已支持的免登录应用：Emby、Audiobookshelf、Calibre-Web、MoviePilot、
  qBittorrent、Stirling PDF、Lucky、File Station、Dockge。
- 让渡：口令型应用（Calibre-Web、DSM 系、Dockge）的**应用密码会在浏览器里出现
  一次**（在应用自己的域名上、TLS 之下、一次性票据、30 秒、单次用）——因为那些
  应用把会话绑在客户端，服务端换的会话浏览器用不了。令牌型应用（Emby/ABS/MP/
  qB/Stirling/Lucky）不存在这个问题。
- 未做：Memos 与 Plex 的登录路径还没从它们的代码里读准（试了几条常见路径都
  404/401），先不做，等读准了再加进表——加的时候不用改别的地方。

## 后续（2026-10-26）

本条建的 `GET /api/sso-apps` 一直没有登录门，未登录也能拿到整张应用清单
（`{key, label, host, kind}`）。表里没有凭据，但它等于一份免费的踩点材料：
家里跑了哪些应用、域名前缀长什么样、哪几个是"应用密码会在浏览器里出现一次"
的口令型。已在 [0055](0055-security-headers.md) 加上登录门（未登录 401），
并把页面 `init()` 里的 `loadSSOApps()` 挪到 `whoami()` 之后——
**权限由接口自己定，不再由前端调用顺序倒过来决定**。
接口形状与表内容一字未改。
- 风险：各应用升级改了登录方式（字段名、存储键、端点）时，配方要跟着改；
  每条配方的出处都写在代码注释与本记录里（不是猜的）。
