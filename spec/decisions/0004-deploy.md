# 0004 · 部署结构

- 状态：已采纳
- 日期：2026-10-20
- 分类：部署 / 运维

## 问题

新首页要能在外网用手机打开，同时要能读到只在内网监听的服务（Threadfin:34400、WeKnora:18800），还要不破坏现有导航页。

## 决定

- 容器内进程监听 `0.0.0.0:9100`，宿主映射 `9100:9100`。
- dockge 管理，stack 目录 `/volume5/docker/dockge/stacks/seven-deck/`，compose 用绝对路径卷。
- Lucky 反代 `deck.tinyseven.cc:7777` → `http://192.168.31.231:9100`，复用现有 7777 的「NAS反代」RuleKey 体系。
- 现有 `www.tinyseven.cc:7777`（OneNav）**不动**，两者并行。
- Calibre 的两个 SQLite 以**只读**绑定进容器：`/library/metadata.db`、`/config/calibre-web/app.db`。
- ABS 不进容器、不读它的库：走 HTTP API（`GET /api/users/{id}`）。

## 备选方案与为什么没选它

**直接放到 DSM 的 web 目录**
没选它，因为：DSM 的 Web Station 是 PHP/Apache 栈，跑不了 Python ASGI；且 DSM 升级会重置。

**公网直接暴露 9100**
没选它，因为：无 TLS、无身份校验、绕开 Lucky 的统一证书与日志。与既有「外网一律走 Lucky 7777」的约定冲突。

**读 ABS 的 SQLite 拿进度**
没选它，因为：宿主机 SQLite 3.34.1 打不开该库（schema 语法不兼容），容器内也没有 sqlite3 命令，必须借 Node 的 sqlite3 模块。而 `GET /api/users/{id}` 直接给了 7 条完整进度，成本为零。只有当 API 失效时才考虑兜底。

**把 Calibre 换成 OPDS 取书目**
部分采纳：计数仍走 SQLite（一次查询拿到总数/ISBN/已读，OPDS 要翻 4 页）。OPDS 保留为「最近入库」的备选通道，本期未用。

## 交付定义：必须做到公网可访问（2026-10-20 追加）

**「部署完成」不等于容器 healthy。** 本项目的交付标准是四步全绿，缺一步都算没做完：

| 步骤 | 判据 | 验法 |
|---|---|---|
| ① 容器 | `Up (healthy)` | `docker ps` |
| ② 内网 | 宿主 `:9100` 返回 200 | `curl http://127.0.0.1:9100/api/health` |
| ③ 反代 | Lucky 里有该域名的子规则且 `Enable=true` | `GET /api/webservice/rules` 里搜 `Remark` |
| ④ 公网 | `https://<svc>.tinyseven.cc:7777/` 返回 200 且内容是本站 | `curl -sk` + 校验页面特征串 |

### Lucky 2.20.2 的开放 API（实测，别再摸索）

`openToken` 走**请求头**，可用路径只有这些：

```bash
T=<openToken>
# 规则全量（含 ProxyList，即真正的子规则）
curl -s -H "openToken: $T" "http://127.0.0.1:16601/api/webservice/rules"
# 精简列表（只有 Key/Name）
curl -s -H "openToken: $T" "http://127.0.0.1:16601/api/webservice/rules_lite"
# 整组写回（PUT，body 是整个 group 对象，不是单条规则）
curl -s -X PUT -H "openToken: $T" -H "Content-Type: application/json" \
  --data-binary @group.json "http://127.0.0.1:16601/api/webservice/rule/<RuleKey>"
```

关键事实：

- 规则容器是 `ruleList[0].ProxyList`（**不是** `SubRuleList`；`rules_lite` 返回的 `SubRuleList` 只有 Key/Name，且**这些 Key 在 `/rule/{key}` 上取不到详情**，会返回 `ItemNotFoundForKey`）。
- 加一条 = 复制一条现有规则 → 改 `Key`（置空由服务端分配）、`Remark`、`Domains`、`Locations` → 放进 `ProxyList` → **PUT 整个 group**。
- 写前必须备份 `/goodluck/lucky_reverseproxy.lkcf`。
- 单条规则最小字段：`WebServiceType: "reverseproxy"`、`Enable`、`Domains[]`、`Locations[]`、`Remark`、`DisplayInFrontendList`。

本次实际新增：`deck.tinyseven.cc` → `http://192.168.31.231:9100`，Key `4JSHIET0NQeBteDm`。

## 后果

- 换来：与既有部署惯例一致；证书与日志统一；旧页可随时回退。
- 让渡：多一个容器、多一条反代规则。
- 风险：容器挂了首页就挂。因为它是首页，**不做自动重启以外的自愈**；healthcheck 打 `/api/health`，失败 3 次由 compose 重启。
- 安全：`.env` 含 4 组凭据，不进镜像（compose 用 `env_file` 挂宿主文件）。Calibre 的 DB 是只读挂载。

## 实测踩到的两个部署坑（2026-10-20）

**1. `uv sync` 装的是非 editable 包，改代码不生效**

首次重建后出现「环境变量改了、表现却没变」：`docker exec env` 看到新的 `EMBY_PUBLIC_URL`，
但接口仍输出旧值。原因是 hatchling 把包复制进 `.venv/site-packages`，`uv sync` 判定
metadata 未变即跳过重装，**跑的是上一次构建的副本**。

修法：启动命令加 `--reinstall-package seven-deck`：

```yaml
command: sh -c "uv sync --frozen --no-dev --reinstall-package seven-deck && exec uv run python -m seven_deck"
```

**别用 `PYTHONPATH=/app/src` 绕过** —— 能生效但会掩盖问题，下次换人接手又是同样的坑。

**2. 用 `base64 | ssh 'tar xzf -'` 传包会静默损坏**

首次推送成功，第二次把源码和一段 heredoc 塞在同一条 ssh 命令里，heredoc 抢走了 stdin，
tar 读到半截数据却因 `2>/dev/null` 没有任何报错，于是「推了但没更新」。

可靠做法是 `cat file | ssh 'cat > /tmp/x.tar.gz'`，**比对两端 md5**后再解包。
本项目后续推送一律走这条路径。

## 第 3 个坑（2026-10-26）：uv 的下载缓存跟着容器一起没了

`--force-recreate` 之后容器连着重启两次，日志是同一个形状：

```
Failed to build `seven-deck @ file:///app`
├─▶ Failed to install requirements from `build-system.requires`
├─▶ Failed to download `packaging==26.3`
╰─▶ ... network timeout. Try increasing UV_HTTP_TIMEOUT (current value: 30s).
```

原因不是网络坏了（同宿主机 `curl pypi.org` 0.3 秒、同 bridge 里同镜像的容器
拉包也 0.4 秒），而是**每次重建都要重新下构建依赖**：`--reinstall-package`
会走一遍构建，构建环境要 hatchling + packaging，而 uv 的缓存默认在
`/root/.cache/uv`——容器一重建就没了，9MB 的缓存白白重下，30 秒超时一抖就挂。
第三次重试才起来。

修法（compose 里两条环境变量）：

```yaml
environment:
  UV_CACHE_DIR: /app/.uv-cache   # /app 是挂进来的栈目录，缓存跟着活下来
  UV_HTTP_TIMEOUT: "120"
```

`.uv-cache/` 已进 `.gitignore`。以后重建应该一遍过；**如果还是一遍不过，
先看是不是走到了代理/DNS，而不是继续加超时。**

顺带记两条打包纪律：tar 必须在**仓库目录**里打（在根工作区打会把
`.worktrees`、封面物料一起卷进去，第一次就是这么打出 64MB 的），
排除项至少要有 `.venv .env .data .uv-cache .git .pytest_cache __pycache__ .DS_Store`；
推送仍然只走 `cat file | ssh 'cat > /tmp/x.tar.gz'` + 两端 md5 比对。
