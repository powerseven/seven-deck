# 0014 · Calibre-Web 也免登录：一份签名 session cookie 的配方

日期：2026-10-22 状态：已实施

## 背景

0012/0013 把 Emby 与 Audiobookshelf 的「点卡片免登录」做通了。家里人接着问：
Calibre-Web 之类怎么办？本轮只做 **Calibre-Web**（用户明确选的范围），其余
（Plex / qBittorrent / MoviePilot / Memos…）先不做——它们各有各的登录方式，
每加一个就多一处 Lucky 规则改动面，收益不如 Emby/ABS 那样天天用。

Calibre-Web 的会话与前两家都不一样，得先摸清（实测）：

- 登录页 `GET /login` 返回表单：`username` / `password` / `csrf_token` / `next`，
  同时下发一份**匿名** session cookie（内容是 csrf token）；
- `POST /login`（带 csrf_token）→ 302 到 `/`，并换上一份**带身份**的
  session cookie：Flask 自足签名（itsdangerous），服务端不存、客户端自足，
  有效期跟着浏览器会话走；
- 带这份 cookie 访问 `/` → 200（不再跳 `/login`）；不带 → 302 到 `/login`。
- 没有对外开放的用户管理接口（`/admin`、`/register` 都是 404），也没有
  `/api/*` 的 api_key 通道——**拿不到长期令牌**，只能靠账号密码。

## 决定

1. **配方 = 服务端代登录 + 把签名 cookie 交给页面写**：
   - `adapters/calibre.authenticate()`：GET `/login` 拿 csrf → POST `/login`
     （账号密码）→ 从 `Set-Cookie` 里取出 session 的值 → 统一成 `{"token": …,
     "user_id": 用户名}`（与 emby/abs 同一形状，vault 不用改结构）；
   - `adapters/calibre.check_session()`：带 cookie GET `/`，200 即有效；
   - `vault.ensure_token("calibre", …)`：会话失效且存了密码 → 静默重登一次；
     没存密码 → 提示重新绑定（与另两家一致）。
2. **cookie 怎么进浏览器**：服务端不能替别的域种 cookie（浏览器只允许本域写
   本域 cookie），所以 `/deck-go` 的帮手页在 book 域上写
   `document.cookie='session=…; path=/; SameSite=Lax'`，再 `location.replace(then)`。
   **应用密码不经过浏览器**——只给一份已经换好的会话 cookie（等价于浏览器自己
   登录后拿到的东西）。
3. **分流前置多一个域**：Lucky 仍只能按域名分流，所以 book 域也要一台前置。
   0013 那台 nginx 扩一个 server block（监听 8398 → Calibre-Web 8083），
   服务/容器顺势改名为 `web-front`（它现在管 Emby 与 Calibre-Web 两个域）。
   Lucky 里 book 那条规则的上游改成 `http://192.168.31.231:8398`。
4. **目的地白名单**：Calibre-Web 允许 `/book…`（搜索结果的详情页）与应用根 `/`；
   其余（`/admin` 等）拒绝——票据只许落回它自己的应用（沿用 0012 的规矩）。
5. **管理员播种**：Calibre-Web 没有长期令牌，`.env` 里给了
   `CALIBRE_USER` / `CALIBRE_PASSWORD` 才在启动时现登一次播种；没给就等本人
   在「应用绑定」里绑一次（其余成员一律自绑，密码不经过别人）。
6. **页面**：绑定面板多一行 Calibre-Web；点卡片时按链接形状识别 Calibre
   （`/book…` 或 `book.tinyseven.cc`）并改走票据。

## 备选方案与落选原因

- **把账号密码交给浏览器，让页面自己去登录**：也能成（页面 POST `/login`），
  但密码会在浏览器里出现一次（应用域、TLS 之下）。服务端先换好会话、只递 cookie，
  少让密码走一程。落选。
- **让 deck 代理整个 Calibre-Web（同域代管，像 ABS 那样）**：Calibre-Web 的前端
  写死绝对路径（`/book/…`、`/static/…`），挂到 deck 域下会和 deck 自己的
  `/api/*`、静态目录打架；而且它要读 `/data/calibre` 的大库。落选。
- **用 Calibre-Web 的 OPDS token 或 api_key**：这个版本没有对外的 api_key 通道
  （`/api/books?api_key=…` 是 404），OPDS 是给阅读器用的、不是网页端的会话。
  落选。
- **Calibre-Web 也走浏览器自己登录、不递 cookie**：见上，多让密码走一程。落选。

## 数据与接口

- 代码：`adapters/calibre.py` 加 `authenticate` / `check_session`；
  `vault.SERVICES` 加 `calibre`、加 `seed_calibre()`（异步，启动时跑）；
  `handoff.THEN_PREFIX` 加 `calibre: ("/book",)`（并放行应用根 `/`）；
  `main.py` 帮手页加 Calibre 分支（写 cookie）、`_handoff_url_base` 取
  `CALIBRE_PUBLIC_URL`、绑定接口认 Calibre；`users.public_view` 的 vault 标记
  改成跟着 `vault.SERVICES` 走（不再写死两个）。
- 配置：`.env` 新增 `CALIBRE_URL`（内网取数）、`CALIBRE_PUBLIC_URL`（公网链接）、
  可选的 `CALIBRE_USER` / `CALIBRE_PASSWORD`（管理员播种）。
- 部署：`infra/web-front/nginx.conf`（由 `infra/emby-front/` 改名并扩一段）、
  compose 服务 `web-front`（8397/8398）、Lucky 的 book 规则上游改指 8398。
- 测试：`tests/test_sso.py` 加 Calibre 绑定→换票→帮手页写 cookie 的闭环
  （87 个用例全绿，不打真网）。

## 后果

- 换来：Calibre-Web 也能「点书卡直接进」，家人绑一次即可。
- 让渡：Calibre-Web 的会话是**短期**的（浏览器会话级），每次发牌都重新换一份
  cookie；这不影响体验（每次点卡都换），但意味着 deck 侧要多存一份应用密码
  （已加密落盘）以便随时重登——与另两家一致的取舍。
- 风险：Calibre-Web 升级若改登录表单字段（csrf 名字、POST 路径），配方要跟着改；
  已把表单形状写进 recon 与本记录，不是猜的。
- 边界：Lucky 依然只能按域名分流——每加一个要免登录的应用，就多一段前置配置与
  一条 Lucky 规则改动。

## 2026-12-12 返工补充：302 上的会话 cookie 与失效会话判定

独立评审在 commit `d48a599` 上复现出：真实 Calibre-Web 的 `POST /login`
返回 **302 + `Set-Cookie`**，而旧实现用默认跟随重定向的客户端，跟到最终
200 后已经看不到 302 上的 cookie，导致重绑返回 502；失效会话 `GET /` 被
302 到 `/login` 后，旧 `check_session()` 又只看到最终 200，把失效会话判成
有效。本补充把配方里的 HTTP 细节写死（实现与测试同步）：

1. **不跟随重定向**：`authenticate()` 的 `GET /login` 与 `POST /login` 都用
   `follow_redirects=False`。POST 前把登录页下发的匿名 cookie（含 `session`）
   手动带回 `Cookie` 头，避免 `SESSION_COOKIE_DOMAIN` 在 IP 直连时被
   cookiejar 丢弃（与 `book_session._cw_login()` 同一做法）。
2. **结果分类**：401/403 → `AuthError`；302 且 `Location` 含 `/login` →
   `AuthError`；200 但仍是登录页 → `AuthError`；请求成功却没有 session
   cookie → `WriteError`。拿到 cookie 后再用不跟随重定向的客户端访问 `/`，
   只有 200 且不是登录页才算登录成功。
3. **`check_session()` 只认已登录首页**：同样不跟随重定向；只有 200 且
   不是重定向、页面不含密码输入框才返回 `True`。失效会话
   `GET /` → 302 `/login` → `False`；`bindcheck` 因此标 `stale`，不会再把
   失效 token 写成 `bound`。
4. **测试**：`tests/test_calibre_auth_http.py` 用标准库 `http.server` 起本地
   Calibre-Web 替身，覆盖 302 + `Set-Cookie`、错误口令 401、失效会话
   302 → `/login`，并通过真实 `/api/me/bindings/reader`、
   `/api/me/bindings/check`、`/api/handoff/reader` 走一遍；不再只靠
   monkeypatch `authenticate`/`check_session`。
