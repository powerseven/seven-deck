# 0016 · MoviePilot 也免登录：JWT 塞进 localStorage["auth"]

日期：2026-10-22 状态：已实施

## 背景

0012～0014 把 Emby / ABS / Calibre-Web 三家做成了「点卡片直接进」。这一轮把
MoviePilot（`mp.tinyseven.cc`，家里追剧用的那个）也加进来。

MoviePilot 的会话与前三家都不一样，得先摸清（都是实测，不是猜的）：

- 它的 web 端是 **hash 路由**（页面在 `/#/dashboard`、`/#/subscribe` 这种）；
- 令牌由服务端签发：表单 `POST /api/v1/login/access-token`（`username` + `password`）
  → 返回 `access_token`（JWT）、`user_name`、`user_id`、`super_user`；
  **端点是连字符的 `access-token`，前缀是 `/login` 不是 `/user`**（写成下划线会 405）；
- 前端把它塞进 Pinia 的 `auth` store，那个 store 开了 `persist`，所以落在
  `localStorage["auth"]`，形状是 `{"token": "<JWT>", "remember": true, "originalPath": null}`；
- 实测：只写这一个键（别的都清掉）再刷新，页面直接进 `#/apps`，不再跳登录。

## 决定

1. **配方**（`adapters/moviepilot.py`）：
   - `authenticate()`：表单 POST `/api/v1/login/access-token` → 令牌；
   - `check_token()`：带 `Authorization: Bearer` 读 `/api/v1/user/current`，200 即有效；
   - 开了**二次验证**的账号会回 401 并带 `X-MFA-Required` 头——这种情况直接说
     「这个账号开了二次验证，deck 代不了」，不猜、不硬试。
2. **注入形状**照抄它自己的前端：`localStorage["auth"] = {token, remember:true, originalPath:null}`。
   写完 `location.replace(then)`，落点形如 `/#/dashboard`（hash 路由）。
3. **落点白名单**要认识 hash：`handoff.THEN_PREFIX["moviepilot"] = ("/#",)`，
   其它路径（`/api/v1/...` 之类）一律拒——票只许落回它自己的应用。
4. **分流前置加一段**（`infra/web-front/nginx.conf`）：mp 域监听 8399 → 内网
   MoviePilot 3000，`/deck-go` 交给 deck；Lucky 里 mp 那条规则的上游改成 8399。
5. **管理员播种**：`.env` 里给了 `MP_USER` / `MP_PASSWORD` 才在启动时现登一次；
   没给就等本人绑（与 Calibre-Web 同款）。
6. **页面**：绑定面板多一行 MoviePilot；卡片按 `mp.` 开头的域名识别；⌘K 面板同走票据。

## 备选方案与落选原因

- **把 JWT 放进 URL**（`/#/dashboard?token=…`）：token 会进地址栏、历史、Referer。
  落选——用 localStorage 注入。
- **让 deck 直接代理 MoviePilot**（同域代管）：MoviePilot 的前端是 hash 路由、
  资源路径是 `/assets/…` 绝对路径，挂到 deck 域下会和 deck 自己的静态目录打架；
  而且它要连 PostgreSQL、跑定时任务，代管面太大。落选。
- **用超级用户的长期 API token**：MoviePilot 的 API token 只能由超级用户在设置里
  生成（`SUPERUSER`），而它换来的也是「这个 token 代表的那个用户」；用家庭成员的
  自己的账号密码更符合 0011「各是各的」。落选。
- **把 MoviePilot 整站搬到 deck 域**：同上，且用户习惯的 `mp.tinyseven.cc` 会变。
  落选。

## 数据与接口

- 新模块：`adapters/moviepilot.py`（只放代登录与验会话）。
- 配置：`.env` 新增 `MP_URL`（内网）、`MP_PUBLIC_URL`（公网）、
  可选的 `MP_USER` / `MP_PASSWORD`。
- `vault.SERVICES` 加 `moviepilot`；`handoff` 加 hash 落点白名单；
  `main.py` 帮手页加 moviepilot 分支、`_handoff_url_base` 取 `MP_PUBLIC_URL`、
  绑定接口认 MoviePilot；启动时 `seed_moviepilot()`。
- 前置：nginx 第三个 server block（8399），Lucky 的 mp 规则改指 8399。
- 测试：`tests/test_moviepilot.py`（4 个：hash 白名单、绑定→换票→帮手页形状、
  端点形状、二次验证的报错），不打真网。

## 后果

- 换来：MoviePilot 也「点卡片直接进」，追剧不用再登一次。
- 让渡：JWT 有效期由 MoviePilot 决定（它的 access token 有过期时间），过期后
  deck 会用存的密码静默重登一次（`ensure_token` 里那套保鲜）。
- 风险：MoviePilot 升级若改了 localStorage 的键名或 store 形状，注入会失效——
  症状是「点进去又回登录页」，把新形状改一行即可（形状出处是它自己的前端代码，
  不是猜的）。
