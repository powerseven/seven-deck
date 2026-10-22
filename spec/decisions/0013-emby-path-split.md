# 0013 · 网页端前置分流代理：Lucky 只按域名分流，同域内按路径得自己分

日期：2026-10-22 状态：已实施

> **后续**：0014 又给这台前置加了一段（Calibre-Web 的 book 域），0016 再加一段
> （MoviePilot 的 mp 域），服务与容器顺势改名为 `web-front`（原 `emby-front`），
> 配置文件从 `infra/emby-front/` 挪到 `infra/web-front/`。本记录描述的是它
> **怎么来的**与**为什么必须存在**，后续的追加以 0014/0016 为准。

## 背景

0012 把「点卡片免登录」做完了，但 Emby 侧还差最后一步：免登录的帮手页
`/deck-go` 必须跑在 **emby.tinyseven.cc 这个源**下——浏览器的 localStorage 按源隔离，
只有同源页面才能把 token 写进 Emby 客户端读的那份 `servercredentials3`。

要让 `emby.tinyseven.cc/deck-go` 落到 deck（9100），而这个域名的其余路径仍然落到
Emby（8396），需要**同一域名内按路径分流**。实测 Lucky 2.20.2 做不到：

- 反代规则模型（`GET /api/webservice/rules` 全量实测）里，一条规则 = 一组 `Domains`
  → 一组 `Locations`（上游），**没有路径字段**；
- 模块清单（`GET /api/modules/list`）里只有 `web_snirouting`（**按 SNI/域名**分流）、
  `portforward`（端口级），没有按路径的模块；
- 规则前端表单的字段里与路径相关的只有 `CachePath` / `FileServiceMountPath`
  （缓存与文件服务专用），没有「按路径指定上游」。

所以 Lucky 之外必须有一层能做路径分流的东西。

## 决定

1. **加一台 nginx 前置**（同栈 compose 服务 `emby-front`，镜像 `nginx:alpine`）：
   - `/deck-go` → `http://192.168.31.231:9100`（deck）；
   - 其余 → `http://192.168.31.231:8396`（Emby 原样），`proxy_buffering off`、
     `Range` 照传、Upgrade 透传（Emby 的 websocket 与长连接不受影响）；
   - 配置在仓库里：`infra/emby-front/nginx.conf`（不是 NAS 上的野文件）。
2. **Lucky 的 emby 规则改指这台前置**：上游从 `http://192.168.31.231:8396` 改成
   `http://192.168.31.231:8397`。Lucky 负责 TLS、证书、公网入口；nginx 只管分流。
3. **票据的域名校验改成只比主机名、不比端口**（`handoff._host_only`）：反代转发时
   Host 头带不带端口都该认同一张票——票绑的是「哪个站」，不是「哪个端口」。
4. **分流代理是哑管道**：不鉴权、不改写路径、不缓存。Emby 自己的认证照旧，
   `/deck-go` 自己验票据。

## 备选方案与落选原因

- **把 helper 页塞进 Emby 容器的 web 目录**（Emby 的静态目录里放一个 deck-go.html）：
  Emby 镜像里的 web 资源在镜像层不在挂载卷里（只挂了 `/config`），塞进去的文件
  在容器重建或镜像更新后就没了。落选。
- **让 deck 亲自代理整个 Emby**（像 ABS 那样同域代管）：能把 helper 页放在 deck 域，
  但视频/音频字节流要穿过 Python 进程（httpx + FastAPI），GC 停顿与内存抖动都落在
  播放路径上；Emby 的 websocket 还得另写一套。落选。
- **把 token 放进 URL**（`?api_key=…`，若 Emby web 认这个参数）：省掉整层代理，
  但 token 会进浏览器历史、地址栏、Referer、反代访问日志——比 0012 想要的
  「token 只在一次性票据里」差一个量级。落选。
- **Lucky 加规则再排优先级**（同域名两条规则）：Lucky 按域名匹配，没有路径维度，
  两条同域规则只会互相顶掉。落选。
- **不用 Lucky，把 emby 域名的证书与入口也交给 nginx**：得自己接 ACME 与续期，
  而 Lucky 的证书与日志已经在用。落选。

## 数据与接口

- 新增文件：`infra/emby-front/nginx.conf`；`compose.yaml` 加服务 `emby-front`
  （宿主 `8397:8397`）。
- Lucky 变更：规则 `NZkMcC8dILAen37n`（emby）的 `Locations` 改为
  `["http://192.168.31.231:8397"]`（改前已备份
  `/volume5/docker/lucky/lucky_reverseproxy.lkcf.bak-20261022-1251`）。
- 代码变更：`handoff._host_only()`（域名比较忽略端口）+ 对应测试。

## 后果

- 换来：Emby 侧免登录链路闭环（0012 的票据 + 帮手页终于能落在 emby 源下）。
- 让渡：emby 域名的请求多一跳 nginx（内网一跳，毫秒级）。
- 风险：nginx 挂了 → 整个 Emby 站不可用（不只是免登录）。缓解：`restart: unless-stopped`
  + 配置在仓库里可随时改；真出事了把 Lucky 上游改回 8396 即恢复原状（备份文件在）。
- 边界：Lucky 仍然只认域名这件事没变——以后若还有别的域名要按路径分流，同样得加前置。
