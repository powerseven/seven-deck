# 0005 · 取数走内网，输出走公网

- 状态：已采纳
- 日期：2026-10-20
- 分类：架构 / 配置契约

## 问题

首版把「取数地址」和「深链/封面地址」当成同一个 `*_URL`，全部填公网域名。
容器本来就跑在 NAS 上，取一次 ABS 的进度却要让流量出网、经过 Lucky、再绕回本机。

实测同一台机器上：

| 路径 | 延迟 |
|---|---|
| `https://audiobook.tinyseven.cc:7777/api/users/{id}` | 220 ms（偶发 ConnectTimeout） |
| `http://192.168.31.231:13378/api/users/{id}` | 7 ms |

更严重的是偶发失败：一次 `ConnectTimeout` 就会让整类内容（有声书）从首页消失，
表现为「Audiobookshelf 连不上」。首次部署后真实发生过。

但**不能全部改内网**：深链和封面图是浏览器加载的，用户在外网时
`http://192.168.31.231:13378/...` 打不开。

## 决定

每个服务两个地址，职责互斥：

| 变量 | 用途 | 部署在 NAS 时的值 |
|---|---|---|
| `EMBY_URL` / `ABS_URL` / `QB_URL` | **取数**（BFF → 服务） | 内网 `http://192.168.31.231:<port>` |
| `EMBY_PUBLIC_URL` / `ABS_PUBLIC_URL` | **输出**（深链、封面） | 公网 `https://<svc>.tinyseven.cc:7777` |

规则：

1. 适配器发起请求用 `*_URL`；构造 `ResumeItem.deep_link` 与 `image_url` 用 `*_PUBLIC_URL`。
2. `*_PUBLIC_URL` 未配置时回退到 `*_URL`。本机开发只填公网一对即可。
3. 健康探测一律用内网：`services.yaml` 的 `internal` 优先，其次 `health`，最后 `url`。
4. NAS 端口对照（含前端子路径）：Emby 8396、ABS 13378（网页在 `/audiobookshelf`）、
   qBittorrent 8085、Calibre-Web 8083、MoviePilot 3000。

## 备选与落选原因

**全部走内网，深链也用内网**
落选：外网打开首页时，点卡片会指向一个不可达的 IP。首页在外网就没法用了。

**全部走公网，只加重试**
落选：重试能掩盖抖动，但掩盖不了 30 倍的延迟差距；且每次请求都占用 Lucky 的连接与证书处理。这是把架构问题当运维问题修。

**让容器用 `network_mode: host` 直接访问 `127.0.0.1`**
落选：DSM 的 host 网络会与 DSM 自身端口冲突（Lucky 已占 16601 等），且放弃端口隔离。收益仅是省掉一个 IP。

## 后果

- 换来：取数延迟从 220ms 降到 7ms；首页冷启动从 4.2s 降到 0.8s；hairpin 失败不再影响内容。
- 让渡：每个服务多一个配置项。已在 `.env.example` 用注释写明两者区别与端口对照。
- 遗留：`DECK_INSECURE=1` 现在只对公网封面图之外的自签请求生效——取数走 http 后已无 TLS，
  该开关实际只影响仍走公网的场景，保留以兼容本机开发。
- 验证：容器内 `python -c "urllib..."` 打内网端口应 7ms 级；`/api/deck` 的
  `deep_link` 必须是 `https://` 开头的公网地址。
