> **改名说明（2026-11-29）**：本记录原编号 `0074`，与音乐线记录重号（同一编号下两份文件，
> 唯一事实源失效）。按「已在线上跑过的决策不改写历史」，正文一字不动，只把编号顺延到 `0081`。
> 同批改名的还有 [0079](0079-emby-web-sso-not-pursued.md) / [0080](0080-oidc-sso-not-adopted.md) / [0082](0082-service-address-policy.md)。
> 音乐线原名保留：[0072](0072-music-page.md)、[0073](0073-music-playlists.md)、
> [0074](0074-favorites-recent.md)、[0075](0075-music-page-auth.md)。

# 0081 · 子路径应用被父应用吞掉：appOf 的域名匹配坑

- 日期：2026-11-05
- 状态：**已修**（`web/index.html` 的 `appOf()`）
- 影响面：deck 首页「正在进行」里听课/播客条目的点击落点

## 现象

听课条目（带进度那条）的 href 明明是

```
https://audiobook.tinyseven.cc:7777/ting/#/item/dc954bd7-…
```

点开后却落在 **`https://audiobook.tinyseven.cc:7777/ting/`**（门户首页），
不是那门课的详情页。播客同理。

## 因果链（三层都"看着对"，断在点击拦截）

```
① 接口值  /api/now → deep_link = …/ting/#/item/<id>            ✅ 正确
② 渲染     <a href="${x.deep_link}">                            ✅ 正确（浏览器里 href 也是全的）
③ 点击     document.addEventListener('click', …) 介入，链路断在这里：
      appOf(url)
        host = audiobook.tinyseven.cc
        path = '/ting/'            ← hash 在 u.hash，不参与判断
        循环 SSO_APPS：a.host="audiobook" ⊆ host → return 'abs'   ❌ 误判
      → V['abs'] 有凭据 → e.preventDefault()（阻止原生跳转）
      → openApp(url) → landingOf('abs', u) → return '/'           ❌ 深链被换成根路径
      → POST /api/handoff/abs {then:'/'}
      → 落 https://audiobook.tinyseven.cc:7777/（ABS 根/门户首页）
```

**本质**：`appOf()` 优先按 **host 子串**匹配，而 ting / pod 是挂在
`audiobook.*` 这个已属于 ABS 的域下的**子路径**。同域 ≠ 同应用。

## 修法

`web/index.html` 的 `appOf()` 开头加前置排除（**在 SSO_APPS 循环之前**）：

```js
// ting / pod 虽与 ABS 同域，但不是 ABS 的应用入口，必须返回 null 放行原生跳转
if (path.indexOf('/ting/') === 0 || path.indexOf('/pod/') === 0) return null;
```

`return null` 的意义：点击处理器里 `if (!svc) return;` → 不 preventDefault →
浏览器按 href 原生跳转 → 深链完整保留。

## 验证

隐身 profile，点「正在进行」里的听课条目：

```
落地 https://audiobook.tinyseven.cc:7777/ting/#/item/dc954bd7-7466-48fa-b0ad-e9b1999d21ef
标题 听课
正文 ‹ 五十本好书，一生的通识体系：徐瑾的通识课 · 哲学通识 · 徐瑾 · 8.3 小时 · 52 节
     开始听 / 收藏 / 打卡 / 共 52 节 / 播放全部
```

## 规矩（以后照这个防）

**任何"把新应用挂到已有域的子路径"的改动，必须同步检查前端的域名/路径匹配逻辑**：

- `appOf()` —— 决定"这条链接归哪个应用"
- `landingOf()` —— 决定"落到该应用的哪个路径"（`abs` 固定返回 `/`，会吃掉深链）
- `SSO_APPS` 表（`sso.py` 的 host 字段）—— 按子串匹配，最容易误伤

三处任一没处理，子路径应用就会被父应用**静默吞掉**：不报错、不 404，
只是"点进去到了首页"，最难查。

### 附：同次排查中另外三条反复踩到的坑

1. **HTML 必须 no-cache**：`web/index.html` 无 hash 文件名，浏览器会长期用旧版，
   改完前端看不出变化 → 已在 nginx 加 `map $sent_http_content_type`，
   只对 `text/html` 设 `no-cache, must-revalidate`（静态资源仍可缓存，靠 `?v=`）。
2. **单文件 bind-mount 用 `cat >` 保 inode**：`sed -i` 会重建文件、
   容器里挂的还是旧 inode，改了等于没改（`handoff/ACCESS.md` §2 有记）。
3. **改 Python 后必须 `ast.parse` 校验再重启**：容器 `healthy` ≠ 文件没坏——
   进程加载的是启动时的内存镜像，文件写坏了不重启看不出来，一重启就全站 502
   （本轮之前的 `main.py`、`inprogress.py` 都栽过）。

---

## 附节：Emby 深链要不要「直接开播」——技术上可行，产品上不采用

### 技术事实（源码确认）

`/system/dashboard-ui/modules/approuter.js` 里：

```
// ① 条目路由：getItemUrl() 产出 /item?id=<id>&serverId=<sid>
function getItemUrl(options, originalOptions){
    originalOptions = "/item";
    return options && (originalOptions += "?" + options), originalOptions
}

// ② 播放入口：invokeShortcut 认 play- 前缀，直接调播放器
id.startsWith("play-") ? (
    _itemId = (id = (id = id.replace("play-","")).split("_") )[0],
    _serverId = id[1],
    loadPlaybackManager().then(pm => pm.play({fullscreen:!0, ids:[_itemId], serverId:_serverId}))
) : ...

// ③ appstart 参数会走它
if (ctx.params.appstart) return goHome().then(() => appRouter.invokeShortcut(ctx.params.appstart))
```

**所以「点一下就播」的 URL 是**：

```
https://emby.tinyseven.cc:7777/web/index.html?appstart=play-<ItemId>_<ServerId>
```

注意两个 id 之间是**下划线**（`play-<id>_<sid>`），不是 `&serverId=`；
写成 `&serverId=` 时 `split("_")[1]` 拿不到 sid，会静默失败。

### 产品决定：**不采用直接开播**

2026-11-05 用户明确：「可以了，不过不要直接播片子，应该到一个片子的页面」。

理由：

- 点条目多半是「我还想不想看/听这个」——需要先看简介、看到播到哪了、再决定；
- 直接跳进全屏播放器会剥夺这个判断机会，还可能被浏览器自动播放策略拦掉；
- 详情页本身就带简介、播放按钮、进度条，点一下就能播，够近。

### 最终形态（三处统一）

```
https://emby.tinyseven.cc:7777/web/index.html#!/item?id=<ItemId>&serverId=<ServerId>
```

涉及：

- `src/seven_deck/adapters/emby.py`（ResumeItem、SearchHit，两处）
- `src/seven_deck/search.py`（一处）
- `src/seven_deck/inprogress.py`（经由上面两者产出，本身不拼 emby 链接）

⚠️ **以后不要再改回 `?appstart=play-`** —— 那条路是通的，但产品上不要。
