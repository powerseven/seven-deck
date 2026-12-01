# folio/ —— Calibre-Web 的替代阅读页（foliate-js 引擎）

用 [foliate-js](https://github.com/johnfactotum/foliate-js)（**MIT**，Readest 用的同一套排版引擎）
给 Calibre-Web 加一个「用 Foliate 阅读」入口，排版、字体、行距、主题都由本页控制。

## 为什么这么做

- Calibre-Web 自带的阅读器是 epub.js，中文排版偏弱；
- Readest 的排版好，但它是独立应用，书存在它自己的浏览器存储里，**没法从 Calibre 页面直接打开**；
- foliate-js 是 MIT 的独立库（Readest 是 AGPL-3.0，不能直接搬），可以在不改 Calibre 源码的前提下自建阅读页。

## 怎么工作

1. 前置 nginx（`infra/web-front/nginx.conf`，book 域名 8398）把 `/folio/` 指向本目录；
2. 同一段配置给 Calibre-Web 的所有 HTML 响应 `sub_filter` 注入 `/folio/btn.js`；
3. `btn.js` 在书籍详情页找到 `<a id="readbtn" href="/read/<id>/<fmt>">`，
   在它右边插一个「用 Foliate 阅读」按钮 → `/folio/?id=<id>&fmt=<fmt>`；
4. 阅读页同源 `fetch('/show/<id>/<fmt>/file.<fmt>')`，**自动带上 Calibre-Web 的登录 cookie**
   —— 不需要额外鉴权，也不把书库密码写进前端。

## 依赖来源

- 从 `cdn.jsdelivr.net/gh/johnfactotum/foliate-js@main/` 按静态/动态 import 闭包抓取（18 个文件）；
- `LICENSE` 为上游 MIT 原文，未修改；
- 升级：重跑抓取脚本，或手动更新本目录后 `nginx -s reload`（静态文件免重启）。

## 已知边界

- 进度存在**本机 localStorage**（`folio.pos.<id>`），没有跨设备同步；
- 分页边距由 foliate 内部固定（约 48px/最大 720px），本页只暴露字号/行距/字体/缩进/主题；
- 阅读页不写 Calibre 的阅读进度字段，Calibre 自己那套进度不受影响。
