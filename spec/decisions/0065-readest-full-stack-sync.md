# 0065 · Readest 完整栈：自建账号与云同步（gotrue + kong + MinIO 单域名接入）

日期：2026-10-29 状态：已实施

## 背景

[0064](0064-readest-web-reader.md) 上线的 client-only 版没有登录与同步——
书和进度困在各浏览器的 IndexedDB 里。用户看到应用内的
「登录 Readest：将您的书库、阅读进度和高亮在您的所有设备间同步」后
问「这个能自建吗？」→ 答案是官方本来就提供完整栈（仓库 `docker/`），
当天升级。

## 决定

1. **换上官方完整栈**（stack 目录不变 `stacks/readest/`，7 服务）：
   `client`(ghcr 官方镜像) + `kong:2.8.1`(API 网关) + `supabase/gotrue`(邮箱
   账号) + `postgrest` + `supabase/postgres:15.8.1.085` + `minio`(书/文件的
   S3 对象存储) + `minio-setup`(一次性建桶)。原有 client-only 容器被同名
   项目重建替换；本地书架（IndexedDB）不受影响。
2. **单域名反代**（照官方 `nginx.conf.example`，全部走
   `readest.tinyseven.cc:7777` → web-front 8411）：
   - `~ ^/(auth|rest|storage)/v1/` → kong `:8000`（supabase-js 自动拼这些前缀）；
   - `/readest-files/` → MinIO `:9000`（**路径风格预签名**：桶名是第一段路径；
     Host 必须原样转发否则签名不过；`client_max_body_size 0` +
     `proxy_request_buffering off` 防大书截断）；
   - `/fonts/` 字体透传照旧（0064）；`/` → client `:3300`。
   浏览器侧因此**零跨域**（官方示例的原话），CORS 不用碰。
3. **`.env`（stack 目录，含真实密钥，不入库不入 md）**：
   `SUPABASE_PUBLIC_URL` / `S3_PUBLIC_ENDPOINT` / `SITE_URL` /
   `API_EXTERNAL_URL` 全部 = 单一公网源 `https://readest.tinyseven.cc:7777`；
   `JWT_SECRET`/`POSTGRES_PASSWORD`/`MINIO_ROOT_PASSWORD` 随机 40 位，
   `ANON_KEY`/`SERVICE_ROLE_KEY` = 按官方说明用 HMAC-SHA256(JWT_SECRET) 签
   `{"role":"anon"}` / `{"role":"service_role"}` 现场生成；
   `ENABLE_EMAIL_AUTOCONFIRM=true`（无 SMTP，注册即用）、`DISABLE_SIGNUP=false`
   ——家人用邮箱+密码自助注册，每人一份书架/进度/高亮。
4. **compose v1.28 适配**（NAS 是 docker-compose 1.28.5，不是 v2）：
   删顶层 `name:` 与 `client.pull_policy`（v1 不认）；`depends_on.condition`
   在 v1.28 的 compose-spec 模式下可用（`config -q` 实测通过）；
   `minio-setup` 入口加 10 次就绪重试（不赌 condition 的边角行为）。
5. 端口：kong `8000`、minio `9000/9001` 新发布到宿主（仅内网可达，路由器
   只转发 7777；9001 是 MinIO 控制台，凭据见 stack 的 `.env`）。

## 备选方案与落选原因

- **保持 client-only，同步用 WebDAV**：官方支持（SELF_HOSTED 解锁），但
  家里没有 WebDAV 服务，得再架一个（hedge/dav 或 Synology WebDAV）——
  比官方栈更碎。落选；将来想要轻量同步仍可回这条。
- **只给 kong/minio 开独立子域名**（supabase 标准三域名打法）：多两条
  Lucky 规则、多两张证书路由，还引入跨域。官方单源方案更省。落选。
- **继续用官方 web.readest.com 的云**：数据在别人手里、国内不稳，
  与「自建」诉求相反。落选（0064 已记录）。

## 数据与接口

- stack `stacks/readest/`：`compose.yaml`（官方版+v1 适配）、`.env`（密钥）、
  `volumes/`（kong.yml、db 初始化 SQL、30 个增量迁移——全部来自官方 main 分支，
  jsdelivr CDN 拉取，git/raw 直连在本网络不可靠）。
- 卷：`readest_db-data`、`readest_minio-data`、`readest_db-config`（桶
  `readest-files`）。**备份核心 = 这两个数据卷 + `.env`**。
- 验证：见下方「后果」实测记录。

## 后果

- 应用内「登录 Readest」指向自家后端：注册/登录/书库同步/进度高亮同步
  全走 `readest.tinyseven.cc` 一个域；读进度跨设备 = 同一账号登录即可。
- OPDS 书目仍走 Calibre-Web（0064），与账号体系互不相干。
- 运维面变大：7 个容器（其中 minio-setup 一次性）。升级时官方
  compose 改动要跟进（同 0004 的「上游动了要跟」纪律）。
- client-only 时代的已知缺口（无跨设备同步）就此关闭；新的已知事项：
  ① 邮箱验证未配 SMTP（自动确认，注册即用，够家庭用）；
  ② MinIO 控制台 9001 仅内网可达，凭据在 `.env`；
  ③ deck 的绑定面板不含 Readest（Sso 不接：它是邮箱账号体系，
  家人各注册各的，不走 deck 的应用绑定）。
