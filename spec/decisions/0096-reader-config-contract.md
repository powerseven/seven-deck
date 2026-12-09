# 0096 看书地址契约：内网根地址 vs 公网 origin

- 日期：2026-12-07
- 状态：已采纳（实现于七小站看书模块修复）
- 关联：`0091-unified-account-mapping.md`、`0092-reader-krea-alias.md`、
  `0093-service-endpoint-config.md`、`0084-sqlite-state.md`

## 背景

账号中心「看书（Krea）」曾显示「免登录未配置」，而底层 Calibre-Web 绑定
本身可能一直是好的。根因是部署配置的**形状**与代码消费口径不一致：

- `reader.configured()` 要求 `reader_url` 与 `effective_calibre_url` 同时非空；
- `KREA_URL` 优先于 `READER_URL`，`CW_URL` 优先于 `CALIBRE_URL`；
- `READER_PUBLIC_URL` / `KREA_PUBLIC_URL` / `CALIBRE_PUBLIC_URL` 指向同一个
  book 域，但过去各消费方各写一套 `urlparse`，`READER_PUBLIC_URL` 若带
  `/reader/` 会拼出 `/reader/reader/...`。

## 决策

1. **内网取数地址**（`READER_URL`/`KREA_URL`、`CALIBRE_URL`/`CW_URL`）只写
   `scheme://host:port` 根地址。代码负责拼 `/reader/api/home`、`/reader/admin/user`、
   `/login`、`/`。带了应用路径就由 `reader_config_hints()` 提示，不自动改写。
2. **公网输出地址**（`READER_PUBLIC_URL`/`KREA_PUBLIC_URL`/`CALIBRE_PUBLIC_URL`）
   只写 book 域 origin，不带应用路径。统一用 `core/config.origin_of()` 归一；
   `Settings.book_public_origin` 是账号中心/书架/封面的唯一来源，
   `Settings.book_link_origin` 只给「正在进行的」这类允许局域网回退的旧场景。
3. **`configured` 仍要求两个内网地址同时非空**：看书 = reader 前端 + 底层
   Calibre-Web 会话，缺一不可。公网 origin 不参与 `configured`，但没有它时
   handoff 返回 `not_configured`，书架也不下发绝对阅读链接。账号中心对
   `reader` 只认显式公网 origin：没有时不回退 `services.yaml` 的展示地址，
   也不显示「打开」，避免账号中心与 handoff 行为分裂（评审 P2-2）。
4. **只诊断、不自动改写配置**：`services/catalog.py::reader_config_hints()`
   返回变量名级提示（缺哪个变量、哪个地址带路径、公网是否是内网/CGNAT），
   账号中心 `BindingModel.hints` 展示，启动日志打 WARNING；提示里绝不带 URL 值、
   账号、密码或 cookie。
5. **不放宽认证白名单、不新增 reader 绑定**：`reader`/`krea` 继续映射到
   `calibre` 凭据，`allow_then` 已含 `/reader/`（含 `/reader/read/{id}`）。
6. **内网判定口径统一**：`services/net.py::looks_internal()` 复用
   `netutil.py::is_lan_host()`，除 RFC1918/回环/链路本地/保留段与 100.64/10
   CGNAT 外，也认 `.local`/`.lan`/`.internal`/`.home`/`.localdomain` 后缀与
   单标签主机名（Docker 服务名）。`book.tinyseven.cc` 这类公网域名仍判为公网；
   误填成 `https://book.internal:7777` 时账号中心不给「打开」、书架不下发
   `read_url/cover_url`、handoff 也一样拒绝（评审 P2-1）。
7. **calibre handoff 基址只认显式公网 origin**：`services/sso.py::public_url()`
   对 `calibre` 只读 `READER_PUBLIC_URL`/`KREA_PUBLIC_URL`/`CALIBRE_PUBLIC_URL`；
   没有显式值时返回空串，不再回退派生属性 `calibre_public`（它会把内网
   `CALIBRE_URL`/`CW_URL` 带进来）。这样账号中心/hints 与 handoff 的口径
   完全同源：没配公网 = `not_configured`，而不是签发一张内网 URL（评审 P2-2）。

## 诊断顺序

1. `GET /api/me/bindings`：看 `reader` 行 `configured/status/last_verified_at/public_url/hints`。
   `configured=false` 是配置问题，不是密码问题。
2. 核对 `.env` 的三类地址形状（只记录存在/缺失/带路径，不记录值）。
3. `GET /api/me/bindings/check?svc=reader`：`auth_failed` → 重绑；
   `unreachable` → 查网络/地址；`unconfigured` → 回第 2 步。
4. `POST /api/handoff/reader`：确认返回 book 域 `/deck-go?ticket=...`。
5. 在浏览器完成 `/deck-go → /reader/`，再重绑 `tinyseven` 并复验一次。

## 备选与不选理由

- **自动把 `/reader/` 从 `*_URL` 里剥掉**：会掩盖部署错误，且无法区分用户
  真的把应用挂在子路径的反向代理场景；只提示不改值。
- **只要求公网地址、不要求 Calibre 内网地址**：handoff 需要服务端代登录
  Calibre-Web，没有内网地址就无法建会话，会把故障推迟到点击之后。
- **新增 `bindings.reader` 独立账号**：与 0091 的统一映射冲突，用户要维护两份
  相同书库凭据；不采用。
- **重写认证链路**：现有 `bind()`/`bindcheck`/`handoff` 已按 0091/0092 工作；
  问题在配置而非协议，重写只会扩大风险面。

## 2026-12-07 返工补充：严格 origin 与内网判定

评审 P2-3 复现出四类绕过/误判，本补充把口径写死，实现与测试同步：

1. **`origin_of()` 拒绝而不是“修一下继续用”**：userinfo（`https://user:pass@host`）、
   非法端口（`abc`/`0`/`>65535`/多冒号）、空 host、含空格/控制字符、非 http(s)
   一律返回空串。FQDN 末尾点与大小写按 DNS 等价归一；IPv6 重建方括号；
   非 IP 的 host 先 IDNA 再按域名标签校验。
2. **userinfo 绝不下发**：账号中心/handoff/书架拿到空 origin，按“未配置”处理，
   不把用户名/密码带进响应或票据 Host。
3. **内网判定先 IP 后域名**：`netutil.is_lan_host()` 先 `ipaddress.ip_address()`，
   用 `not is_global` 覆盖 RFC1918、回环、链路本地、保留段、组播、未指定与
    `100.64/10` CGNAT；只含数字和点的 legacy IPv4（`127.1`、`0177.0.0.1`）
   再用 `socket.inet_aton()` 解析。公网 IPv6 不再被单标签规则误杀。
4. **`looks_internal()` fail-closed**：先 `origin_of()`，解析失败一律按内网；
   消费方不再各自 `urlparse().hostname`。
5. **`public_hosts()` 只收显式 `*_PUBLIC_URL` raw**：不再使用会回退内网
   `*_URL` 的派生属性；book 域（reader/Krea/CW 同域）纳入，供 TLS/Cookie
   判定使用。
6. **提示不泄露值**：公网 raw 非空但 `origin_of()` 为空时，hints 只提示
   “地址形状不对（不要带账号密码；端口须为 1–65535）”，不出现原值。
7. **family 待办的 CW 管理链接**只拼显式 `book_public_origin`；没有公网时
   `url=""` 并在响应 `hint` 说明需配置公网，不回退内网 `CALIBRE_URL`/`CW_URL`。

## 2026-12-07 返工补充 2：控制字符与 hex legacy IPv4

独立评审在 commit `4010e0a` 上复现出两处残余，本补充把边界收紧到与
Chromium/`inet_aton` 同口径：

1. **`origin_of()` 解析前拒绝 C0/DEL**：`urlsplit()` 会静默删除 URL 内的
   `\t`/`\r`/`\n`，`https://book.example\t.evil.com` 会被拼成另一个合法域名。
   现在只要 raw 值里出现 `<0x20` 或 `0x7F` 的字符（外层首尾空白仍可 strip）
   就直接返回空串，配置诊断按“地址形状不对”处理。
2. **legacy IPv4 覆盖 hex/octal/整数写法**：`netutil.is_lan_host()` 不再只认
   `[0-9.]`，而是先匹配「数字或 `0x` 十六进制标签」组成的 host，再交给
   `socket.inet_aton()`；`0x7f.1`、`0x7f.0.0.1`、`0x7f000001`、`2130706433`、
   `0177.0.0.1` 都按 `127.0.0.1` 判内网。数字形状但 `inet_aton()` 也拒绝的
   host（如 `999.999.999.999`）fail-closed 判内网，不当公网下发。
3. **family 待办链接二次校验**：`family.py` 在拼 `admin/user` 前对
   `book_public_origin` 再走一次 `looks_internal()`；显式填了内网/CGNAT
   origin 时 `url=""` 并给 hint，与账号中心/handoff/书架同一口径。
