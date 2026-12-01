> **改名说明（2026-11-29）**：本记录原编号 `0072`，与音乐线记录重号（同一编号下两份文件，
> 唯一事实源失效）。按「已在线上跑过的决策不改写历史」，正文一字不动，只把编号顺延到 `0079`。
> 同批改名的还有 [0080](0080-oidc-sso-not-adopted.md) / [0081](0081-subpath-app-host-matching.md) / [0082](0082-service-address-policy.md)。
> 音乐线原名保留：[0072](0072-music-page.md)、[0073](0073-music-playlists.md)、
> [0074](0074-favorites-recent.md)、[0075](0075-music-page-auth.md)。

> **2026-11-29 补充（[0083](0083-normalization-cleanup.md)）**：本文正文里原本写着一个明文口令，
> 已替换成「本人密码」。口令不该进仓库——`.env.example` 里的真值也已换成占位符，
> 但**历史提交里的旧值仍然可用，需在服务侧轮换**。

# 0079 · Emby Web 免登：查到底，决定不做

- 日期：2026-11-05
- 状态：**结论性放弃**（服务端已就绪，客户端侧不再投入）
- 影响面：只有 deck 点「视频 / 音乐」卡片的体验，其它服务（书库/reader/听课/播客/ABS）的免登都正常工作

## 结论

deck 点 Emby 卡片**不能**自动登录，停在 Emby 登录页。**保持现状兜底**：
第一次点卡片 → Emby 登录页点 `ghost`（或本人）→ 输本人密码 → 进去一次后浏览器自己记住。
（口令不写进仓库：在 `.env` 的 `EMBY_API_KEY` / CW 的 `CALIBRE_PASSWORD` 里；0083 已把 `.env.example` 的真值换成占位符。）

卡片 desc 已写明「影视 · 音乐（首次需登录一次）」。

## 为什么不做（三条理由）

1. **客户端凭据存储位置从外部不可确定**：我们写 `localStorage['servercredentials3']` 完全正确（含
   `Id/UserId/AccessToken/ManualAddress/LastConnectionMode/ManualAddressOnly/Name`），客户端不读；
   而该源下 `indexedDB.databases()` 返回 `[]`，没有 IndexedDB 可写。再往下只能逆向它的打包代码。
2. **跟着客户端内部实现赛跑**：即便今天 hook 成功，Emby 升级一次就可能全废（chunk 名带 hash）。
3. **收益很低**：家里实际看片主要用 App / 电视端，App 登录一次长期有效；Web 只是跳转入口。

## 试过什么（别重走）

| 尝试 | 结果 |
|---|---|
| 写 `localStorage['servercredentials3']`（字段齐全） | 写入成功，客户端不使用 |
| `ConnectionMode` → `LastConnectionMode=1` + `ManualAddressOnly=true` | 无效 |
| `localStorage['_deviceId2'] = 'seven-deck-sso'`（对齐 deviceId） | 无效，客户端用自己的 deviceId |
| 补 `Servers[].Name` | 无效 |
| `indexedDB.databases()` 枚举 | `[]`，无库 |
| 修 `Tokens_2` 里 3 条 `UserId=NULL`（置 IsActive=0） | 只让那条旧 token 失效，`/Users/Me` 500 未变 |
| nginx 把 `/Users/Me` 重写到 `/Users/<uid>`（用 `deck_emby_uid` cookie） | 端点 200 了，但客户端不走这条 |

**关键反证**：客户端建 WebSocket 用的 `api_key` 与 `deviceId` 与我们注入的完全不同
（`…dc51 / 613959ce…` vs `…c95 / seven-deck-sso`），说明它另有一份凭据来源。

## 服务端现状（已就绪，别重复做）

- `vault` 里每人 emby 的 `token` / `token_user_id` 都对；
- `users.json` 的 `bindings.emby` 指向本人 uid；
- `/api/handoff/emby` 票据页 200，注入的 uid/token 逐人正确（ghost `04265618…`、tinyseven `01d7cb83…`）；
- **`EMBY_API_KEY` = `Tokens_2` 的 Id=3**（值 `0f9c3379…`）。这条千万别再置 `IsActive=0`，
  一置 deck 的 Emby 探活和 `authenticate` 全部 401（2026-11-05 踩过，已恢复）。

## 以后想再做，从哪里入手

1. 先确认版本：`docker exec amilys-embyserver sh -c "cat /system/dashboard-ui/apploader.js | head"`；
2. 在 `modules/emby-apiclient/credentials.js` 里找 `StorageKey`，再找 `_servicelocator` 里
   `appStorage` 的 provider 注册（这是唯一没定位成功的一环）；
3. 如果它是 `window.localStorage` 的封装而仍不生效，检查是否**键名带前缀**（如 `emby_`）；
4. 真要动：用 nginx `sub_filter` 在 `/web/index.html` 里插入一段脚本，在客户端启动前替换
   `appStorage`（估计 3–4 小时，且每次升级要复核）。
5. **不要**动 `authentication.db` 的 `IsActive`（见上），也不要清空用户密码：
   `emby.tinyseven.cc:7777` 对外网开放，清空密码等于任何人点一下就进。
