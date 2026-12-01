> **编号说明（2026-11-29）**：本记录编号保留不变。另有历史 SSO 记录曾用同一编号，已顺延为 [0082](0082-service-address-policy.md)。

# 0075 · 音乐页与 deck 登录绑定：页面本身也要过门

日期：2026-11-12 状态：已实施
前置：[0072](0072-music-page.md)（音乐页）、[0055](0055-security-headers.md)

## 背景

0072 只把**接口**放在登录门后（`_current_user`，未登录 401），页面 `web/music.html`
仍由 `FileResponse` 直接下发。后果：公网拿到 `https://deck.tinyseven.cc:7777/music`
就能看到页面骨架，前端拿到 401 才自己跳登录——「裸链接能进」这件事本身就不该发生；
而且页面里的结构、文案、接口路径都白送了。

另外登录页登录成功一律 `location.href = '/'`，从 `/music` 被踢出去再登录会落到首页，
还得再点一次。

## 决定

1. `GET /music` 与 `GET /music.html` **都在服务端校验会话**：
   - 未登录 → `307` 到 `/login.html?next=/music`（用 307 保留原始方法语义，GET 等价 302）；
   - 已登录 → 返回页面，并带 `Cache-Control: no-cache`。
   - `/music.html` 也注册路由：静态挂载在 `/`，不显式拦就会被 `StaticFiles` 直接吐出去。
2. 登录页支持 `next` 回跳：
   - 只接受**站内绝对路径**（以 `/` 开头且不是 `//`），否则回 `/`；
   - 三个跳转点（已登录 boot、免密切换用户、密码登录成功）统一走同一个 `NEXT`。
3. 与 deck 的账号体系绑定：能进 `/music` = 有 deck 会话，不引入第二套密码。
4. 接口维持原状：`/api/music/*` 未登录 401，双层一致。

## 被否方案

- **只靠前端跳转**：页面 HTML 已经下发，等于把结构送出去了；且禁 JS 就停在那。
- **给 `/music` 单独加 Basic Auth / 固定口令**：与 deck 账号两套凭据，家里人要记两份，
  也无法按人区分收藏与最近播放（0074 按 user id 存）。
- **在 Lucky 层加访问密码**：只挡域名，不认 deck 会话；内网直连 `IP:9100` 仍可绕过，
  且改 Lucky 属于用户/七小家的边界。
- **把页面挪到非静态目录再靠 404**：`StaticFiles` 对未知路径的行为依赖顺序，不可靠；
  显式路由 + 显式校验才是确定的。

## 验证

- 未登录：`GET /music` → `307`，`Location: /login.html?next=/music`；`/music.html` 同样 307。
- 已登录：`GET /music` → `200`。
- 公网：`https://deck.tinyseven.cc:7777/music` → 307 到公网登录页；`/login.html` → 200。
- 登录页源码含 `const NEXT`，且拒绝 `//evil.com`。
- `uv run pytest -q` 全绿。
