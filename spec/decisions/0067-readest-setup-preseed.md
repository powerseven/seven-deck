# 0067 · 服务端预置 Readest 的 WebDAV 配置（同域一键配置页 /setup）

日期：2026-10-29 状态：已实施

## 背景

0066 把同步换成 DSM WebDAV 后，每台设备要在 Readest 里手填四项
（URL / 账号 / 密码 / 根路径）。用户问「能不能从服务端直接填」。

事实（实扒部署在前端的 bundle）：Readest 网页版是 local-first，
设置存在**本机浏览器 OPFS 的 `settings.json`**（明文 JSON，形如
`{"webdav": {"enabled", "syncBooks", "providerSelectedAt",
"serverUrl", "username", "password", "rootPath"}}`）。
服务端没有账号后端，也就没有「服务端设置」这回事——但**同源页面可以写这个文件**。

## 决定

1. 在 `readest.tinyseven.cc` 上加一个同源静态页 `/setup`
   （`infra/web-front/static/setup.html`，`location = /setup` alias、
   `Cache-Control: no-store`；web-front compose 增加该目录只读挂载）。
2. 页面逻辑：读 OPFS `settings.json` → 合并
   `webdav.{enabled=true, syncBooks=true, providerSelectedAt=now,
   serverUrl, rootPath, username}` → 写回 → 跳回 `/`。
   四个值里**前三项由服务端预置**（URL `…/dav`、rootPath
   `/Books/readest-sync`、账号 `tinyseven` 可在页面看到），
   **密码由用户在该页输入一次、只写进本机**，服务端不保存。
3. 已配过的设备再开该页会提示「已配过，再点会覆盖」——可当修改器用。

## 备选方案与落选原因

- **把密码也预置进页面（真正零输入）**：密码明文落服务端静态文件，
  任何拿到该 URL 的人可读；家庭内网也嫌脏。落选。
- **往应用首页注入自动执行脚本**（nginx sub_filter 改 HTML，进站即写）：
  无确认动作、无法输入密码（要么暴露、要么写空密码让应用报错），
  且每次升级都要跟 index 结构。落选。
- **每台设备手填四项**：可行但烦，保留为兜底。落选为主路径。
- **改应用源码加服务端配置**：为一次性便利改上游代码，维护成本高。落选。

## 数据与接口

- 新文件：`infra/web-front/static/setup.html`；`nginx.conf` 加 `location = /setup`；
  `compose.yaml` 给 `web-front` 加 `…/web-front/static:/etc/nginx/static:ro`。
- 验证：`/setup` 200（含关键字）、应用 `/` 200、`/dav` 401、`/fonts` 链路在、
  `book.` 抽查 302 未受影响。

## 后果

- 换设备成本：打开 `https://readest.tinyseven.cc:7777/setup` → 输一次 DSM 密码 →
  自动跳回应用并开始同步。
- 已知脆弱点：Readest 升级若改了 settings.json 的路径/结构，配置页可能失效
  （表现为写了不生效）——届时重扒 bundle 更新选择器即可；页面本身无状态、失败无副作用。
- 安全：页面不含任何凭据；密码只在浏览器内存与 OPFS 中。
