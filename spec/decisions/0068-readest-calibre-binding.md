# 0068 · Readest 与 Calibre 的关联做扎实（OPDS 同源 + 预置）

日期：2026-10-29｜状态：已上线

## 背景

用户的目标是「Calibre 管书、Readest 读书」这条分工成立。此前 `/setup` 只写了
WebDAV 同步，书库还得手动添加，且手动添加大概率失败（见下），分工实际没打通。

## 诊断：为什么手动加 OPDS 目录会卡住

扒部署版前端 chunk 得到的三个事实：

1. **网页版所有 OPDS 请求都走 `/api/opds/proxy`**（服务端代取），
   `web` 模式下 `fetch` 不是浏览器直连。
2. 表单里有一条硬校验：`isWebApp() && (username || password || customHeaders)`
   → **必须勾选「同意经 Readest 服务器代理」**，否则直接报错退出。这就是最容易
   卡住的一步，而错误提示跟「连不上」长得一模一样。
3. `proxyConsent` **只在表单校验里用，取数时不读**——直接写进 `settings.json`
   的目录条目不需要这个勾选。

另外两个本地约束：
- Calibre-Web 的 OPDS **不发任何 CORS 头** → 浏览器直连必被拦；
- 代理有 SSRF 防护：`http://192.168.31.231:8083/...` 内网地址返回
  `400 {"error":"This URL is not allowed"}`，只有公网地址能过。

## 方案

**把 Calibre 的 OPDS 同源挂到读域名下**，再把它预置进 Readest 设置。

### 1. 前置（web-front `listen 8411`）

```nginx
location /opds {
    proxy_pass http://192.168.31.231:8083;   # 不带 URI：Calibre 的链接全是 /opds/... 绝对路径
    proxy_set_header Host $host;
    proxy_buffering off;
    client_max_body_size 0;
    proxy_read_timeout 3600s;                # 大书下载
}
```

同源之后：既不需要跨域头，也不需要「同意经服务器代理」，路径前缀也不会被
Calibre 生成的绝对链接破坏（链接形如 `/opds/books/letter/00`，所以
「秘密前缀」那种做法不可行——第一跳之后就丢了）。

顺带把 `application/atom+xml` 加进 `gzip_types`：目录页 150KB → 34KB。

### 2. 预置（`/setup` 页写 OPFS）

Readest 的设置是浏览器 OPFS 里的明文 `settings.json`，同源页面可写。
`opdsCatalogs` 条目实际字段（从 bundle 的保存/加载两端核对）：

```
{ id, contentId, name, url, username, password,
  customHeaders, proxyConsent, autoDownload, allowSelfSignedCert, addedAt }
```

`/setup` 写入：`url=https://readest.tinyseven.cc:7777/opds`、`name=家里书库（Calibre）`、
`username=tinyseven`、`proxyConsent=false`（同源用不上）。
密码仍由用户在本机输一次，服务端不保存。

**`autoDownload` 默认 false**：整库打开「自动追新」会把 200+ 本一次性拉进设备，
要追新请在应用里对「最近新增」这类子目录单独开。

## 实测（2026-10-29 22:20，公网）

| 项 | 结果 |
|---|---|
| `/opds` 匿名 | 401（认证生效） |
| `/opds` 带凭据 | 200，Atom 4.8KB |
| `/opds/books`、`/new`、`/category`、`/search/{q}` | 全 200 |
| `/opds/books/letter/00` | 200，60 条目，gzip 34KB |
| `/opds/download/222/epub/` | 匿名 401 / 带凭据 200 `application/epub+zip` 5.4MB |
| `/api/opds/proxy?url=<公网 /opds>` | 200，0.72s（代理可回源自己的公网地址） |
| 代理取子页 / 书文件 / 封面 | 200 / 200 / 200 `image/jpeg` |
| 代理取内网地址 | 400 `This URL is not allowed`（SSRF 防护，预期） |
| `/setup` | 200，含书库段 |

## 已知边界（重要）

**做不到「在 Calibre-Web 页面点一下，直接在 Readest 里翻开」**：部署版前端没有
「Import from URL」入口（chunk 里搜不到 `Import from URL` / `importUrl`），
唯一的 `?url=` 参数属于剪藏（`/clip`）链路，不走 epub 导入；而且书存在于浏览器
OPFS 里，外部页面无法代它入库。

可行的流程是：**管理在 Calibre-Web，找书/读书在 Readest 的 Online Library**
（那就是 Calibre 的实时目录），点条目「下载并阅读」→ 直接进阅读页，之后常驻书架。
首次导入的是副本，Calibre 改元数据后需重新下载才刷新，但进度/笔记不丢。
