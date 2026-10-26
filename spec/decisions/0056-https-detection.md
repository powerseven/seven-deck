# 0056 · 公网请求怎么算「走了 TLS」：按公网域名认，不按 `X-Forwarded-Proto` 认

日期：2026-10-26 状态：已实施并部署（实测证据见文末）
前置：[0055](0055-security-headers.md)（本条推翻它的一半）、[0004](0004-deploy.md)（Lucky 的结构）、[0012](0012-sso-handoff.md)（应用域名要过 nginx web-front）

## 背景

0055 把 HSTS 和 cookie 的 `Secure` 挂在 `X-Forwarded-Proto == "https"` 上。
当天部署完，第 4 道门槛是绿的（公网 200、内容是本站），但顺手核响应头时
发现一件对不上的事：

```
$ curl -skI https://deck.tinyseven.cc:7777/ | grep -i strict   # 公网：什么都没有
$ curl -sI -H "X-Forwarded-Proto: https" 127.0.0.1:9100/ | grep -i strict
strict-transport-security: max-age=2592000; includeSubDomains   # 内网注入就有
```

代码是对的，头就是没来。也就是说：**公网流量到达 deck 时，
`X-Forwarded-Proto` 要么不存在，要么等于 `http`。**

两个来源都能解释这件事，而且同时成立：

- **Lucky 终结 TLS 后不往上游传这个头**。Lucky 2.20.2 的反代只保证把请求
  送过去；TLS 是在它那儿终结的，上游看到的永远是明文 http。
- **应用域名还要过一层 nginx web-front**，那份配置里写的是
  `proxy_set_header X-Forwarded-Proto $scheme;`——nginx 收到的就是 http，
  于是它老老实实把 `http` 转给 deck。这一层不仅补不上，还会**覆盖**。

所以 0055 那一半在公网上是空转的：HSTS 一条没发，会话 cookie 一个 `Secure`
都没带。第 4 道门槛只验「能不能打开」，验不出这种「头没戴」的事——
这正是它需要单独核一遍的原因。

## 决定

`_is_https()` 改成三条来源、按这个顺序判：

1. ASGI 的 `scheme` 就是 `https` —— 直连场景，最硬；
2. **请求的 `Host` 是配置里写明的公网域名** —— 那些域名只能从 Lucky 的 7777
   用 TLS 进来，所以 Host 对得上就说明穿过了 TLS；
3. `X-Forwarded-Proto: https` —— 只作最后一条参考，留给「以后换成会传这个头的
   反代」和本机调试用。

配套三处小改：

- `config.Settings` 新增 `deck_public`（原来 `DECK_PUBLIC_URL` 是在
  `/api/publish` 里直接 `os.getenv` 读的，现在收进配置，两处共用）；
- 公网域名的清单从 `deck_public` / `emby_public` / `abs_public` /
  `mp_public` / `calibre_public` 里取，**只收 `https://` 开头的那几个**；
- 这份清单一律现算、不缓存：测试会改 `settings.*_public`，缓存会让改完不生效。

## 备选方案与为什么没选它

**在 Lucky 的反代规则里加一条自定义请求头 `X-Forwarded-Proto: https`**
最干净的做法，也是以后该补的加固。没选它当主方案：这次没有 Lucky 后台的
`openToken`（只有后台页面能看到，容器里不留明文），改不了规则；而且它是
**隐性依赖**——下次换人接手、或者 Lucky 升级重配，这个头一丢，HSTS 就又静默
消失，症状还是「什么都看不出来」。留作可选加固，不当地基。

**把 nginx 的 `X-Forwarded-Proto $scheme` 改写成死值 `https`**
只盖住应用域名那一条路（deck 主域是 Lucky 直连 9100，不过 nginx），
而且会让 nginx 自己在本机 http 上的用法跟着说谎。

**写死 `secure=True`**
0055 已经否过一次：LAN 上 `http://<nas-ip>:9100` 登录完当场掉线。

**拿 `Origin` / `Referer` 里的协议判**
首屏是一次导航，没有 `Origin`；第一次访问也没有 `Referer`。判不出来。

**看端口（7777 就认为是 TLS）**
端口可以随便配、也可以换，把安全判断挂在一个可改的数字上不划算。

## 后果

- 换来：公网 HSTS 与 `Secure` 真的发出来了；判断不再依赖反代的配合，
  换反代、换端口都不用改代码；域名清单就是配置里的那几个，看得见。
- 让渡：`Host` 可以伪造——LAN 上故意发 `Host: deck.tinyseven.cc` 的明文请求
  会拿到 `Secure` cookie，只影响伪造者自己的会话。公网域名写错就退回明文判定
  （宁可漏判：漏判的代价是没戴头，误判的代价是登不进去）。
- 测试：305 个用例全绿（`test_security_headers.py` 新增 3 个：
  公网 Host 发 HSTS、LAN IP 不发、公网 Host 登录带 `Secure`）。
- 遗留：Lucky 里补 `X-Forwarded-Proto` 这条没做（见备选方案）；
  Let's Encrypt 证书 2026-11-24 到期、续期未验，所以 HSTS 仍然只给 30 天。

## 部署后实测（2026-10-26 晚）

| 验的是什么 | 怎么验 | 结果 |
|---|---|---|
| 公网带 HSTS | `curl -skI https://deck.tinyseven.cc:7777/` | `strict-transport-security: max-age=2592000; includeSubDomains` |
| 公网/登录页/启动页都带 | 同上，换 `/login.html`、`/go?url=…` | 三条都带；`/deck-go` 另带 `no-referrer` + `no-store`（0012 的没被改掉） |
| LAN 明文不带 | 宿主 `curl -sI http://127.0.0.1:9100/` | 不带 HSTS（登录用 cookie 也不带 `Secure`，同一判定） |
| 伪造 Host 的代价 | `curl -sI -H "Host: deck.tinyseven.cc:7777" http://127.0.0.1:9100/` | 带 HSTS——就是上面写的让渡，不授予任何权限 |

`Secure` 没法在公网直接看到（要真登录一次），但 HSTS 和它走的是同一个
`_is_https()`；公网有 HSTS 就说明这个判定在公网为真。单元测试另外钉了
「公网 Host 登录 → `Set-Cookie` 带 `Secure`」。

一个顺带的观察，记在这免得下次踩：对 `/go`、`/api/health` 这类只挂了 `GET`
的路由发 `curl -I`（HEAD）会回 **404**，而不是 405。原因在路由表的尾巴上——
`app.mount("/", StaticFiles(...))` 兜住了一切，Starlette 本来准备好的
「方法不对 → 405」在走到兜底之前就被这个挂载抢走了，静态目录里没有那个文件，
于是 404。核响应头时改用 `curl -D -` 不带 `-I`，否则会误判成"路由挂了"。
（这也说明：任何方法用错都会变成 404，排查时别被这个 404 带偏。）

### 遗留：只认配置里那几个公网域名

判据用的是 `deck/emby/abs/mp/calibre` 五个 `*_PUBLIC_URL`。nginx 前置里还有
qb/pdf/file/docker/photo/drive/octop/weknora/hermes 这些域名也会把 `/deck-go`
转给 deck，它们**没有**写进配置，所以那条路径上不发 HSTS（实测：emby/book/mp 有，
qb/pdf/file/docker 没有）。对安全没有实际影响——`/deck-go` 只回一段跳转用的 HTML、
不设任何 cookie，会话 cookie 只在 deck 自己的域名上发。真要让这些域名也戴上，
得加一份显式的主机清单，那是另一个改动。

顺带记一个排查时踩到的：`audiobook.tinyseven.cc`（ABS）**不过 nginx 前置**，
Lucky 直接把它指向 ABS 自己的端口，所以那个域名下的 `/deck-go` 是 ABS 的 404，
不是 deck 出问题。ABS 的免登录走的是 deck 域上的 `/audiobookshelf/` 同域转发（0012）。
