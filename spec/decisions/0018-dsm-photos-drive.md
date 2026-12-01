# 0018 · DSM 系全家进表：Synology Photos / Drive

日期：2026-10-23 状态：已实施
前置：[0017 一站式登录](0017-one-stop-login.md)

## 背景

0017 上线后（已在容器里跑着）用户指出 **photos / drive 也是 NAS 一家的**
（DSM 应用套件，各自有独立公网域：`photo.tinyseven.cc` → DSM 7076、
`drive.tinyseven.cc` → DSM 7072）。它们与 File Station 完全同一套
账号口令与登录机制，理应共享同一条配方。

## 决定

1. **不改机制，只加两行表**：`sso.py` 的 `APPS` 里加 `photos`/`drive` 两条，
   `kind=browser_login`、`auth="dsm:authenticate"`，各带自己的 SYNO 会话名
   （`Photos` / `SynologyDrive`）——为此给 `AppSpec` 加了一个 `session` 字段，
   帮手页按表取值，不再写死 `FileStation`。
2. **验证了「只写两处」的承诺成立**：这一轮没改 `vault`、`handoff`、绑定接口、
   帮手页逻辑与页面 JS（`SERVICES` 那次硬编码顺带改成了从表推导）。
3. **部署三件套**（不是代码）：前置加两个 server block（photo→8405、
   drive→8406，上游 7076/7072）、compose 加端口映射、Lucky 两条规则改指前置。
4. **绑定**：管理员直接用 DSM 那套口令绑了这两个应用，实测浏览器点卡片
   直接看到照片墙 / 同步列表。
5. **0017 上线实测发现的一个页面 bug 一并修了**：绑定面板加了 11 个应用后
   超出一屏、底部被截掉 → 列表区改成 `max-height + overflow-y:auto`（滚动），
   底部提示常驻。这是 0017 引入的回归，记在这里。

## 备选方案与落选原因

- **给 Photos/Drive 各写一个新适配器**：无需——登录机制与 File Station 全同
  （同一台 DSM、同一个账号体系），复用 `adapters/dsm.py` 的
  `authenticate`/`check_session`，只有公网域、内网端口与会话名不同。落选。
- **用「Data: app-auth」式一次性登录码**（DSM 的应用门户有专用 token 流程）：
  需要额外调 `SYNO.SDS._External.App` 拿 app-port 并配合 CookieItem/chain，
  流程长、且照片域门户本身认 sid cookie。落选——format=cookie 一发即中。

## 后果

- 支持免登录的应用 **9 → 11 个**：Emby、ABS、Calibre-Web、MoviePilot、
  qBittorrent、Stirling PDF、Lucky、File Station、**Synology Photos**、
  **Synology Drive**、Dockge。
- DSM 的观感问题（API 登录能成但 sid 调不了 FS 接口）仍然存在且无解——
  所以 DSM 系**只能走浏览器侧登录**：口令会在应用域名上出现一次
  （TLS 下、一次性票据），这与 0017 的让渡一致。
- 用 qBittorrent 类似思路把 DSM 包成 `localstorage` 的方案不存在——它没有
  可写的存储键，会话只能在 cookie 里。落选备选在此留档。
