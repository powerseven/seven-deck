# 0019 · 一站式登录补全：Dockge / Lucky 配方勘误 + Octop / WeKnora / Hermes 入表 + dsh 明确不做

日期：2026-10-23 状态：已实施
前置：[0017 一站式登录](0017-one-stop-login.md)、[0018 DSM 全家](0018-dsm-photos-drive.md)

## 背景

0018 上线后用户点名「还有 octop weknora hermes dsh」，同时反馈
**dockge 和 lucky 的密码明明是对的但在 deck 这边绑不上**（网页上能输对）。

把这两个「绑不上」当 bug 查到根，顺带把点名的四个应用全部侦察了一遍
（公网拨号 + 前端 JS 拆包 + 浏览器挂钩子），结论如下。

## 决定

1. **Dockge 配方勘误（这是「绑不上」的根）**：Dockge 的登录不是 REST，
   唯一入口是 socket.io 的 `login` 事件；服务端（`main-socket-handler.ts`）
   签名是 `socket.on("login", async (data, callback => …))`——**第一个参数
   必须是对象 `{username, password, token}`**，成功回调 `{ok, token}`，
   JWT 存 `storage()["token"]`。0017 初版按位置参数发
   （`emit('login', user, pass, '', cb)`），dockge 把整个对象拆到
   `data.username` 里全是空 → 永远 `authIncorrectCreds`。
   现在：帮手页注入 JS 与服务端代登（`adapters/dockge.py`，engine.io
   轮询，httpx 实现，零新依赖）都按对象形状发。真服务哑凭据实测回
   `authIncorrectCreds`——形状对了、只剩凭据错了。
2. **Lucky 配方勘误（第二个根）**：`POST /api/login` 的请求体字段是
   **大写的 `Account / Password / TwoFA`**（还有 `type/token` 空串）。
   小写字段会被当成空账号 → `IncorrectAccountOrPassword`。
   成功回 `{ret:0, token}`；后续请求带 **`Lucky-Admin-Token`** 头
   （不是 Bearer）。0017 初版用了小写字段，是 lucky 绑不上的根。
   注意：**浏览器侧的令牌包装在 `localStorage["lucky"].token` 里**，
   注入按整个对象写。`ret=13` 表示要两步验证，报错不硬试。
3. **Octop / WeKnora / Hermes 入表**（`kind=localstorage` 三连，一个适配器
   一张表行的承诺继续兑现）：

   | 应用 | 登录口 | 回包 | 存储键 |
   |---|---|---|---|
   | Octop | `POST /api/auth/login` `{username,password}` | `{access_token}` | `localStorage["auth_token"]`，请求头 `X-Octop-Access-Token` |
   | WeKnora | `POST /api/v1/auth/login` `{email,password}`（登录名必须是邮箱） | `{success,token,refresh_token,user}` | `localStorage["weknora_token"]`（+`weknora_refresh_token`） |
   | Hermes | `POST /api/auth/login` `{username,password}` | `{token,userId,theme}` | `localStorage["hermes_api_key"]` |

   - **Octop 开了滑块验证码**（`/api/auth/captcha` 回 `{"provider":"slider"}`）。
     哑凭据实测：带不带 captcha_token 都回 `AUTH_FAILED`，说明服务端在
     密码之后才轮到验证码。若绑定真被 `CAPTCHA` 类错误拦下，适配器给
     明说「deck 代不了，请到 Octop 自己页面登一次」——不猜测、不硬试。
   - **WeKnora 的 400 是邮箱格式校验**（`LoginRequest.Email` tag 失败），
     不是协议错；映射成明确的 AuthError 提示「登录名必须是邮箱」。
4. **凭据库补一项 `refresh`**：`set_credential`/`update_token`/
   `get_credential` 带上可选的刷新令牌（WeKnora 用），绑定存一遍、静默
   重登保留、帮手页注入时一起写——避免短命 access_token 到期就掉登录。
5. **dsh 明确不做**：`dsh.tinyseven.cc` 根路径就是
   `401 + WWW-Authenticate: Basic realm="dsh-admin"`——这是一道
   **代理层 Basic 认证门**，不是应用自己的登录页。浏览器收到这种响应会
   弹自己的原生账号框，任何注入式免登录都够不着（JS 不能替浏览器答
   Basic 挑战；URL 里夹 `user:pass@` 的写法已被现代浏览器废弃禁用）。
   进表反而会给出一个假选项。留档说明，不实现。
6. **部署三件套**：前置加三个 server block（octop→8407、weknora→8408、
   hermes→8409，上游 8088/18800/6060）、compose 加端口映射、Lucky 三条
   规则改指前置。

## 备选方案与落选原因

- **Octop 走 browser_login 服务滑块验证码**：滑块要人手拖，帮手页的
  自动 JS 同样解不了，反而多一次跳转。保持 `localstorage`、被验码
  拦下时给清楚的报错。落选。
- **WeKnora 用 refresh_token 换新 access_token 的静默续期`
  （`POST /api/v1/auth/refresh`）**：续期端点存在，但绑定场景里
  access_token 失效概率太低、且 refresh_token 本身也会到期；先把
  refresh 存下来注入，真出现掉登录再静默重登（已有机制）。落选——
  多一条路径多一种坏法，收益没到。
- **dsh 用「Basic 凭据反代时注入 Authorization 头」**：deck 的前置
  （web-front）只挂在 octop/weknora/hermes 这些新分流口上;dsh 的
  Basic 门在它自己的 nginx/应用层，deck 没有它的反代权，替浏览器
  回 Basic 挑战做不到。落选。
- **Dockge 用 engine.io websocket 长连接**：websocket 在自家 httpx
  客户端要引依赖或手写升级握手;轮询模式（XHR polling）就是
  dockge 前端自己也用的形态，逐包回放即可，零新依赖（工程约定
  第 1 条的延伸）。落选。

## 落选备选里值得说明的一处

Dockge 服务端代登（`adapters/dockge.py`）跑在 deck 进程里，用自己的
engine.io 轮询客户端完成 socket.io 会话——它和帮手页注入 JS 是**两条
等价的登录路径**（0017 的既有安排：能用 browser_login 的应用两者都有）。
Dockge 两条都实现了，绑定验活走服务端，点卡片走帮手页。

## 后果

- 支持免登录的应用 **11 → 14 个**（+octop、weknora、hermes；dsh 明确不做）。
- 绑定面板续 14 行，可滚动不截断（0018 修）。
- `git diff` 层面：`sso.py`（两处勘误 + 三行表 + 三个注入模板）、
  `adapters/dockge.py`（对象形状重写）、`adapters/lucky.py`（大写字段）、
  `adapters/octop.py`/`weknora.py`/`hermes.py`（新）、`vault.py`（refresh）、
  `config.py`（DOCKGE_URL/OCTOP_URL/WEKNORA_URL/HERMES_URL）、
  `main.py`（render 值 + set_credential 带 refresh）、
  `infra/web-front/nginx.conf` 12 个 listen 段（8397–8409）、
  `compose.yaml`、`.env.example`、测试 8 个新增（`tests/test_sso_apps.py`，
  共 111 全绿）。
- 待用户做的事：dockge / lucky / octop / weknora / hermes / stirling
  六个应用的密码要本人到「应用绑定」里填一次（管理员的 DSM 系与
  Emby/abs/calibre/mp/qb/filestation 已绑）。绑定后点卡片即达。
