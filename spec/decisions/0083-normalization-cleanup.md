# 0083 · 规范化整修：把「明显破的」修掉，并把测试基线拉回绿

日期：2026-11-29 状态：已实施
前置：[0054](0054-token-panel-id-collision.md)（DOM 不变量）、[0055](0055-security-headers.md)（出口转义）、
[0059](0059-brief-at-page-end.md)（首页信息顺序）、[0062](0062-mobile-three-up.md)（窄屏三列）、
[0012](0012-sso-handoff.md)（跨应用免登录）、[0030](0030-personal-tokens.md)（个人令牌）、
[0025](0025-pwa.md)（PWA 边界）

## 背景

2026-11-29 在 `609b4e6` 上实测：Python 3.11 下 `src/seven_deck/ask.py` 的 f-string 含反斜杠，
`import` 即 `SyntaxError`，23 个测试文件在收集阶段全部失败。切到 3.12 后能收集，但仍有
**24 failed / 301 passed**。同时另有九项「明显不合规」：决策记录编号重号、首页无
`:focus-visible`、表单元信息与可访问名缺失、`.env.example` 带真实密钥、同名服务卡、
遗留页与死文件、`requires-python` 与线上镜像不一致。

这轮只修这些。**设计系统统一（六个页面各一套 CSS 变量与字体）不在本轮**，见文末。

## 决定

### 1. 测试基线转绿：24 个失败按「允许的修法」分类，不许一刀切改测试

先把失败分成五类，每类只许一种修法。这不是流程洁癖：**其中 5 条失败是页面被改坏的真实回归**，
当年 `test_web_dom.py` 立护栏防的就是这类事。

| 类 | 条数 | 只许怎么修 | 代表 |
|---|---|---|---|
| A 真实回归 | 5 | **只改实现**，一条测试都不许删 | `#groups` 等 20 个 id 缺失、令牌面板护栏、`delPage` 用 `esc` 喂 JS 串 |
| B 契约变更未同步 | 11 | 改断言 + 同批补记录 | PWA 改自毁版、Emby 深链改详情页形态、`vault.status()` 返回 `{username}` 而非 bool |
| C 安全边界退化 | 1 | **只改实现** | `then_prefix="/"` 让 `check_then` 放行一切站内路径 |
| D 环境依赖 | 3 | 让测试自洽（不依赖 shell 时区/env） | 写死 `+08:00`；没配 key 时适配器提前 `return []`，401 分支根本走不到 |
| E 需先拍板 | 4 | 定契约后再动 | `/go` 默认秒数、票据幂等、ABS 独立域、`LastConnectionMode` |

**被否的方案**：把 24 条测试改成绿。听起来省事，但 A 类的 5 条正是「页面能力被误删」的唯一护栏；
把它们改绿等于把护栏拆了，24 个失败会变成「0 失败 + 5 个静默坏掉的功能」。

**被否的方案**：给所有 `getElementById` 加 `?.`。页面立刻不崩、测试全绿，但「能力被误删」从此
永久隐身——`#groups` 那种「壳删了、旧渲染路径没删」的错会一直躺在那儿，直到用户发现某块不刷新。

### 2. 首页 DOM 三分类，不许一律补壳

每个缺失 id 判「补回 / 连 JS 删 / 加 null 保护」三选一，判据是**这个能力还在不在产品里**：

- `groups` / `snote` / `pages` / `pagenote` / `ext`：旧渲染路径，能力已被 `#svcbody`、
  `#pubbody`、`#extbody` 取代 → **删旧路径**（不是把壳补回来）；
- `bellBadge` + `btnBell`：`0026` 仍是现行决策，`paintBell()` 每 60 秒还在跑 →
  **补回**按钮（并按父提交原样把 `#notifPanel` 挪回 `<header>` 之后）；
- `meName` / `btnUsers` / `btnAdmin` / `btnLogin` / `bov` / `bindList` / `bmWho` / `accMsg` /
  `pwOld` / `pwNew` / `rdcard` / `rdmore` / `rdnote`：宿主节点已在 11-05/11-03 改版中撤除，
  对应能力也搬去了 `/admin/users` 或在页面上明确下线 → **删引用与死函数**。

顺带修掉两个没人提的连带破损：

- `landingOf()` 只拼 `pathname+search`，**丢掉 `hash`**——而 Emby 的详情页全在
  `#!/item?id=…&serverId=…` 里。不修的话「点视频」只会落到 Emby 首页，且上一条
  `check_then` 收紧后会被白名单拒掉（两条必须同一次提交）。
- `#wrap` 多一个 `</div>`（88 开 / 89 闭）。浏览器容错，但它正是「壳明明写了却拿不到」的
  物理原因之一，一并收口并加 `test_html_tags_balance` 钉住。

### 3. 收藏渲染器合并（页面改坏的一处，测试完全没覆盖）

外网收藏有**两个渲染器**：`renderBookmarks()`（带编辑/删除/摘要，目标 `#ext`，壳已删 → 死）
与 `paintExtBlock()`（目标 `#extbody`，活的，但不画编辑/删除/摘要）。结果：收藏**改不了、
删不了、没有 AI 摘要**；「+ 添加」按钮也在 11-05 改版中被删，**新增也没有入口**。

修法是**保留活渲染器、把能力搬进去**：`paintExtBlock()` 现在同时画 `bm-edit` / `bm-del` /
`sum-<id>`、维护 `BM_LIST`（`openBm(id)` 靠它按 id 找条目），并在 `#extblock` 标题栏补回
`+ 添加`。空收藏也要显示区块，否则「+ 添加」跟着一起消失，永远加不了第一条。

### 4. 窄屏三列改指向活节点（「测试绿但规则从未生效」）

`0062` 的「外网一行三个」写在 `#ext` 上，而活的节点是 `#extbody`。更糟的是
`tests/test_web_mobile.py` 断言的也是 `#ext`——**测试绿，规则在线上一直没落地**。
选择器与测试同步改成 `#extbody`，并把 `#extbody` 的网格列数从内联样式搬进 CSS
（内联样式会盖掉媒体查询，那是另一半原因）。

### 5. 服务卡去重：保留 `music`，删 `emby-music`

`music`（`url: /music`）与 `emby-music`（`url: /music`）显示名都是「音乐」、落点完全相同，
首页出现两张同名卡；更隐蔽的是健康探测按 `{id: name}` 建映射再翻成 `{name: bool}`，
两条撞成一个 key，**30 个探测目标只剩 29 条结果**。

保留 `music`（`0072`/`0075`/`0076` 的落点），删 `emby-music`，并连带两处：

1. `users.MEMBER_DEFAULT_SERVICES` 里的 `emby-music` → `music`；
2. **存量迁移**：老用户 `visibility.services` 里可能存着 `emby-music`，
   `visibility_of()` 读取时映射成 `music`（幂等、不落盘）。不做的话过滤后一张卡都不剩，
   成员首页整块空掉。

### 6. 落点白名单显式化（安全边界，不只是「看着不对」）

`handoff.check_then()` 拿 `then_prefix` 当白名单，而多数应用的 `then_prefix="/"`，
于是实测放行：`/api/users`、`/etc/passwd`、`//evil.example/x`（协议相对 URL，浏览器当跨站）、
`/%2e%2e/api/users`（编码穿越）。

改为读 `sso.AppSpec.allow_then`（显式前缀元组），并加三条硬拒绝：不以 `/` 开头、
以 `//` 开头、解码后含 `..` 或 `//`。根前缀只放行**根本身**，不再是「所有以 / 开头的路径」。
各应用的 `allow_then` 按 `services.yaml` 与现网实测落点填写，**不新增能力**：

| svc | allow_then |
|---|---|
| emby | `/web/` |
| abs | `/`、`/item/`、`/library/`、`/audiobookshelf/`（兼容旧前缀）、`/collections/`、`/series/` |
| calibre | `/`、`/book/`、`/reader/`、`/opds/`、`/folio/` |
| moviepilot | `/#/dashboard`、`/#/subscribe`、`/#/discover`、`/#/recommend` |
| qbittorrent / stirling / lucky / dockge / octop / weknora | `/` |
| filestation / photos / drive | `/`、`/?launchApp=`（DSM 启动器靠 query） |
| hermes | `/hermes/` |

### 7. 声明与运行时一致：`requires-python = ">=3.12"`

线上镜像是 `uv:python3.12-bookworm-slim`，声明却写 `>=3.11`——于是 3.11 环境能装上、
装上就 `SyntaxError`。改声明，**不为兼容 3.11 改写既有语法**。

`uv.lock` 只**手改两行**（`requires-python` 与 `seven-deck` 自己的 `version`）：
实测 `uv lock` 全量重算会产生 **167 行**非目标变更（`revision 3→5`、解析标记重写、
剔除全部 cp311 wheel），那是 uv 版本行为、不是依赖升级，混进来评审会以为是偷偷升依赖。
手改后 `uv lock --check` 与 `uv sync --frozen --no-dev` 都 EXIT=0。

版本号三处（`__init__.py` / `pyproject` / `main.py` 的字面量）收敛到一处：
`FastAPI(version=seven_deck.__version__)`，值取与线上 `/api/health` 一致的 `0.3.0`。

### 8. `/go` 默认倒计时回 5 秒

`0047` 勘误写的是「默认 5 秒」、`ask.py` 的文案也说 5 秒，代码却是 `Query(1)`。
页内自动打开自己数 5、不传 `sec`，所以回 5 不影响那条快路径。

### 9. 页面元信息、键盘焦点、表单可访问名

- `meta description` + `og:title`/`og:description`/`og:type`/`og:site_name`。
  **不写 `og:url`**：同一份 HTML 同时服务公网域名与内网 IP，写死会在内网给出错链接。
- 统一 `:where(a,button,input,select,textarea,[tabindex]):focus-visible` 外框。
  **必须同时清掉 18 处 `outline:none`**（14 处行内 + 4 条 CSS 规则）——只加规则不清盖，
  测试绿了但键盘焦点仍然不可见，属假绿。
- 表单控件用 `aria-label` 而不是 `<label for>`：这些控件几乎全在弹层里，没有可见的标签位，
  硬插 `<label>` 会改版式，属设计系统范围。校验器的三个假绿陷阱显式处理：
  `type="hidden"` 豁免、隐式 `<label>`（公开复选框）豁免、控件数下限 18
  （防「一个都没扫到」也绿）。

### 10. 清理死代码与凭据

- 删 `/settings_legacy` 路由 + `web/settings.html` + `web/diet-report.html`
  （后者全仓库零引用，`GET /diet-report.html` 之所以 200，只是因为 `StaticFiles` 把 `web/` 整个挂上去了）。
  `/settings` 的 302 保留；「个人设置」的入口在 `/admin/users`，能力不丢。
- `.env.example` 里 6 个真实值（Emby API Key、Emby 用户 Id、ABS JWT、ABS 用户 Id、
  qBittorrent 账号与口令）换成 `<your-…>` 占位符，键数与键名不变（44）。

**这只是止血。** 该文件自 `7e2b01d` 起就在 git 历史里，**历史提交中的旧值仍然可用**——
必须在 Emby / ABS / qBittorrent 服务侧轮换。轮换是运维动作，本轮**未执行**，交付物里写明未验证。

**同一类问题不止 `.env.example`**：`spec/recon/` 下的侦察记录里也有明文凭据（Emby 的
`api_key`、Calibre 的 Basic 口令、qBittorrent 的账号密码），`0079`/`0080` 两篇决策记录里
也各写着一个 Emby 口令。后两篇本轮已顺手替换成「本人密码」。

**2026-11-30 补**：`spec/recon/` 那几份原先登记为遗留项（理由：改侦察记录会削弱取证价值）。
但凭据随仓库分发这件事本身就是漏洞，取证价值不该由明文口令承载——命令形状、字段名、
响应结构才是取证对象，口令具体是什么对结论没有影响。本日一并把 `emby.md`、`calibre.md`、
`qbittorrent.md` 三份里的明文值换成 `<EMBY_API_KEY>` / `<CALIBRE_PASSWORD>` / `<QB_PASSWORD>`
占位符，并注明「见 `.env`」。**命令与结论一字未改**，只是把凭据从文档里抽走。

至此仓库工作区内已无明文生产凭据（`grep` 上述四个值在整个工作区零命中）。
**但这仍然只是止血**：历史提交里的旧值照样可用，必须服务侧轮换。

### 11. 决策记录编号去重

`0072`–`0075` 各存在两份（音乐线与 SSO 线），唯一事实源失效。按「已在线上跑过的决策
不许改写历史」，**改名零入链的 SSO 线**、顺延到 `0079`–`0082`，音乐线保留原号：

- 实测入链：SSO 四篇除自身外 **0**；音乐线 `0072` 被 6 篇引用、`0074`/`0075` 各 1 篇。
  改 SSO 线一处入链都不用动。
- 正文**一字不动**，只在文件头插入「改名说明」+ 交叉链接；音乐线四篇加一句反向指路。

## 接口影响

| 接口 | 变化 | 兼容性 |
|---|---|---|
| `GET /settings_legacy`、`/settings.html`、`/diet-report.html` | 删除 → 404 | 破坏性，但页面上本就无入口 |
| `POST /go` 的 `sec` 默认 | `1` → `5` | 显式传参不受影响 |
| `POST /api/me/bindings/{svc}`、`/api/admin/users/{uid}/bindings/{svc}` | 从「必定 400」变成真的能绑 | **修复**；返回体形状不变 |
| `GET /api/deck` 的 `services` | `emby-music` 消失（内网 40→39、公网 6→5） | 破坏性；仓库内无按该 id 取卡的用法 |
| `POST /api/handoff/{svc}` 的 `then` 校验 | 明显收紧 | 现有前端 `landingOf()` 的产出全在 `allow_then` 内，已逐一核对 |
| `GET /api/health` 的 `version` | 仍 `0.3.0`（改为读 `__version__`） | 无变化 |
| `GET /api/tokens` 等个人令牌接口 | **不动**（UI 已下线、接口保留） | 无变化 |

**数据迁移**：`users.json` 的 `visibility.services` 含 `emby-music` 时，读取映射为 `music`（幂等）。

## 被否的方案（真实的，不是凑数）

1. **把 24 个失败逐个改测试** → 拆掉 A 类 5 条真实回归的护栏，详见 §1。
2. **给 `getElementById` 全加 `?.`** → 让「能力被误删」永久隐身，详见 §1。
3. **把 `#groups`/`#ext`/`#pages` 的壳补回来** → 与 `0045`/`0060`/`0071` 的方向相反
   （服务区已换成 `#svcblock`），会得到两套渲染器同时写同一块 DOM。
4. **`uv lock` 全量重算** → 167 行与本次无关的解析标记变更，评审无法分辨是否偷偷升级依赖。
5. **`.env.example` 连历史一起清洗（`git filter-repo`）** → 会改写所有提交哈希、
   影响已部署栈的拉取与回滚；而且清洗历史**不等于凭据失效**，正解是服务侧轮换。
6. **用 `<label for>` 补可访问名** → 弹层里没有标签位，硬插会改版式（属设计系统范围）。

## 后果

- 首页不再「读取失败」：`render()` 里那 4 条指向已删壳的旧路径已清，标题、收藏、
  团队动态、我的页面、页脚时间恢复正常执行。
- 「应用绑定」「收藏增删改」「发布成功后开新页」「发布/令牌弹层」四条链路从**不可用**变可用。
- 窄屏三列与 `0062` 的描述终于一致（选择器指向活节点）。
- 六页 CSS 变量/字体的碎片化**本轮不修**：`settings.html` 与 `diet-report.html` 删除后，
  实际剩 `index`/`music`/`login`/`admin` 四页要收口——设计系统统一时从这里开始。
- `.env.example` 只止血；**凭据轮换未执行、未验证**。

## 未验证项（不得当作已通过）

- `docker ps` → `Up (healthy)`、Lucky 反代规则：LOOP 工作区无 docker socket、无栈目录、
  Lucky API 需登录态，**须责任人上 NAS 取证后回填**。
- 宿主回环 `curl http://127.0.0.1:9100/api/health`：工作区回环被拒，只证到 NAS 内网 200。
- Emby 真实对账与多账号隔离：`EMBY_TEST_*` 四个变量均未设置、无 `.env`，**未验证**。
- 375px 版式：无浏览器，**不得声称已验证**（只做了静态断言与选择器修正）。
- 公网 `deck.tinyseven.cc:7777`：改动前实测 200 且命中「七小站」，**上线后必须重跑**。
