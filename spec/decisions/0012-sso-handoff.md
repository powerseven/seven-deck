# 0012 · 跨应用免登录：点卡片直接进应用，不再见登录框

日期：2026-10-22 状态：已实施

## 背景

0011 落了「家人各自看各自的进度」，但点卡片进 Emby / Audiobookshelf（下称 ABS）时，
如果这台设备从没登录过那个应用，还是要见一次登录框。应用的会话存在**它自己域名**的
localStorage 里，deck 在别的域上无法注入。

缺口在本轮补上，前提是两个实测事实（round 内在真机验证过）：

- ABS 的 web 与 API 本来就住在子路径 `/audiobookshelf/` 下（`routerBasePath`，
  `recon/audiobookshelf.md`），把同路径接到 deck 域名下就**无需改写**；
- Emby 的 web 客户端认 `localStorage["servercredentials3"]`
  （官方 apiclient `credentials.js` 的 StorageKey），启动时读它恢复登录态。

另外页面上没有全局敢存密码——`tinyseven`（管理员）在两家应用的长期密钥本来就在
`.env` 里（`EMBY_API_KEY` / `ABS_API_KEY`），读进度一直在用，没必要让它再登一次。

## 决定

1. **ABS 与 deck 同域同居**（decisions/0005 的「取数地址和输出地址分开」不受影响，
   代理目标是内网 `ABS_URL`，页面给的链接是本域）：
   - `proxy.py` 把 `/audiobookshelf/{path}` 按方法无差别转发到内网 ABS 同路径，
     HTTP 边收边给（音频 `Range` 照搬），socket.io 的 WebSocket 双向转发
     （`/socket.io/*` 与 `/audiobookshelf/socket.io/*` 两个根都接，老版本两个都在用）；
   - **代理是哑管道**：不做鉴权、不改写路径、不注入东西。身份由 ABS 自己用
     Bearer/JWT 判断；
   - **封面留在 `audiobook.tinyseven.cc`** 不搬家：封面图不需要登录态，搬过来
     反而把 `/api/*` 命名空间搞混（deck 自己的 API 占着）；
   - ABS 挂了返回 502 文本，不拖垮整页（沿用硬规则 3）。
2. **Emby 走一次性票据 + 帮手页 `/deck-go`**：
   - 首页拦截「Emby 应用卡」的点击（`href` 含 `/web/`），先 `POST /api/handoff/emby`
     换一张票据，再打开 `https://emby.../deck-go?ticket=…`；
   - `/deck-go` 要求 Lucky 在 **emby 那条反代规则**上加一个 location：`/deck-go → 9100`
     （deck 端口）。ABS 的票据落在 deck 域自己，不需要这条；
   - 帮手页只做一件事：把「这个人」的 `servercredentials3`（读-改-写，保留别的站点条目，
     `ManualAddress=location.origin`、`ConnectionMode=1`）写进本域 localStorage，
     然后 `location.replace(then)` 进应用；会话不牢靠时应用的登录框自己会出现，
     本页绝不挡道。
3. **票据**（`handoff.py`）：HMAC-SHA256 签名（密钥从 0011 会话密钥域分隔派生，不落新文件），
   负载 `{svc, uid, then, host, exp, jti}`；**TTL 30 秒、单次使用**（内存 jti 表，自动剪枝）、
   绑定应用与域名（deck 域 / emby 域，防拿票去别的站重放）；`then` 有白名单
   （abs：`/audiobookshelf…`；emby：`/web…`），长度封顶，拒绝 `://`。
   票据 30 秒有效但单次，所以即使被截获也几乎立即作废——它只值一次 30 秒内的跳转。
4. **凭据库**（`vault.py`）：`.data/vault.json`，按「deck 用户 × 应用」一行：
   `{username, password, token, token_user_id, server_id}`，整段 JSON 用 Fernet 加密落盘
   （`.data/vault.key`，首次生成，权限仅本用户）。Token 过期时若有密码则**静默重登**，
   没密码则报「请到应用绑定重新绑定」。
5. **管理员零密码播种**：`seed_from_env()` 在启动时把 `EMBY_API_KEY` / `ABS_API_KEY`
   （本来就是 tinyseven 本人的长期令牌）播到**管理员** deck 账号名下，`password=""`。
   管理员的免登录开箱即用；家人不受影响（各绑各的）。重复执行无害（只播没绑过的）。
   Emby 的 `server_id` 不硬编码，未带时在发牌前现取（`GET /System/Info`）。
6. **家人自绑**：首页「应用绑定」面板（钥匙图标）填**自己在该应用里的**账号+密码，
   服务端真登录一次验明正身（Emby `AuthenticateByName` 带 `X-Emby-Authorization` 头；
   ABS 老版本是 `POST /login`），成功才落库。应用密码只经过本人与 deck，不经过别人。
   绑定/解绑在 `.data/writes.log` 记一行（不含任何秘密）。**不做删除类操作**（沿用 0008，
   解绑只清 deck 侧记录，不动应用本身）。
7. **页面行为**：`/api/me` 返回 `vault: {emby: bool, abs: bool}`；绑定过的人点卡走票，
   没绑定的照旧直开（该见登录框见登录框）。ABS 卡在浏览器已持有 token 时直接开，
   免一步。

## 备选方案与落选原因

- **Emby 也做同域同居代理**：Emby 前端写死大量绝对路径（`/web/…`、socket 根在域名
  根上），改写面大且它升级容易踩碎；且 deck 域的 `/api/*` 命名空间已被自家 API 占用。
  ABS 能同居纯因为它官方支持 `routerBasePath`——EMBY 没有等价物。落选。
- **不存密码、只播管理员密钥，家人 reload 时再登**：家人会最快地发现「用起来还要登」，
  这轮就被打回。落选——见后果里的让渡说明。
- **Authelia/Authentik 之类的真 SSO**：0011 已论证（NAS 上没装、Emby/ABS 的
  「反代头即认证」面更广）。落选。
- **自己写 AES-GCM 以免引 cryptography**：标准库没有带认证的对称加密；自己拼
  AES-CMAC/HMAC-then-encrypt 属于「不该手写的密码学」。Fernet 即「认证加密 + 时间戳
  + 版本化」。**新依赖 `cryptography>=42,<46`**（uv 管理），只被 `vault.py` 引用，
  无第二个使用点。
- **票据放 cookie / 长效 link**：长效票据被转发/收藏后就变成第二把永不过期的钥匙。
  30 秒+单次才配得上「替别人开门」的说法。落选。

## 数据与接口

- 存盘：`.data/vault.json` + `.data/vault.key`（Fernet 密钥，写盘后收紧到 0600）；
  票据签名密钥不落新文件——从 0011 的会话密钥域分隔派生（`HMAC(session_key, "handoff")`）。
  三者都不进 git。
- 新模块：`vault.py`（凭据库+播种+静默重登）、`handoff.py`（票据）、`proxy.py`（ABS 代管）。
- 新接口：`GET /api/bind`（本人绑定状态+账号名）、`POST /api/bind/{svc}`（本人绑定，
  真登录验证）、`DELETE /api/bind/{svc}`（解绑）、`POST /api/handoff/{svc}`（换票，
  400=没绑定）、`GET /deck-go`（帮手页，应用域）。
- 代理路由：`/audiobookshelf/{path}`（GET/POST/PUT/DELETE/PATCH/HEAD/OPTIONS）、
  WebSocket `/socket.io/*` 与 `/audiobookshelf/socket.io/*`。
- 页面：应用绑定覆盖层（Esc 关）、点击拦截、`/api/me` 的 `vault` 布尔位。
- 测试：`tests/test_sso.py` 16 个（凭据库加解密/篡改/播种、票据全矩阵、绑定全生命周期、
  两家 helper 输出形状、代理 MockTransport 转发），不打真网。

## 后果

- 换来：管理员点卡即进（EMBY_API_KEY / ABS_API_KEY 的令牌直接用）；家人绑定一次后
  该设备永久「点卡即进」；ABS 顺带获得了 deck 域下的原生访问路径。
- 让渡（说明白并存疑的）：**给家人存的应用密码**部分回退了 0011「不存家人密码」的
  承诺。缓解：Fernet 加密落盘、密钥只在本机、不做删除类操作、审计不留密码；但
  deck 主机被完整攻破时这层加密挡不住同主机的攻击者（`.data/vault.key` 就躺在旁边）。
  管理员例外：播种的密钥**无密码、不重登**，失效只会提示重新绑定，而不是拿什么去重试。
- 风险：应用改版（Emby 换 StorageKey、ABS 换 token 形状）时 helper 要跟着改——已经
  在 recon 记下了出处（credentials.js / ABS web 的 localStorage），不是猜的。
- ABS 代理把一个服务的稳定性接到首页域下；它挂了是 502 文本，不影响 deck 其余功能。

## 后续（本条记录不改写，只补指针）

- 实施中实测：Lucky 2.20.2 **无法在同一域名内按路径分流**（规则模型无路径字段、
  模块里只有按 SNI 的 `web_snirouting`）。因此「把 `/deck-go` 落在 emby 域名下」
  这一步改由一台 nginx 前置承担——见 `spec/decisions/0013-emby-path-split.md`。
  本条第 2 点里「Lucky 加 location」的说法以 0013 为准。
- **认应用要看主机名，不能看子串**（实施中踩过）：「audiobook.tinyseven.cc」里含
  「book.tinyseven.cc」，按子串判会把 ABS 的服务卡认成 Calibre-Web，点进去跑到
  book 域去了。现在统一按 `hostname` 判断，并且**落点要跟 token 所在的那个域一致**
  （ABS 的 token 在 deck 域 → ABS 落在 deck 域的 `/audiobookshelf/`）。

## 后续（2026-10-25）

本条写下的 `adapters/abs.py:authenticate()` 从落地那天起就漏了导入
（`WriteError` / `AuthError` 都没引），六条错误路径全部抛 `NameError`，
免登录页因此把「密码填错」说成「应用那边暂时联系不上」。已在
[0053](0053-abs-auth-error-taxonomy.md) 修掉，并把「测试里被替身换掉的函数
等于没测」立成规矩——这个 bug 能活这么久，是因为唯一碰到它的测试
把真函数 monkeypatch 成了假的。

## 后续（2026-10-26）

本条定下的两样东西现在旁边多了一层全站安全头中间件
（[0055](0055-security-headers.md)），两处都特意留了口子：

- 两个帮手页（`_go_page` / `/deck-go`）的 `Referrer-Policy: no-referrer`
  **不被中间件放宽**成全站那条 `strict-origin-when-cross-origin`。
  理由还是本条的：一次性票据在 URL 里，不许漏给第三方。
  中间件用 `setdefault`，路由自己设过的头一律不动；
  `tests/test_security_headers.py::test_deck_go_failure_keeps_no_referrer` 守着。
- `/audiobookshelf/...` 整条前缀**跳过**中间件（`_NO_SEC_HEADERS`）。
  那是 ABS 自己的页面，deck 只做同域转发；替第三方应用定 CSP 只会把它弄坏，
  它的资源形状不由我们说了算。
  `tests/test_security_headers.py::test_abs_proxy_path_is_skipped` 守着。

## 勘误（2026-11-29，[0083](0083-normalization-cleanup.md)）

本条上线后被改过三处，原文与代码已经不一致。按「不改写历史」，正文不动，勘误记在这里：

1. **票据不再是「一次性」**：2026-11-01 起改为 `REUSE_WINDOW=60` 的**幂等**票据。
   手机浏览器（夸克等）会对同一 URL 做预取/重试/中继页二次请求，一次性票据会被预取那一次
   悄悄消耗掉，真正导航时报「票据已经用过一次了」而白屏。签名、过期、域名、用户绑定照旧校验。
2. **Emby 凭据的字段名是 `LastConnectionMode`，不是 `ConnectionMode`**：Emby 4.9.3 的
   `credentials.js` 只认前者，写错会被当成「无效的注入」，页面照旧弹登录框（2026-11-03 实测）。
3. **落点白名单曾整个失效**：`check_then()` 拿 `then_prefix` 当白名单，而多数应用是 `then_prefix="/"`，
   于是 `/api/users`、`/etc/passwd`、`//evil.example/x`、`/%2e%2e/...` 都能被签成跳转目标。
   现改为读 `AppSpec.allow_then`（显式前缀元组）并加硬拒绝，见 0083 §6。
   同时 `landingOf()` 补回被丢掉的 `hash`——Emby 的详情页全在 `#!/item?id=…` 里，
   两条必须同一次提交，否则「修了安全边界、坏了产品链路」。
