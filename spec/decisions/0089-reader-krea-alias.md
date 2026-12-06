# 0089 · 看书（Krea）与 reader 的别名边界

> 状态：**实施中（待人工验收）**
> 关联：`0014`（Calibre-Web 免登录）、`0064`（Readest 上位、Kavita 下线）、`0068`/`0069`/`0070`（Calibre/阅读页）、`0088`（统一账号）
> 基线：`main@cc9b175`

## 背景

需求里的「Krea 书库」在本仓库中没有独立服务、适配器、配置或 `AppSpec`：只有
`reader`/七小书（`book.tinyseven.cc/reader/`，Calibre-Web 会话）。历史上 Kavita 已在
`0064` 下线，Readest 是另一条网页阅读线。把「Krea」当成不存在的对象直接写新适配器，
会把入口、映射、数据聚合和 UI 全部指错。

## 决策

1. **本期按别名处理**：Krea = 看书/七小书；账号绑定复用 `calibre` 凭据，账号中心展示 key
   为 `reader`、显示名「看书（Krea）」、`default_then=/reader/`，不新增 `bindings` 行。
2. **不预写空适配器**：`src/seven_deck/adapters/krea.py` 不存在；只有拿到独立 Krea 的
   URL、认证样本、进度 API 与源码位置后才新增。
3. **入口与聚合**：`POST /api/handoff/reader` 与 `/api/handoff/krea` 都解析到
   `calibre`，默认落点统一为 `/reader/`（不能落到 Calibre-Web 根路径）；票据仍只落
   应用白名单里的 `/reader/`。`/api/now` 书泳道用 `settings.reader_url` 取数、
   `settings.reader_public` 拼深链；地址为空时该行 `unconfigured`，不影响其它四项。
   账号中心与 handoff 的公网 origin 共用 `READER_PUBLIC_URL`/`KREA_PUBLIC_URL` 与
   `CALIBRE_PUBLIC_URL`，只配其中一个也能得到一致结果。
4. **自身 UI 边界**：本仓库只做外壳融合（入口、账号状态、返回入口、数据聚合）。阅读器
   版式、字体、批注交互必须在其源码仓库修改；未确认前不声称「已优化」。返回入口由
   `infra/web-front/static/deck-back.js` + `nginx.conf` 的 `sub_filter` 注入到
   `/reader/`（ting/pod 同手法）。目标不写死域名：优先 `window.SEVEN_DECK_HOME`
   （部署可注入），否则把当前主机的首段换成 `deck.*` 并保留端口；推导不出时退回
   `/`。HTML 结构变化或 CSP 拦截需人工验收。

## 备选与不选理由

- **立即新建 Krea 适配器**：没有接口与认证事实，只能凭空造；不选。
- **把 Krea 当成 Readest**：Readest 是独立阅读前端，账号/同步模型不同，映射会错；不选。
- **在 deck 里 iframe 嵌入 reader**：跨域 Cookie/CSP/X-Frame-Options 未评估；不选。
- **把 `reader` 写成独立 `bindings` 行**：同一个 Calibre 凭据会出现两行；不选。

## 后果与风险

- 若主人确认 Krea 是独立系统：把 catalog 中 `reader.binding_key` 改为 `krea`、新增
  `adapters/krea.py` 与 `AppSpec` 一行，并重做 R3 的入口/聚合/UI；在此之前 R3 自身 UI
  与独立适配器**阻塞**。
- `reader` 行能否「打开」取决于显式 `READER_PUBLIC_URL`/`KREA_PUBLIC_URL`（或
  `CALIBRE_PUBLIC_URL`）；仍为空时回退 `services.yaml` 的 reader 卡片 origin。
  只有地址是内网取数地址时才禁用，不把 `*_URL` 下发到浏览器。
- 返回入口优先由前置 `nginx.conf` 的 `sub_filter` 注入；reader HTML 结构变化会让注入
  失效，需要人工验收，不能自动判定通过。

## 验证

```bash
uv run pytest -q tests/test_account_hub.py tests/test_inprogress.py
```

- `POST /api/me/bindings/reader` 写入 `calibre`；账号中心只有一行 `reader`。
- 未配置 reader 地址 → `unconfigured`；`/api/now` 其它泳道仍 200。
- `krea`/`reader` 的 handoff 都落 `https://<book>/deck-go`，默认 `then=/reader/`；
  `tests/test_reader_service.py` 覆盖书泳道与配置为空时的降级。
- 不新增路由、不新增空适配器（`tests/test_route_manifest.py` 仍 112 条）。
