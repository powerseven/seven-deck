# 0086 · 首页拆原生 ES modules，首屏合并为一次 bootstrap

日期：2026-12-05 状态：已实施
前置：[0054](0054-token-panel-id-collision.md)（DOM 不变量）、[0055](0055-security-headers.md)（CSP/转义）、
[0015](0015-external-bookmarks.md)（外网收藏）、[0025](0025-pwa.md)（SW）、[0045](0045-in-progress.md)（正在进行）

## 背景

`web/index.html` 到本轮前是 2,900 行单文件：403 行内联 CSS、约 2,198 行内联 JS、41 个内联
`onclick`、48 处裸 `fetch`。首屏还发了三次 `GET /api/deck`（初始化、服务区「我的链接」、
可见性）和一次 `GET /api/now`；`/api/deck` 内部的 `inprogress.now_items()` 会实时访问
ABS / 阅读器 / qBittorrent，于是 10 秒内刷两次页面就重复打一遍上游。

## 决定

### 1. 只做首页，原生 ES modules，不引构建链

- `index.html` 只留 head、结构、弹层和一个 `<script type="module" src="/js/boot.js">`；
  CSS 原样搬到 `web/css/index.css`。
- JS 按职责拆成 15 个文件：`boot/api/dom/deck/services/now/player/player-state/player-session/
  ask/autogo/markdown/admin/pages/bookmarks`。每个 < 400 行，`index.html` < 500 行。
- `music.html`、`admin.html`、`login.html` 本轮不迁（P3）；它们的 CSP 保持宽松。

**被否的方案**：引入 Vite/Webpack。仓库硬规则 1 是无 Node 构建链；为一次拆分引入
`package.json`、锁文件、构建产物和新的部署步骤，收益不抵成本。

**被否的方案**：保留单文件，只把三段 `<script>` 合并。行数仍超 500，也无法去掉
`script-src 'unsafe-inline'`，不解决本次的核心问题。

### 2. 唯一入口与首屏请求预算

`boot.init()` 是唯一顶层副作用入口，只调用一次 `deck.bootstrap()`：

- 首屏只允许一次 `GET /api/deck`；不再请求 `/api/now`、`/api/me`、`/api/sso-apps`。
- `now` 直接消费 deck 响应里的 `now`；`/api/now` 端点保留，只在用户主动刷新/写回后带
  `?force=1` 出现。
- `/api/services`、书签、团队动态、页面、通知、播放器续播/历史、版本、健康在首屏渲染后
  再加载。
- `/api/sso-apps` 改为第一次点应用卡时按需加载。

**被否的方案**：`now` 懒加载 `/api/now`。会多一次请求，并让 `brief.in_progress` 与列表
再次分叉。

### 3. 统一 `api()` 与事件委托

- `api(path, opts)` 固定 `credentials: 'same-origin'`、默认 `cache: 'no-store'`，负责 JSON
  序列化、401 跳登录（只跳一次，`next` 只收站内路径）、错误 toast、`X-Request-Id` 短码
  展示。`raw: true` 给 SSE/流式响应；`sendBeacon` 是唯一例外。
- 所有内联事件属性改成 `data-action` / `data-input-action` / `data-change-action` /
  `data-key-action`，由 `dom.mountActions()` 合并各模块 action 表后在 document 上委托一次。
- 公共 `toast/modal/confirm/pager` 抽到 `dom.js`；`esc()`/`jsq()` 语义不变，动态 HTML 继续
  `esc()`。

### 4. 后端四处最小改动

- `inprogress.now_items_cached()`：12 秒 stale-while-revalidate。key 含 binding 指纹、
  uid、is_admin、cookie 的 sha256、limit；fresh 不碰上游；stale 立刻回旧值并 single-flight
  后台刷新；miss 的 entry 以 `at=None`（未采集）起步，并发 miss 在 per-key lock 上排队等
  同一次采集，不会拿到空列表；有 miss/force 在途时不再起后台刷新，`force` 会先等
  stale 任务落地再重算，避免互相覆盖。写路径（播放历史/位置/progress、ask confirm）
  调用 `invalidate_now()`。
- `X-Request-Id` 在 `_SecurityHeaders` 生成/回显，`setdefault` 不覆盖路由值；
  `/audiobookshelf/*` 仍不加 deck 头。
- 首页 CSP 用 `_CSP_INDEX`：`script-src 'self'`，`style-src` 保留 `'unsafe-inline'`（仍有
  大量内联 style 属性）；其他页面继续 `_CSP`。
- `/js/*`、`/css/*` 加 `Cache-Control: no-cache`，避免新 HTML + 旧模块。

**被否的方案**：给内联脚本上 nonce。没有内联脚本后 nonce 是多余机制；`'self'` 更简单，
也避免每个响应改写 HTML。

**被否的方案**：把 `now` 缓存做成 `.data` 落盘。12 秒窗口用进程内缓存足够，落盘反而引入
跨进程/跨重启的旧数据和清理问题。

## 兼容性与影响

| 接口/资源 | 变更 | 兼容性 |
|---|---|---|
| `GET /api/deck` | 新增 `X-Request-Id`；`force=1` 同时绕过 now 缓存 | JSON 字段不变 |
| `GET /api/now` | 新增可选 `force` 与 `X-Request-Id` | 旧客户端不传 `force` 走 12 秒缓存 |
| `POST /api/player/*`、`/api/ask/confirm` | 写后清 now 缓存 | 响应不变 |
| `GET /`、`/index.html` | HTML 结构、module 入口、严格 `script-src` | 视觉/交互保持 |
| `GET /js/*`、`/css/*` | 新静态资源，no-cache | 新资源 |
| `/music`、`/login`、`/admin/*` | 不变 | 不变 |

## 验证

- `uv run pytest -q` → 397 passed（原 359 + 本轮护栏与返工回归）。
- `tests/test_frontend_modules.py`：行数、唯一 module 入口、无内联事件、无裸 fetch、相对 import。
- `tests/test_frontend_bootstrap.py`：Node 跑 boot，一次 deck、零 now/me/sso。
- `tests/test_frontend_api.py`：credentials/cache/JSON/FormData/raw、401 只跳一次、错误 toast 带 request id。
- `tests/test_now_cache.py`：fresh/stale/single-flight/失败保留旧值/force/用户隔离/返回副本，
  以及并发 miss 合并、force 与 stale 刷新串行。
- `tests/test_frontend_interactions.py`：Node 行为桩覆盖音乐 tab 空/500/断网不循环、
  `/music` 与应用卡同步 `preventDefault`、重新抓取后健康点重探、暂停写回先于 now 刷新、
  音乐条目 hash 不跳。
- `tests/test_request_id.py`：生成、回显、非法替换、401/404、ABS 跳过。
- 浏览器（1440/980/680/375，浅/深）：首屏 Network 仅一次 `/api/deck`；`?force=1` 只在
  「重新抓取」出现；控制台 0 error、0 CSP violation；无横向滚动。返工后实测：
  空 `/api/music` 只请求 1 次、12 秒后仍为 1 次；首次点「去听歌」不再整页导航；
  首次点应用卡只开一个应用标签；「重新抓取」后健康点仍显示在线并重新探测。

## 已知限制

- `login.html` 的重复 `const NEXT`（基线 B12）不在本轮修，浏览器 UI 登录仍不可用；
  验收用种子会话 cookie。
- 不承诺首屏 TTFB 绝对值；本轮只消除重复请求和 10 秒内的重复上游采集。
- `music/admin/login` 仍是内联脚本与宽松 CSP，留 P3。
