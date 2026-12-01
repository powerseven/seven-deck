# 0064 · Readest 自建上位：网页阅读器，无登录直达，Kavita 当日下线

日期：2026-10-29 状态：已实施

## 背景

同日 Kavita 上线后用户实测不满意（中文排版、操作、整体价值感三个痛点，
详见 [0063](0063-kavita-reading-sso.md) 的结局段）。用户追问「网页就没有
好的阅读？」→ 重新调研：

- **Readest**（github.com/readest/readest，AGPL，25k+⭐）：2024 年起的
  开源阅读器，Foliate 系排版引擎，全平台**同一个引擎**（桌面/手机/网页），
  评测原话「付费 app 之外最好的排版控制」；支持字体/行距/页宽/自定义 CSS、
  高亮笔记、全文搜索、**OPDS 直连书库**（Calibre-Web 的 /opds 正好喂给它）。
- 官方提供自建栈（仓库 `docker/`，镜像 **`ghcr.io/readest/readest:latest`**，
  linux/amd64 已验证），`SELF_HOSTED=true`（镜像默认）**解锁全部高级功能、
  不登录也能用**；完整栈另有 supabase+minio（账号/云同步）。

用户拍板：直接自建一条龙，Kavita 下线收摊。

## 决定

1. **client-only 部署**（单容器）：stack `readest`
   （`/volume5/docker/dockge/stacks/readest/compose.yaml`），
   `ghcr.io/readest/readest:latest`，宿主 **3300** → 3000，
   env `SELF_HOSTED=true`、`TZ=Asia/Shanghai`、
   `FONT_BASE_URL=https://readest.tinyseven.cc:7777/fonts`。
   书与进度存在浏览器本地（IndexedDB），无账号后端。
2. **`readest.tinyseven.cc` → web-front 8411**（新 server block）：
   - `/` → `192.168.31.231:3300`（带 WS 升级头）；
   - `/fonts/` → 同域透传 `https://storage.readest.com/public/font/dist/`
     （resolver 变量式 proxy_pass，避免 nginx 启动时解析外网域名）。
     原因：官方字体 CDN **只对 readest.com 源发 CORS 头**，自建域直接
     引会被浏览器拦；同域转发后字体照常加载（`.env.example` 注释原文）。
     CDN 不可用时优雅降级为系统字体。
   - **没有 `/deck-go`、不入 SSO 表**：这个应用没有登录可绑，
     点卡片直接就是阅读器——「免登录」由产品形态本身达成，
     硬造一个绑定行反而要用户填不存在的账号。
3. **七小站卡片**：`services.yaml` 的 kavita 条换成 readest 条
   （媒体组、health=内网根路径 200）。
4. **Kavita 撤除清单**（当日全执行）：
   - `docker-compose -p kavita down`（**数据原样保留**：`stacks/kavita/`
     的 config/书库符号链接农场/TSV 均不动，re-up 即可复活）；
   - Lucky 删 `read.tinyseven.cc` 子规则；web-front 删 8410 块、
     compose 删 8410 端口映射；
   - 代码：services.yaml 卡片、sso.py 表项与注入函数、
     `adapters/kavita.py`、`vault.seed_kavita`、config 的 KAVITA_* 三项、
     `.env.example` 段落、NAS `.env` 的 KAVITA_* 行、相关测试
     （sso 清单断言回 14）；vault.extra 字段与 `{extra}` 占位符**保留**
     （通用机制，测试改挂 calibre 往返）。

## 备选方案与落选原因

- **完整栈（supabase+kong+gotrue+minio 七容器）**：能开账号、多端同步，
  但要生成 JWT 密钥、给 kong 做公网路由、gotrue 邮箱验证流——为「先看书」
  付出的复杂度不成比例。落选——等真需要跨设备同步（或给家人开账号）再升，
  client → full 可平滑升级（官方 README 有升级路径）。
- **官方 web.readest.com 直接用**（原计划的「先线上试」）：数据与网络都在
  别人手里，国内访问不稳；用户改主意要求直接自建。落选（本地 Downloads 里
  的试读 epub `Readest试读_万历十五年.epub` 保留，随时可用）。
- **社区镜像 `aliuq/readest`**（博客推荐）：三方构建、来源不明。落选——
  用官方 ghcr 镜像。
- **继续调 Kavita（思源宋体+简介+大书移出）**：能治标，但「操作别扭、
  整体不值」是产品形态问题，字体救不了。落选（方案留档在 0063）。
- **回退 Calibre-Web**：排版是强项但交互老旧，用户明确想要「更好的」。
  落选（仍保留为书库管理端与 OPDS 源）。

## 数据与接口

- 新 stack：`readest`（3300）；web-front 新增 8411（compose 端口同步）；
  Lucky 新子规则 `readest.tinyseven.cc` → 8411；删除 `read.tinyseven.cc` 规则。
- 书库入口：Readest 里配 OPDS `https://book.tinyseven.cc:7777/opds`
  （Calibre-Web 账号密码，已实测 401/带凭据 200）。
- 测试：`312 passed`（Kavita 三例移除、清单断言回 14、extra 往返改挂 calibre）。

## 后果

- 免登录绑定面板回到 14 个应用；Readest 卡片点击直达。
- 书/进度/笔记存**各设备浏览器本地**：跨设备同步暂无（升级 full 栈或
  WebDAV 可解）；换浏览器/清缓存会丢书架（书本体仍在 NAS，OPDS 重导即可）。
- 中文 webfont 依赖 `/fonts` 透传官方 CDN；该 CDN 不可达时降级系统字体。
- Kavita 数据保留在 `stacks/kavita/`，5100 已释放；如要复活：
  `docker-compose -f stacks/kavita/compose.yaml -p kavita up -d` +
  重加 Lucky 规则（历史步骤见 0063）。
