# 0066 · Readest 瘦身：拆掉 supabase 六容器，同步改走 DSM 原生 WebDAV

日期：2026-10-29 状态：已实施

## 背景

[0065](0065-readest-full-stack-sync.md) 上线 2 小时后，用户反馈「7 个容器太重了」
（实测空载 920 MiB）。列了四条路：AList WebDAV / 群晖原生 WebDAV 包 /
瘦身到 4 容器 / 保持现状。用户选了**群晖原生 WebDAV**，且已自行装好
WebDAV Server（5005/5006 在听，匿名 PROPFIND 401＝认证生效）。

## 决定

1. **客户端回 client-only**（`stacks/readest/compose.yaml` 重写：单 `client`
   服务，3300→3000，env 只留 `TZ` / `SELF_HOSTED=true` / `FONT_BASE_URL`）；
   `up -d --remove-orphans` 清掉 kong/db/auth/rest/minio/minio-setup 六容器。
   **数据卷 `readest_db-data`/`readest_minio-data` 与 stack 里的 `.env` 保留**
   （回滚材料）。
2. **同步后端 = DSM WebDAV，同域挂 `/dav`**（`infra/web-front` 8411）：
   `location /dav/` → rewrite 去前缀 → `http://192.168.31.231:5005`。
   **同源**意味着 PROPFIND/MKCOL 这些非简单请求不需要 CORS 预检——
   这是选「同域反代」而不是「独立 dav 子域」的关键理由。
3. 8411 里删掉 `/auth|rest|storage/v1` 与 `/readest-files/` 两段
   （supabase/MinIO 已不在），`/fonts/` 与 `/` 保留。
4. 同步目录：`/volume2/Books/readest-sync`（0777，DSM 共享 Books 下）。
   家人在 DSM 各建账号后可各用子目录（如 `/Books/readest-sync/<名字>`）。

## 备选方案与落选原因

- **AList WebDAV（零新增容器）**：AList 的 `/dav` 也在（401 正常），但
  AList 的 WebDAV 实现对客户端兼容性参差，且 AList 自身仍是个容器。
  用户已装群晖原生包 → DSM 的 WebDAV 是系统守护进程，最稳。落选。
- **瘦身到 4 容器（去 kong/minio）**：要手写 nginx 仿 kong 的路由与
  鉴权头，`OBJECT_STORAGE_TYPE` 也没有官方 local 选项。脆弱。落选。
- **保持 920MB**：只占 5.8%，但用户明确嫌重。落选。
- **独立 `dav.tinyseven.cc` 子域**：WebDAV 是跨域自定义方法请求，
  得在 DSM 前面加一整套 CORS 与 OPTIONS 伪装。同域反代省掉全部。落选。

## 数据与接口

- 变更文件：`infra/web-front/nginx.conf`（8411 换块）；NAS `stacks/readest/`。
- 内存：**920 MiB → ~145 MiB**（1 容器）。
- 验证：容器仅 `readest-client` Up；8000/9000/9001 释放；
  `http://127.0.0.1:8411/dav/Books/readest-sync/` PROPFIND=401（到达 WebDAV）；
  公网 `/dav`、`/dav/Books` 均 401；`/auth/v1/health`=404（supabase 已无）；
  应用 200；deck 200。

## 后果

- **语义降级**：从「每人账号 + 进度行级合并」降到「文件级同步，后写覆盖」；
  Readest 内「登录」按钮失效（`/auth` 已 404），同步只能走
  ｜设置 → Sync & Backup → **WebDAV**。
- 家庭多账号：DSM 账号 + 各自 rootPath，身份隔离还在，只是没有行级合并。
- **回滚路径**：官方 `docker/` 目录（jsdelivr 可重取）+ stack 里的 `.env`
  + 两个数据卷都在；按 0065 的 compose 重建即可恢复，分钟级。
