# 0069 · Calibre-Web 换成 Foliate 阅读引擎（/folio 阅读页）

日期：2026-10-29｜状态：已上线（静态校验通过，视觉验收待用户浏览器确认）

## 背景

用户问「Readest 是开源的吗？能不能把它的阅读体验做到 Calibre 的阅读里」。
目标：**管理仍在 Calibre-Web，点书就直接用好的排版读**，不来回切换应用。

## 许可事实（决定了可行性）

| 项目 | 许可 | 含义 |
|---|---|---|
| Readest | **AGPL-3.0** | 整站搬运/修改再对外提供服务要做源码义务；不适合塞进 Calibre 的页面 |
| **foliate-js**（Readest 的排版引擎，1.1k⭐） | **MIT** | 可自由内嵌/改造，只需保留版权声明 —— 这就是可用的那条路 |

结论：**不复用 Readest 应用，直接复用它的引擎**。

## 方案

新增一个同源静态阅读页 `/folio/`（book 域名，web-front 8398 直接出静态文件），
用 foliate-js 渲染，书从 Calibre 取：

```
Calibre 书页 ──(点「用 Foliate 阅读」)→ /folio/?id=222&fmt=epub
      │                                      │
      └── nginx sub_filter 注入 btn.js        └── fetch('/show/222/epub/file.epub')
                                                 └─ 自动带 Calibre 登录 cookie（同源）
```

三个关键决定：

1. **同源**（book 域名下）是前提：`/show/<id>/<fmt>/<file>` 只认 Calibre 的会话 cookie
   （实测：带 cookie 200 `application/epub+zip`，无 cookie 302 到登录页；
   而 `/opds/*` 只认 Basic、不收 cookie —— 所以**不能**用 OPDS 当书源）。
   → 零额外凭据，书库密码不进前端。
2. **按钮用 nginx `sub_filter` 注入**，不改 Calibre 模板：升级 Calibre 不会丢按钮。
   注入点 `</body>`，需 `proxy_set_header Accept-Encoding ""` 否则上游压缩后匹配不到。
   `btn.js` 复用 Calibre 自己的 `<a id="readbtn" href="/read/<id>/<fmt>">` 取书号与格式。
3. **引擎用 MIT 的 foliate-js**，按 import 闭包抓 18 个文件（含 `vendor/zip.js`、
   `vendor/fflate.js`）落到 `infra/web-front/static/folio/`，前端零构建、零 npm。

## 阅读页能力

字号 70–200%、行距 1.2–3.0、宋/黑字体、首行缩进 0/2 字、纸/白/夜三主题、
两端对齐 + `text-justify: inter-ideograph`（中文）、目录抽屉、进度条、
←/→ 与空格翻页、左右点击区翻页、进度按 CFI 存 localStorage（`folio.pos.<id>`）、
工具栏自动隐藏。

## 实测（2026-10-29 22:50）

- `/folio/` 200 text/html；`view.js`/`paginator.js`/`epub.js`/`vendor/zip.js` 等依赖全 200；
- **依赖闭包校验**：18 个 JS 的相对 import 全部命中，无缺失；
- 主页脚本 `node --check` 通过；
- 书页 `/book/222` 注入成功（响应体 +37 字节，含 `/folio/btn.js`）；
- `/folio/?id=222&fmt=epub` 200；`/show/222/epub/file.epub` 200 `application/epub+zip`；
- 书库首页 302、readest 200，其他域未受影响。

## 已知边界

- 进度只存本机（无跨设备同步），也不写回 Calibre 的阅读进度；
- 分页边距由 foliate 内部固定（约 48px / 最大行宽 720px），页面只暴露字号行距等；
- 会话过期后打开会提示「打不开这本书」，回书库重登即可；
- **沙箱内 Chromium 起不来，未做真实浏览器渲染验收** —— 需要用户在手机上点一次确认。

## 坑（沉淀）

1. **bind-mount 单文件 + tar 覆盖 = 容器看不到新内容**：`tar xzf` 替换了宿主机
   `nginx.conf` 的 inode，容器仍挂旧 inode。症状是「宿主改了、`nginx -t` 也过、但容器里
   `grep` 不到」。解法：① 用 `cat > 文件` 就地写（同 inode）；② 已经换过 inode 的，
   `docker-compose up -d --force-recreate web-front` 重建容器。
2. Calibre-Web 的 OPDS 不收 session cookie（401），UI 的 `/show/...` 收 —— 取书要走后者。
3. `sub_filter_types text/html` 会报 duplicate MIME（text/html 是默认值），不用写。

## 后续（同日 23:05）：用户反馈「没看到按钮」

**排查结论：按钮本来是好的。** 用无头 Chrome（`--no-sandbox` + CDP）在真实浏览器里登录后实测：
`/book/222` 页 `#folioBtn` 存在、href 正确；`/folio/?id=222&fmt=epub` 渲染出书名、
目录 109 条、无 console 报错、截图可见封面与工具栏。

用户看不到的三个可能原因（按概率）：
1. **页面缓存** —— Calibre 的 HTML 没有 `Cache-Control`，浏览器会启发式缓存；改动前打开的页不会重新请求。
2. **窄屏/手机** —— 内联按钮在 `.btn-group` 里可能被横向挤出可视区。
3. 不在书籍详情页（书架列表没有该按钮）。

加固：
- `btn.js` 改成**双保险**：内联按钮（跟 `#readbtn`）+ **右下角悬浮按钮**（窄屏 <768px 或找不到 readbtn 时出现）；
  格式探测也从「只读 readbtn」扩展到页面内 `/read|/show|/download/<id>/<fmt>` 任一；
  再补 1.2s / 2.5s 两次重试，兼容按钮后渲染的页面。
- 新增 `location = /folio/btn.js` 并 `Cache-Control: no-cache` —— 以后改按钮逻辑即时生效。

## 验证手法（可复用）

沙箱里 Playwright 的 Chromium 起不来，但**本机 Chrome + `--no-sandbox` + CDP** 可用：
`--headless=new --no-sandbox --disable-gpu --remote-debugging-port=9222 --user-data-dir=/tmp/x`，
Node 22 自带全局 `WebSocket` 即可连 `webSocketDebuggerUrl`，用
`Target.createTarget` → `attachToTarget` → `Page.navigate` / `Runtime.evaluate` / `Page.captureScreenshot`。
⚠️ 后台进程会在 shell 结束时被杀，**启动 Chrome 与跑脚本必须在同一条命令里**。
⚠️ 登录用页面内 `fetch('/login', {method:'POST', body: URLSearchParams({csrf_token, username, password})})`
（`redirect:'manual'` 会返回 opaqueredirect，属正常）；`form.submit()` 在这里不生效。

## 修正（23:10）：真正的原因不是缓存，是「弹窗」

用户贴截图后真相清楚：他是在**列表页 `/page/2` 上点书**，Calibre-Web 弹出「书籍详情」对话框，
URL 始终是 `/page/N`。原脚本第一行 `location.pathname.match(/^\/book\/(\d+)/)` 直接 return，
所以弹窗里永远不会出现按钮 —— 与缓存无关。

改法：**不看 URL，只看 DOM**。
- 扫描 `a[href*="/read/"]`，用 `/^\/read\/(\d+)\/([A-Za-z0-9]+)/` 取 id/格式
  （天然跳过 `/read/stored` 这种导航链接）；
- `MutationObserver` 监听 `documentElement`（弹窗内容是异步填充的），另加 3s 轮询兜底；
- 插入 `<a id="folioBtn-<id>" class="btn btn-success">`，紧跟「在线阅读」后面；
- 幂等：链接上打 `data-folio` 标记 + 按 id 去重，不会重复插。

实测（无头 Chrome，1200×760）：`/page/2` → 点第一本书（`/book/420`）→ 弹窗出现，
`a#folioBtn-420` 文本「用 Foliate 阅读」、href `/folio/?id=420&fmt=epub`、`offsetParent` 非空（可见），
零 JS 异常。截图见工作区 `folio按钮_弹窗预览_20261029.png`。

**教训**：Calibre-Web 有两套书籍详情渲染（独立页 `/book/<id>` 与列表页弹窗），
任何「按路径判断」的注入都会漏掉后者。

## 加功能：划线与批注（23:30）

foliate-js 自带批注层（`view.addAnnotation` / `Overlayer.highlight|underline` / `show-annotation`），
但**实测它画不出来**：`#getOverlayer()` 只在 renderer 已 attach 的 section 上生效，
而 Overlayer 的 `<svg>` 挂在 paginator 的 **closed shadow** 里——书页 iframe 文档里查不到，
外部也无法补画（`svg` 计数恒为 0，视觉无高亮）。

**改法：不用 Overlayer，自己在书页 doc 里包 `<mark>` 式 span。**
- 选中 → `view.getCFI(index, range)` 得 CFI → 存 `{id, cfi, text, note, type, color, index}`；
- 渲染 → `view.resolveNavigation(cfi)` 拿 `anchor(doc)`，`surroundContents(span)`（跨节点失败时
  `extractContents + insertNode` 兜底）；先**解析完全部 Range 再统一改 DOM**，避免前面的包裹
  让后面 CFI 的文本节点偏移；
- 换页/换节 → 先 `clearMarks()`（拆 span、`normalize()`），再按当前 index 重画；
- 点击已有划线 → 命中 `[data-folio-ann]` 打开批注面板（改/删/关闭）；
- 侧栏「笔记」列出全部记录，点击 `goTo(cfi)` 跳回位置。

**踩到的坑：元素级选区会生成退化 CFI。**
`selectNodeContents(p)` / 三击整段 → `CFI.fromRange` 产出 `epubcfi(/6/8!/4/2,/4,/4)`
（start==end），span 为空、高亮长度 0。修法：选区先归一化——若 start/end 不是文本节点，
用 TreeWalker 换成「第一个文本节点 offset 0 / 最后一个文本节点 末尾」，再算 CFI。
验证前后对比：归一化前 `,/4,/4`（0 字），归一化后 `/1:0,/1:212`（212 字）。

**实测（无头 Chrome，书 222）**：选中两段 → 高亮 1 条 + 批注 1 条；`[data-folio-ann]` 计数 2；
批注文本落库；侧栏两条记录；截图 `folio划线与批注_预览_20261029.png`。

**已知边界**：存 `localStorage['folio.ann.<书号>']`，**仅本机**，清缓存/换设备即丢；
不写回 Calibre（`book_read_link`）也不进 Readest。要做跨设备需要接 WebDAV/Supabase（未做）。
