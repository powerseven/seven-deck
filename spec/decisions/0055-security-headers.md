# 0055 · 安全响应头、`/api/sso-apps` 的登录门、cookie 的 `Secure`，以及内联事件属性里的 JS 串转义

日期：2026-10-26 状态：已实施并部署（四道门槛全绿）。其中「怎么判断走没走 TLS」这一半在部署当天被实测推翻，改法见 [0056](0056-https-detection.md)
前置：[0012](0012-sso-handoff.md)（同域转发与 `no-referrer`）、[0017](0017-one-stop-login.md)（`/api/sso-apps` 是这条建的）、[0048](0048-page-publishing.md)（发布页的 sandbox CSP）、[0051](0051-go-href-escaping.md)（`/go` 的 href 转义）、[0054](0054-token-panel-id-collision.md)（把 `esc()` 不转单引号这条留给本记录）

## 背景

deck 挂在公网上（`https://deck.tinyseven.cc:7777`，Lucky 反代到容器 :9100），
但**一个安全响应头都没发**。0051 修 `/go` 的 href 注入时把这件事照出来了：
deck 源上没有 CSP，所以 0051 那一处转义是唯一防线。当时只修了那一个点，
"deck 到底该发什么头"这个问题被留下来了。

三件事同时悬着：

1. **没有安全头**。没有 CSP（外部域拉脚本没人拦）、没有 `X-Frame-Options` /
   `frame-ancestors`（可以被任意站点套进 iframe 做点击劫持）、没有
   `X-Content-Type-Options`、没有 HSTS（公网明明是 https，却允许被降级到明文）、
   `Referrer-Policy` 靠浏览器默认（0012 只给两个帮手页单独设了 `no-referrer`）。
2. **`/api/sso-apps` 不要登录态**就能拿到整张应用清单，每条是
   `{key, label, host, kind}`——`host` 是主机名片段（`emby` / `audiobook` /
   `book` / `mp.` …），`kind` 是令牌型还是口令型。这张表里没有凭据，
   但它是**踩点材料**：一眼看出这家 NAS 上跑了哪些应用、各自的域名前缀长什么样、
   哪几个是"应用密码会在浏览器里出现一次"的口令型（0017 的那处让渡）。
   同类接口（`/api/deck`、`/api/users`）都有登录门，只有它是敞的。
   接口是 0017 建的，那条记录通篇没提这个接口的权限；从页面形状看，
   大概是**前端调用顺序倒过来决定了后端权限**——`init()` 里
   `loadSSOApps()` 排在 `whoami()` 之前，未登录时也会打一发，
   于是要么接口开着、要么页面每次冷启动多一条 401。这是反的：
   权限该由接口自己定，前端顺序跟着改。
3. **cookie 没有 `Secure`**。`deck_session` / `deck_saved` 是 `httponly` +
   `samesite=lax`，但明文请求上照样发、照样收。

外加 0054 留下的那一条：页面的 `esc()` 只转 `& < > "`，**不转单引号**，
而它被用在 8 处内联事件属性的 JS 串参数位上（`onclick="fn('${esc(x)}')"`）。

## 决定

### 1. 一个 `_SecurityHeaders` ASGI 中间件，`setdefault` 语义

发五个头 + 条件发 HSTS。两条纪律，都是**不覆盖、不外溢**：

- 用 `MutableHeaders.setdefault`，不是赋值。路由自己设过的头一律不动：
  `/pub/{slug}` 的 sandbox CSP 是 0048 定的隔离机制，被换成全站 CSP
  等于取消隔离；`_go_page` / `/deck-go` 的 `Referrer-Policy: no-referrer`
  是 0012 定的（票据在 URL 里，不许漏给第三方），
  `strict-origin-when-cross-origin` 会把它放宽。
- `/audiobookshelf/...` 整条前缀跳过（`_NO_SEC_HEADERS`）。那是 ABS 自己的
  页面，deck 只做同域转发（0012）；替第三方应用定 CSP 只会把它弄坏，
  它的资源形状不由我们说了算。

中间件注册在 `_NoCacheHtml` **之后**，所以在洋葱最外层，
静态文件、JSON 接口、`/go`、`/pub`、404 全都过它。

CSP 按页面**实际**用到的东西定，不是抄模板（逐条实测过）：

| 指令 | 为什么是这个值 |
|---|---|
| `script-src 'self' 'unsafe-inline'` | 前端是一整页手写内联 JS（硬规则 1：无构建链）。要上 nonce 就得给每个响应改写 HTML |
| `style-src 'self' 'unsafe-inline'` | 同上，页面里大量内联 `style="..."` 属性 |
| `img-src 'self' data: blob: https:` | 封面走 `*_PUBLIC_URL`（Emby / ABS / Calibre 各自的公网域，0013）；`data:`/`blob:` 给占位图与画布 |
| `media-src 'self' blob:` | 音频一律走 `/api/player/...` 同源代理（0039/0050），不直连上游 |
| `connect-src 'self' ws: wss:` | 页面里 fetch **全是相对路径**（实测 0 处绝对 URL）；`ws:`/`wss:` 留给经 `/audiobookshelf/socket.io/` 转发的 ABS 会话 |
| `frame-ancestors 'none'` + `X-Frame-Options: DENY` | deck 没有需要被别人嵌的场景。两个都发是为了老浏览器 |
| `base-uri 'self'` / `object-src 'none'` / `form-action 'self'` | 页面里没有 `<base>`、没有插件对象、表单只提交给自己 |

**这条 CSP 挡不住 0051 那类属性注入**，这一点必须写在脸上：`script-src`
里有 `'unsafe-inline'`，内联事件处理器（`onclick="..."`）照样跑。
它挡得住的是"从外部域拉脚本/样式"和"把 deck 套进 iframe"。
**注入的防线是转义（0051 + 本记录第 4 条），不是这里。**

HSTS 用 `max-age=2592000; includeSubDomains`（30 天），**不是一年、不加 `preload`**：

- 公网证书是 Let's Encrypt（`CN=tinyseven.cc`，issuer `CN=YR2`），
  2026-10-26 实测 `notBefore=Aug 26 2026` / `notAfter=Nov 24 2026`，
  且**不带 `-k` 的 `curl` 返回 200**——链是可信的，AGENTS.md 里那句
  `curl -sk` 的 `-k` 是习惯，不是必需。
- 但续期归 Lucky 的 ACME 跑，我没法在这次改动里证明它一定会续上。
  证书真死了又有长期 HSTS，浏览器会**拒绝加载且不给「继续访问」按钮**，
  只能等 max-age 过去或清站点数据。`preload` 更狠，那是提交进浏览器内置
  列表的，撤回来要几个月。
- 30 天是"能拿到 HSTS 的好处、又留得出补救窗口"的折中。确认续期在跑之后
  可以提到 `31536000`；那时再单独改这一个常量。

### 2. 认协议只认 `X-Forwarded-Proto`，HSTS 与 cookie `Secure` 都跟着它走

新增 `_is_https(scope_or_headers)`。Lucky 终结 TLS，转发到容器时
ASGI 的 `scheme` 仍然是 `http`，所以只看 `scope["scheme"]` 会**永远判成明文**；
真凭据是 `X-Forwarded-Proto`（取逗号分隔的第一跳，因为可能经过多级代理）。

cookie 的 `secure` **不写死**：登录、切人、退出时重写 `deck_saved` 这三处
都算一次 `_is_https(request.scope)`。写死 `secure=True` 的代价是具体的——
LAN 上还有 `http://<nas-ip>:9100` 的用法（0004 的部署形状），
明文响应上带 `Secure` 的 cookie 浏览器直接不收，**登录成功但立刻掉线**，
而且报错发生在浏览器里，服务端日志一切正常，极难排查。
`delete_cookie` 那几处故意没动：删 cookie 靠的是 `Max-Age=0`，
带不带 `Secure` 都删得掉，改了反而让明文下删不干净。

### 3. `/api/sso-apps` 加登录门，前端把 `loadSSOApps()` 挪到登录判断之后

后端：`_current_user(request) is None` → 401（复用 `_denied_user()`），
和其他 `/api/*` 一致。前端 `init()` 改成：

```js
if (await whoami()) { await loadSSOApps(); load(false); }
```

未登录连请求都不发（省一次注定 401 的往返）；`openBind()` 里本来就会再取一次，
登录后绑定面板不受影响。顺序反过来了：**后端权限不再由前端调用顺序决定。**

### 4. 新增 `jsq()`，8 处内联事件属性的 JS 串参数不再用 `esc()`

这是 0054 明确留给本记录的那一条。`onclick="delUser('${esc(u.id)}','${esc(u.name)}')"`
这个位置要过**两道**解析：浏览器先解属性里的 HTML 实体，再把结果**当 JS 源码跑**。
`esc()` 只管第一道，不转单引号；而单引号在第二道里就是串的边界。

用 Node 的 `vm` 模拟这两步、对页面里**真实那两行**实现跑的（脚本一次性、
放 `/tmp`、跑完删，仓库不引入 Node 依赖，硬规则 1）。13 个名字里，
裸 `esc` 坏 7 个，`jsq` 坏 0 个：

| 名字 | 裸 `esc` 的实际后果 |
|---|---|
| `x');alert(1)//`（14 字，在 `add_user` 的 20 字上限内） | JS 源变成 `delUser('u_abc','x');alert(1)//')` → **`delUser` 和 `alert(1)` 都执行了** |
| `O'Brien` | `missing ) after argument list` → **删除按钮点了没反应**，控制台无报错 |
| `back\slash` | 参数变成 `backslash`，反斜杠被吃掉 |
| `two\nlines` / `cr\rhere` / `crlf\r\nx` | `Invalid or unexpected token`（JS 单引号串里不许有裸换行） |

第二条才是日常会踩的那个：**一个带撇号的普通姓名就能让管理员面板的删除按钮静默失效**，
和安全无关也照样是 bug。

`jsq` 的形状（顺序不能反，理由写在页面注释里）：

```js
const jsq = t => esc(String(t ?? "").replace(/\\/g, "\\\\").replace(/'/g, "\\'")
                              .replace(/\r/g, "\\r").replace(/\n/g, "\\n"));
```

先按 JS 的规矩转（能截断单引号串的只有反斜杠、单引号、换行三样），
**最后**再过一道 `esc` 收属性层（值里的 `"` 会把双引号属性提前关掉，
裸 `&` 会让浏览器把后面的字面量当实体解）。CR/LF 分开转而不是
`/[\r\n]+/g` 折叠成 `\n`——折叠会让名字**被改掉**，`delUser` 拿到的
就不是用户填的那个了。

服务端**不**做净化：`add_user` 只校验 1-20 个字，单引号原样存、原样出，
`tests/test_users.py::test_member_name_keeps_single_quote_verbatim` 把这条钉住。
理由是 `O'Brien` 是合法姓名，砍掉撇号等于把转义责任推给数据、并悄悄改用户输入。
**出口转义才对。**

## 被否方案

- **不加 CSP，只加其余四个头**：CSP 是这五个里最容易把页面弄坏的一个
  （一条指令写窄，封面全裂、音频放不出）。但正因为"弄坏"是可测的，
  而"外部域拉脚本"是不可测的，宁可现在按页面实际形状定一版并用
  `test_csp_keeps_the_single_file_frontend_alive` 钉住宽松处，
  也不要留白。留白的代价是下一次有人加一个外链图标时没人提醒他。
- **只报 `Content-Security-Policy-Report-Only` 观察一阵**：观察期能发现
  "哪条指令会弄坏什么"，但 deck 没有报告收集端点，也没有 CI，
  "观察"实际等于什么都不做；而且 deck 的页面形状是稳定的单文件，
  用测试直接跑一遍就够了，不需要靠线上流量试。
- **给内联脚本上 nonce，去掉 `'unsafe-inline'`**：这是真正堵注入的做法，
  代价是每次响应都要重写整页 HTML 给每个 `<script>`/`<style>` 塞 nonce——
  而这个页面是一整块手写内联 JS，塞完还得处理 `onclick="..."`
  （nonce 管不了内联事件属性，那要 `'unsafe-hashes'` + 逐个算哈希）。
  等于为单文件前端引入一套响应改写机制，与"可直接 scp 上 NAS"的设计冲突。
  真要做，前提是先把 `onclick` 全换成 `addEventListener`（见"可以做但这次没做"）。
- **HSTS 直接上一年 + `preload`**：一年是评分网站要的数字，`preload` 是
  内置列表。但续期没被证明在跑（证书 2026-11-24 到期，2026-10-26 实测
  仍是 8-26 签发的那张，**30 天续期窗口刚开、还没动静**），
  一旦没续上，一年 HSTS 意味着这一年里浏览器都拒绝加载且不给绕过按钮。
  评分不值这个风险。
- **cookie 写死 `secure=True`**：一行搞定，公网上更严。但 LAN 上
  `http://<nas-ip>:9100` 会当场登不出去（见上）。deck 是家里用的，
  LAN 明文访问是**在用的路径**，不是遗留。
- **把 `_is_https` 交给 Starlette 的 `TrustedHostMiddleware` / uvicorn `--proxy-headers`**：
  uvicorn 的 `--proxy-headers` 确实会把 `X-Forwarded-Proto` 折进 `scope["scheme"]`，
  看起来更标准。但它是**启动参数**，而容器里的启动命令由 compose 定；
  改它意味着改部署、且一旦谁在别处直接 `uvicorn` 起（本机开发就是这么起的）
  行为就不一致了。写在代码里、只认一个明确的头，可测且与启动方式无关。
  代价是要自己处理多级代理的逗号列表——已经处理了。
- **`/api/sso-apps` 不关门，改成返回脱敏清单**（去掉 `host` 片段与 `kind`，
  只留 `key` 和 `label`）：能减少踩点材料，但绑定面板要的恰恰是
  "这个应用长什么样、要不要绑"，脱敏完前端就得再找地方拿。
  而且脱敏是**猜哪些字段敏感**（`host` 是片段不是全名，算不算敏感？），
  关门是**不需要猜**。同类的 `/api/deck`、`/api/users` 都是关门的，
  一致性也站这边。
- **`esc()` 里直接加 `'` → `&#39;`**：看着像加固，两头不讨好。
  `&#39;` 在属性里会被 HTML **解回** `'`，JS 那层照样截断（洞没堵上）；
  而正常名字里的撇号会变成一个解不开的实体，`onclick` 解析失败，
  按钮点了没反应。`tests/test_web_dom.py::test_esc_must_not_escape_single_quote`
  专门拦这个"顺手加固"。
- **把 `onclick="fn()"` 全换成 `data-*` + 事件委托**：这是根治——没有内联 JS
  就没有"两道解析"这回事，nonce 也能上了。但页面里有几十处 `onclick`，
  换完要逐个验行为（拖拽、播放、弹层这些静态测不出来），
  不该塞进一条安全头记录里。留给以后单独一条。
- **服务端给成员名做字符白名单**：见"决定 4"，`O'Brien` 是合法姓名。

## 后果

- 全站响应戴上 CSP / `nosniff` / `X-Frame-Options: DENY` /
  `Referrer-Policy` / `Permissions-Policy`，TLS 上再多一条 HSTS。
  `/pub/{slug}` 的 sandbox CSP、两个帮手页的 `no-referrer`、
  `/audiobookshelf/...` 的原样透传，三处都保持不动，各有测试守着。
- `/api/sso-apps` 未登录返回 401。**外部若有脚本在没登录的情况下打这个接口，
  从此拿不到数据**——本机 `.data` 里查不到有谁在用（接口不留访问日志），
  部署后要留意容器日志里的 401。
- 成员名里的撇号不再弄坏管理员面板的删除按钮；
  带 `');alert(1)//` 的名字也只是**一个名字**，不再执行 JS。
  既有的成员名不用改：修的是出口，不是存量数据。
- 测试基线 287 → **302**（新增 15 条）：
  `tests/test_security_headers.py` 10 条、`test_sso_apps.py` 1 条（登录门）、
  `test_web_dom.py` 3 条（转义器与上下文配对）、`test_users.py` 1 条（可达性）。
- **真浏览器验过一遍**（2026-10-26，本机起服务、`DECK_DATA_DIR` 指临时目录、
  `QB_URL` 指死地址以免碰真 qb；浏览器是 Chromium，不是仓库的依赖）：
  - 登录页与登录后的首页**控制台零报错、零 CSP 违规**；
  - 封面图（Emby / ABS 的公网域，`img-src … https:`）正常加载，
    24 张服务卡、正在进行的三张卡、外网收藏全部渲染——
    说明这套 CSP 没有把页面弄坏；
  - `/deck-go` 坏票据仍然 `no-referrer` + `no-store`（没被中间件放宽）；
  - `/go` 从来就没有 `no-referrer`（那是 `/deck-go` 的），它现在戴全站那条
    `strict-origin-when-cross-origin`——跨站跳转只送源、不送 query，
    收藏地址不会漏，不是回退；
  - 明文 http 下**没有** HSTS（符合预期，LAN 用法不受影响）；
  - 成员管理里新建一个叫 `x');alert(1)//` 的成员，列表正常渲染；
    点它的「删除」按钮，**只弹出一次确认框**（文案里名字完整），
    没有 `alert(1)`——改前这里会真的执行注入的那句。
  没验的两样：音频播放（`media-src 'self' blob:`，真播会往 ABS 写进度，
  不碰）与 ABS 的 socket.io（`connect-src ws:`，只在代登录页用）。
- 红绿验过。第一版红证明不合格——把 `main.py` 里新增的 `_CSP` 等常量
  stash 掉只会得到 `ImportError: cannot import name '_CSP'`，那是导入错误
  不是行为失败。改成临时插 `_RED_PROOF = True` 脚手架（4 处）后得到
  **5 failed / 14 passed**，其中 5 条正是"应该变绿的行为"，
  另外 5 条是故意写的"不许弄坏"守卫（`/pub` 的 sandbox、`/deck-go` 的
  `no-referrer`、`/audiobookshelf` 的透传等），两个方向都该绿。
  验完把 4 处脚手架全撤了，并 grep 确认仓库里没有 `_RED_PROOF` 残留。
  `jsq` 那两条同理：改前 `test_no_html_only_escaper_in_js_string_slot`
  报出 9 处命中、`test_jsq_escapes_the_three_js_string_breakers` 报"页面里没有 jsq"。
- **遗留 1（HSTS 的前提没被证明）**：证书 2026-11-24 到期，
  2026-10-26 实测仍是 2026-08-26 签发的那张。Let's Encrypt 的 30 天续期窗口
  大约在 10-25 打开，**窗口刚开还没动静**，所以现在断言"续期坏了"太早，
  但也确实**没有证据说明它在跑**。30 天 max-age 就是为这个不确定性留的余地。
  该做的是去 Lucky 看证书任务、或在 11 月初复查一次 `notBefore` 有没有变。
  复查没变就是真出事了——那时 deck 公网入口会在 11-24 之后不可用，
  且有 HSTS 的话连"继续访问"都点不了（LAN 按 IP 访问不受 HSTS 影响，
  这是逃生口，也是为什么 30 天的代价可以接受）。
- **遗留 2（`X-Forwarded-Proto` 是可伪造的头）**：`_is_https` 认这个头，
  而它是客户端能自己塞的。直连容器 :9100 时塞 `X-Forwarded-Proto: https`
  就能让服务端以为在 TLS 上，从而发出 HSTS 和 `Secure` cookie。
  这两样都**不授予任何权限**（拿不到别人的会话，也读不到数据），
  最坏的后果是给某个直连用户自己发了一条他其实用不上的 HSTS。
  要真堵，得在 Lucky 那一层强制覆写这个头（而不是让 deck 猜），
  那是部署侧的事，本记录做不到，只把账记在这。
- **可以做但这次没做**：
  - `Permissions-Policy` 只关了 geolocation/microphone/camera 三个。
    页面确实一个都不用（实测无 `getUserMedia` / `geolocation`）。
    其余几十项特性没逐个列，因为列全了也只是噪音；
    真要用某项时再加白名单。
  - 没有 `Cross-Origin-Opener-Policy` / `Cross-Origin-Embedder-Policy`。
    `COEP: require-corp` 会要求每个跨源封面都带 CORP 头，
    而封面来自 Emby/ABS/Calibre，那些响应头不由我们说了算，加了就是全站裂图。
  - `onclick` → `addEventListener` 的大改（见被否方案最后一条）。
  - `/go` 与 `/deck-go` 之外，`Referrer-Policy` 全站用
    `strict-origin-when-cross-origin`。更严的 `no-referrer` 全站发也安全
    （deck 没有依赖 referrer 的逻辑），但会让 `/go` 跳出去的目标站
    看不到来源统计——那正是 0047 想要的效果之一，所以没一刀切。

## 部署当天的更正（2026-10-26，四道门槛之后）

上面「遗留 2」说 `X-Forwarded-Proto` 是可伪造的头——**真实情况比这更糟：
它在公网上根本不存在。** 部署后用 `curl -skI` 核公网响应头，HSTS 一条都没发；
同样的代码在内网注入 `X-Forwarded-Proto: https` 就正常。原因是 Lucky 终结 TLS
后不传这个头，而应用域名那层 nginx 还会按自己收到的 http 写成 `http`。
于是「HSTS 与 `Secure`」这一半在公网是空转的。

判据已改成「Host 是不是配置里的公网域名」，理由与被否方案见
[0056](0056-https-detection.md)。本记录前半部分（头的内容、`setdefault` 语义、
`/audiobookshelf` 不外溢、`jsq` 转义）不受影响。
