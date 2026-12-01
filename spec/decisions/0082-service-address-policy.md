> **改名说明（2026-11-29）**：本记录原编号 `0075`，与音乐线记录重号（同一编号下两份文件，
> 唯一事实源失效）。按「已在线上跑过的决策不改写历史」，正文一字不动，只把编号顺延到 `0082`。
> 同批改名的还有 [0079](0079-emby-web-sso-not-pursued.md) / [0080](0080-oidc-sso-not-adopted.md) / [0081](0081-subpath-app-host-matching.md)。
> 音乐线原名保留：[0072](0072-music-page.md)、[0073](0073-music-playlists.md)、
> [0074](0074-favorites-recent.md)、[0075](0075-music-page-auth.md)。

# 0082 · 服务地址规则：内容走公网，管理走 Tailscale

- 日期：2026-11-05
- 状态：**已生效**（services.yaml + 角色过滤）

## 背景

用户反复强调：管理台不该暴露公网；「Lucky 开了才能用外网」。
此前有一批管理服务仍写着 `https://xxx.tinyseven.cc:7777`，但 Lucky 里**没有对应的启用规则**，
所以那些卡片其实是**死链**——点了打不开，还让人误以为外网可达。

### 【服务地址规则】（2026-11-05 立规，用户反复强调，勿回退）

1. **内容类**（用户日常看的）：走公网域名 `*.tinyseven.cc:7777`，需要外网随时可访问。
   目前 6 个：`deck` / `emby` / `book` / `audiobook`（含 `/ting` `/pod`）/ `ting` / `pod`。

2. **管理类**（面板 / 后台 / qB / MP / Dockge / 书库后台 / 有声书后台 / Lucky / Vaultwarden /
   Stirling / memos / mihomo / WeKnora / filebox / iyuu / Syncthing / Threadfin / alist /
   prowlarr / dsh / nba / DSM 三件套 / Octop / hermes）：**一律走 Tailscale 内网**
   `http://100.73.100.77:<宿主端口>`，不暴露公网。

3. **任何服务想对外可用，必须在 Lucky 里有一条 `Enable=true` 的反代规则**；
   没有规则的域名一律不可达。当前 Lucky 只有 6 条启用（audiobook/book/emby/deck/ting/pod）。
   这就是「Lucky 开了才能用外网」的含义 —— 改地址之前先看 Lucky 有没有这条规则。

4. **新增服务时**：先决定它是内容类还是管理类 → 再决定地址 → 改完**两个角色各验一次**
   （member 看不到管理类，admin 能看到且地址是 `100.73.100.77:端口`）。

## 落地

- `services.yaml` 里管理类全部改成 `http://100.73.100.77:<端口>`（端口一律 `docker ps` 实测）
- 服务端按角色过滤（`main.py` 的 `ADMIN_ONLY`），member 看不到管理类
- 前端首页「服务与工具」区块按 group 平铺，带 mono/color 图标

## 例外与坑

- **DSM 三件套**（File Station / Photos / Drive）共用 DSM 的 5000 端口，
  用 `?launchApp=SYNO.xxx` 区分，不是独立端口。
- **Syncthing** 是 `network_mode: host`，没有端口映射，监听默认 **8384**。
- **hermes** 容器已停（`Exited (0)`），地址对但当前不可达。
- **plex / readest** 的容器根本不存在，卡片是死链（待用户决定删或重建）。