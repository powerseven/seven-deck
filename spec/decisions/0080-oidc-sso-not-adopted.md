> **改名说明（2026-11-29）**：本记录原编号 `0073`，与音乐线记录重号（同一编号下两份文件，
> 唯一事实源失效）。按「已在线上跑过的决策不改写历史」，正文一字不动，只把编号顺延到 `0080`。
> 同批改名的还有 [0079](0079-emby-web-sso-not-pursued.md) / [0081](0081-subpath-app-host-matching.md) / [0082](0082-service-address-policy.md)。
> 音乐线原名保留：[0072](0072-music-page.md)、[0073](0073-music-playlists.md)、
> [0074](0074-favorites-recent.md)、[0075](0075-music-page-auth.md)。

> **2026-11-29 补充（[0083](0083-normalization-cleanup.md)）**：本文正文里原本写着一个明文口令，
> 已替换成「本人密码」，理由同 0079。

# 0080 · Emby 免登走 OIDC（Authelia + bridge）：试过，不采用

- 日期：2026-11-05
- 状态：**已放弃并完全清理**（容器、目录、Lucky 规则、nginx 中转全部撤除）
- 影响面：无。Emby 仍走「首次手动登录一次」的原有体验

## 为什么试

用户希望「点卡片不用输密码」，且 Emby 网页端本身没有 OIDC。查到两条路：
- 付费第三方插件 `Graxo/emby-sso`（需 licence、改 Emby 认证流程）
- 开源 `xyxxyxxy/emby-web-oidc-bridge`（Go，~14 MB，站在反代上替浏览器认证，**不碰 Emby 内部**）

选了后者 + Authelia（单容器 + SQLite，实测仅 20–30 MB）。

## 试到哪一步（真实的进展）

| 环节 | 结果 |
|---|---|
| Authelia 部署（SQLite，无 PG/Redis） | ✅ 26 MB，`api/health` 200 |
| OIDC discovery（issuer / authorize / token / jwks） | ✅ 全部 `https://auth.tinyseven.cc:7777` |
| oauth2-proxy 接入 Authelia | ✅ 302 → 登录页 → Consent 页都出现过 |
| **密码认证** | ✅ **API 实测通过**（`POST /api/firstfactor` → 200，`display_name=oidctest`） |
| emby-bridge | ✅ `/health` = `{"status":"healthy","db":"up","emby":"up"}`，模板用户 `ghost` 已识别 |
| Emby 建号 + 播放 | ❌ **未到达**（卡在最后一步，用户决定停止） |

## 卡在哪 & 为什么停

1. **浏览器自动化在 Authelia 的 Lit Web Component 登录页上写不进值** —— `type` 只改 DOM，不触发组件状态，表单在前端就被拦下（debug 日志零条认证记录为证）。这一条**浪费了三轮排查**，期间误判过「密码哈希错误」「用户文件没加载」。
2. 即便认证通过，还要再走完 oauth2-proxy → bridge → Emby 建号 → 播放验证 → 稳定性观察，**至少还有 30–60 分钟**。
3. 收益只有 Emby 一处（其余六个服务本来已免登），**投入产出不划算**，用户决定停止。

## 结论

**不做。** 现状：`emby.tinyseven.cc` 首次点 `ghost` 输本人密码（口令见 `.env`，不写进仓库），之后浏览器自己记住；卡片文案已写明「首次需登录一次」。

## 以后若要做，从这里入手（含踩过的坑）

```bash
# 最小栈：Authelia（SQLite）+ oauth2-proxy + emby-web-oidc-bridge
# 端口：9095 / 8060 / 8061，都先只在内网
```

**必知的四个坑**：

1. **生成密码哈希必须带 `--no-confirm`**，否则它等交互确认，非 TTY 下哈希的是空值：
   ```bash
   authelia crypto hash generate argon2 --password '<pw>' --no-confirm
   # 正确结果长度 ~97 字符、5 个 $
   ```
2. **Authelia 的 issuer 由请求推导**：Lucky 直连 http 会让 issuer 变成 `http://`。必须前置一层 nginx 显式设
   `X-Forwarded-Proto: https` **且** `X-Forwarded-Host: auth.tinyseven.cc:7777`（`$host` 不带端口，会丢 7777）。
3. **不要用浏览器自动化测 Authelia 登录页**（Lit 组件）。用 API：
   ```python
   GET  /api/state        # 拿 cookiejar（xsrf_token 可能为空，仍可用）
   POST /api/firstfactor  # 头：Origin + Referer + Content-Type；body 不带 keepMeLoggedIn
   GET  /api/user/info    # 确认 display_name
   ```
4. **bridge 会自己建 Emby 账号**（用户名 = OIDC `preferred_username`），**不支持复用已有账号**。
   若 Emby 里已有同名账号 → **provisioning 直接失败**。要么用别名，要么先把旧账号改名。

## 清理记录

- 容器：`authelia` / `emby-oauth2-proxy` / `emby-bridge` 已 down 并删除，无残留
- 目录：`stacks/authelia/`、`stacks/emby-bridge-test/` 已删
- Lucky：`auth.tinyseven.cc` 规则已删（**48 → 47**，其余 47 条经比对未变）
- web-front：8416 中转已删；**注意**：删 8416 时曾误删 8414（pod），已从 `nginx.conf.bak-authproxy-*` 整份恢复并 restart 验证
- ABS：`authActiveAuthMethods = ["local"]`；8412 的 Host / `ROUTER_BASE_PATH` 两处均确认已回退
