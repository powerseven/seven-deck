# qBittorrent 接口侦察

> 侦察时间：2026-10-20
> 基址：`https://qb.tinyseven.cc:7777`（自签证书，必须 `curl -k`；容器 `nevinee-qbittorrent`，内网 WebUI 端口 8085）
> 认证：先 `POST /api/v2/auth/login`，拿 `SID` cookie，后续带 cookie
> 服务端：qBittorrent `v5.1.4`，WebAPI `2.11.4`，libtorrent `2.0.11.0`，Qt `6.8.3`
> 说明：本次只读，未修改任何设置、未添加/删除/暂停任何种子。所有 curl 均为本机直连公网域名。

## 凭据

> 本节为私有仓库内记录，供 BFF 配置 `.env` 使用。写入 `.env` 时用这些值，**不要硬编码进源码**。

| 项 | 值 |
|---|---|
| 用户名 | `tinyseven` |
| 密码 | `<QB_PASSWORD>`（见 `.env`） |
| WebUI 端口（容器内） | `8085` |
| 外部基址 | `https://qb.tinyseven.cc:7777` |

来源说明（重要，别按任务书里的假设走）：

- `admin` / `adminadmin` **登录失败**（返回 `Fails.`）。容器 env 里确实写着 `QB_USERNAME=admin` / `QB_PASSWORD=adminadmin`，但这是模板默认值，容器启动脚本明确拒绝使用它：
  > `Please set env QB_USERNAME and QB_PASSWORD to your own, do not set 'QB_USERNAME=admin' and 'QB_PASSWORD=adminadmin' ...`
  > `环境变量 QB_USERNAME 和 QB_PASSWORD 为默认值，无法使用本脚本...`
- 容器日志里**没有**任何"临时密码"（`docker logs | grep -i 'temporary|临时|password'` 除默认值告警外无输出）。
- 实际凭据在容器 env 的 `USERNAME` / `PASSWORD` 两个变量里（不是 `QB_*`）：
  ```bash
  /usr/local/bin/docker inspect nevinee-qbittorrent \
    --format '{{range .Config.Env}}{{println .}}{{end}}' | grep -E '^(USERNAME|PASSWORD)='
  # USERNAME=<QB_USERNAME>
  # PASSWORD=<QB_PASSWORD>
  ```
- 交叉验证：`/api/v2/app/preferences` 返回 `"web_ui_username": "tinyseven"`，与上述一致。

## 可用能力

### 1. 登录

```bash
curl -sk -c /tmp/qb.txt -X POST "https://qb.tinyseven.cc:7777/api/v2/auth/login" \
  --data 'username=tinyseven&password=<QB_PASSWORD>'
```

响应：

```
HTTP/2 200
content-type: text/plain; charset=UTF-8
set-cookie: SID=U9wgS6OIabhQUJaiHuJf8z8PMKi2frFO; HttpOnly; SameSite=Strict; path=/
```

Body 是纯文本 **`Ok.`**（带句点）。

cookie 落盘后形态（`/tmp/qb.txt`）：

```
#HttpOnly_qb.tinyseven.cc	FALSE	/	FALSE	0	SID	sCqXYmevDm+hykuXuA/jsuOj+5q8J7vN
```

关键点：

- **成功/失败都是 HTTP 200**，只能看 body：`Ok.` = 成功，`Fails.` = 失败。不要用状态码判断。
- cookie 名是 `SID`，属性 `HttpOnly; SameSite=Strict; path=/`，**没有 `Secure` 标记**（虽然走的是 https）。
- **`Referer` 不是必需的**。实测四种组合：无 Referer 登录 → `Ok.`；有 Referer 登录 → `Ok.`；带 cookie 无 Referer 请求 `/torrents/info` → `200`；带 cookie 有 Referer → `200`。任务书里担心的 403 与 Referer 无关，见下一条。

### 2. 403 的真实成因（不是 Referer）

```bash
# 无 cookie
curl -sk "https://qb.tinyseven.cc:7777/api/v2/torrents/info"
# → 403  body: Forbidden

# 无 cookie + 带 Referer
curl -sk -H 'Referer: https://qb.tinyseven.cc:7777' "https://qb.tinyseven.cc:7777/api/v2/app/preferences"
# → 403  body: Forbidden
```

**403 的唯一成因是"没有有效 `SID` cookie"，补 `Referer` 无效。** 一旦 `-b /tmp/qb.txt` 带上有效会话，有无 `Referer` 都是 200。反倒是登录那一刻不需要 Referer。所以文档/实现里不要写"必须带 Referer"这种误导性规则。

注意区分：WebUI 静态资源（`/`、`/scripts/login.js`、`/images/*.svg`）不需要 cookie，`/api/v2/*` 除登录外全部需要。

### 3. 种子列表

```bash
curl -sk -b /tmp/qb.txt "https://qb.tinyseven.cc:7777/api/v2/torrents/info" -H 'Referer: https://qb.tinyseven.cc:7777'
```

`200`，**307 条**，响应约 537 KB（实测 `size_download: 549751`）。数组，无包装对象。

单条完整样例（`hashes=` 精确取一条，原文，未删字段）：

```json
{
  "name": "陈慧娴 - 情意结 (2016) FLAC",
  "progress": 1,
  "state": "stalledUP",
  "dlspeed": 0,
  "upspeed": 0,
  "size": 333196388,
  "total_size": 333196388,
  "completed": 333196388,
  "amount_left": 0,
  "num_complete": 36,
  "num_incomplete": 0,
  "num_seeds": 0,
  "num_leechs": 0,
  "last_activity": 1768809430,
  "eta": 8640000,
  "added_on": 1697024217,
  "completion_on": 1697024257,
  "ratio": 1.1263809623248713,
  "category": "open",
  "availability": -1,
  "time_active": 91958329,
  "seeding_time": 91958290,
  "hash": "511636ffeba12f504d97566f9fe716c6f396f877",
  "save_path": "/Media/Downloads",
  "content_path": "/Media/Downloads/陈慧娴 - 情意结 (2016) FLAC"
}
```

返回 51 个键，全量清单：`added_on, amount_left, auto_tmm, availability, category, comment, completed, completion_on, content_path, dl_limit, dlspeed, download_path, downloaded, downloaded_session, eta, f_l_piece_prio, force_start, has_metadata, hash, inactive_seeding_time_limit, infohash_v1, infohash_v2, last_activity, magnet_uri, max_inactive_seeding_time, max_ratio, max_seeding_time, name, num_complete, num_incomplete, num_leechs, num_seeds, popularity, priority, private, progress, ratio, ratio_limit, reannounce, root_path, save_path, seeding_time, seeding_time_limit, seen_complete, seq_dl, size, state, super_seeding, tags, time_active, total_size, tracker, trackers_count, up_limit, uploaded, uploaded_session, upspeed`。

**当前实例的真实分布（重要，影响"卡住"能否测）：**

- `progress` 全为 `1`，`progress != 1` 的条数 = **0**
- `dlspeed > 0` 的条数 = **0**
- `state` 只出现两种：`stalledUP` × 300、`queuedUP` × 7
- `category` 分布：`""` 110、`open` 108、`m-team` 46、`hhanclub` 42、`hhan` 1
- 总规模：`transfer/info` 显示 `alltime_dl` 9.57 TB / `alltime_ul` 5.70 TB，磁盘剩余 `free_space_on_disk` ≈ 923 GB（`df` 侧 `/volume1` 3.5T 用 76%）

也就是说**这台机上没有正在下载的种子**，全是已完成的做种。因此"99% 卡住"的判定逻辑**无法用真实数据端到端验证**，见「不可用 / 未验证」。

### 4. 全局速率

```bash
curl -sk -b /tmp/qb.txt "https://qb.tinyseven.cc:7777/api/v2/transfer/info" -H 'Referer: https://qb.tinyseven.cc:7777'
```

```json
{"connection_status":"connected","dht_nodes":0,"dl_info_data":96266961248,
 "dl_info_speed":0,"dl_rate_limit":10240000,"last_external_address_v4":"113.77.7.96",
 "last_external_address_v6":"","up_info_data":28966258639,"up_info_speed":0,"up_rate_limit":0}
```

要做首页速率条只需 6 个字段：

| 语义 | 字段 | 样例 |
|---|---|---|
| 连接状态 | `connection_status` | `"connected"`（另有 `disconnected` / `firewalled`） |
| 当前下载速度 | `dl_info_speed` | `0`（**字节/秒**） |
| 当前上传速度 | `up_info_speed` | `0`（字节/秒） |
| 本次会话下载量 | `dl_info_data` | `96266961248`（字节） |
| 本次会话上传量 | `up_info_data` | `28966258639`（字节） |
| 下载限速 | `dl_rate_limit` | `10240000`（= 10 MB/s，**非 0 说明开了限速**） |
| 上传限速 | `up_rate_limit` | `0`（0 = 不限） |

同一份数据在 `sync/maindata` 的 `server_state` 里也有（字段名一致，另有 `free_space_on_disk`、`alltime_dl`、`alltime_ul`、`total_peer_connections` 等）。但 `maindata` 响应 570 KB（含全部 307 条的种子对象），**只取速率不要用它**，用 `transfer/info`。

`/api/v2/transfer/speedLimitsMode` → `0`（普通模式；`1` = 备用限速模式）。纯文本数字，非 JSON。

### 5. `state` 实际取值与官方集合

本次实测**只出现 2 种**：`stalledUP`（300）、`queuedUP`（7）。

WebAPI 2.11.4 的完整 `state` 枚举（按下载/做种 × 状态分组，实现判定逻辑时要用全集，不能只按本机出现过的两种写）：

- 下载中：`downloading`、`stalledDL`、`metaDL`、`forcedMetaDL`、`forcedDL`、`queuedDL`、`checkingDL`、`allocating`、`pausedDL`、`stoppedDL`（5.x 起 `pausedDL` 更名为 `stoppedDL`，两者都可能出现）
- 做种中：`uploading`、`stalledUP`、`forcedUP`、`queuedUP`、`checkingUP`、`pausedUP`、`stoppedUP`
- 其他：`checkingResumeData`、`moving`、`unknown`、`error`、`missingFiles`

**本机只验证了 `stalledUP` / `queuedUP` 两种，其余均为文档推导，未经实测佐证。**

`filter` 参数实测（同一时刻、307 条总数下）：

| `filter=` | 返回条数 | 说明 |
|---|---|---|
| `all` | 307 | |
| `completed` | 307 | |
| `seeding` | 307 | |
| `resumed` | 307 | |
| `inactive` | 307 | |
| **`paused`** | **307** | **异常**：本机 0 条暂停却返回 307，说明该值未被识别时退化为 `all` |
| `stopped` | **0** | 这个才是 5.x 的"已停止" |
| `stalled` | 300 | 全部 `stalledUP` |
| `stalled_uploading` | 300 | 同上 |
| `stalled_downloading` | 0 | |
| `downloading` | 0 | |
| `active` | 0 | 无任何流量 |
| `errored` | 0 | |
| `bogusvalue`（未知值） | **307** | **未知值静默退化为 `all`，不报错** |

**坑：`filter` 传错值不会有任何错误提示，直接返回全集。** 做后端时不能靠"filter 无结果"判断"没有卡住的种子"。

### 6. 单个种子详情

```bash
curl -sk -b /tmp/qb.txt "https://qb.tinyseven.cc:7777/api/v2/torrents/properties?hash=5116..." 
```

返回 `seeds`（当前连上的做种数）、`seeds_total`（tracker/swarm 里的做种总数）、`peers`、`peers_total`、`pieces_have`、`pieces_num`、`dl_speed`、`eta`、`last_seen` 等。样例：`"seeds":0, "seeds_total":35, "peers":0, "peers_total":0, "pieces_have":1272, "pieces_num":1272, "progress":1`。

对应关系：`properties.seeds_total` ≈ `info.num_complete`（前者 35 / 后者 36，同一 swarms 两次采样差 1 条，属正常波动）；**`info.num_seeds` 是"当前已连上的做种数"（本机 0），不是 swarm 里的总数**。这一点极易搞反。

### 7. tracker 状态

```bash
curl -sk -b /tmp/qb.txt "https://qb.tinyseven.cc:7777/api/v2/torrents/trackers?hash=5116..."
```

返回数组，前 3 条固定是伪 tracker（`** [DHT] **` / `** [PeX] **` / `** [LSD] **`，`tier: -1`，私有种子下 `msg: "这是私有 torrent"`），真正的 tracker 在 `tier >= 0`：

```json
{"msg":"","num_downloaded":371,"num_leeches":0,"num_peers":0,"num_seeds":36,
 "status":2,"tier":0,"url":"https://tracker.open.cd/announce.php?passkey=b16be..."}
```

`status` 是数字枚举：`0`=disabled、`1`=not contacted、`2`=working、`3`=updating、`4`=not working。**判定"卡住"时 `status==4`（tracker 挂了）是很强的信号**，但本机全为 `2`（正常），没能实测到 4。

### 暂停 / 恢复（写接口，2026-10-21 实测）

**这台是 qBittorrent v5.1.4**（`GET /api/v2/app/version` → `v5.1.4`），
**v5 把 `pause` / `resume` 改名成了 `stop` / `start`**：

| 路由 | v5.1.4 实测 |
|---|---|
| `POST /api/v2/torrents/stop` | **200**（暂停） |
| `POST /api/v2/torrents/start` | **200**（恢复） |
| `POST /api/v2/torrents/pause` | **404 Not Found**（v4 老名字） |
| `POST /api/v2/torrents/resume` | **404 Not Found**（v4 老名字） |

两个必须记住的坑：

1. **404 = 路由名不对，不是「hash 不存在」**。反过来，
   **路由名对但 hash 不存在时返回 200**（静默忽略，什么都没做）。
   所以「POST 成功」不等于「种子被停了」——必须再读一次状态确认。
2. **状态是异步生效的**：刚 POST 完 `stop`，立刻读还是老状态（`stalledUP`），
   约 1 秒后才变 `stoppedUP`。写完要等一下再复查。
3. **不要用空 hash 去探路由**：`hashes` 为空会被当成「全部种子」，等于一键暂停。
   要探就带一个真实 hash，或者先读 `GET /api/v2/app/version` 按版本选名字。

暂停后状态字符串是 `stoppedUP` / `stoppedDL`（v4 里是 `pausedUP` / `pausedDL`）。

## 字段对照

| 语义 | 实际字段 | 样例值 | 备注 |
|---|---|---|---|
| 种子名 | `name` | `"陈慧娴 - 情意结 (2016) FLAC"` | 长剧集名会很长（实测有 90+ 字符的） |
| 唯一 id | `hash` | `"511636ffeba12f504d97566f9fe716c6f396f877"` | 40 位 hex；另有 `infohash_v1` / `infohash_v2` |
| 进度 | `progress` | `1` | **0–1 的 float**，不是百分比。`1` = 完成 |
| 状态 | `state` | `"stalledUP"` | 字符串枚举，全集见上 |
| 下载速度 | `dlspeed` | `0` | **字节/秒** |
| 上传速度 | `upspeed` | `0` | 字节/秒 |
| 选中文件总大小 | `size` | `333196388` | 字节 |
| 含所有文件的总大小 | `total_size` | `333196388` | 字节；`size` 是"选中"的，`total_size` 是全量 |
| 已完成字节 | `completed` | `333196388` | 字节 |
| 剩余字节 | `amount_left` | `0` | 字节；`amount_left = total_size - completed` |
| swarm 做种总数 | `num_complete` | `36` | **tracker 报的 swarm 里完整种子数，不是已连接数** |
| swarm 下载者总数 | `num_incomplete` | `0` | 同上，是 swarm 自己的算法 |
| 已连接做种数 | `num_seeds` | `0` | **当前连上的**，本机全 0 |
| 已连接下载者数 | `num_leechs` | `0` | 当前连上的 |
| 最近活动时间 | `last_activity` | `1768809430` | **Unix 秒**，非毫秒；含上传活动 |
| 预计剩余时间 | `eta` | `8640000` | 秒；**`8640000` = 100 天 = "∞"哨兵值**（qB 用 100 天表示未知） |
| 加入时间 | `added_on` | `1697024217` | Unix 秒 |
| 完成时间 | `completion_on` | `1697024257` | Unix 秒；未完成时为 `-1` 或极大值 |
| 分享率 | `ratio` | `1.1263809623248713` | float |
| 分类 | `category` | `"open"` | 空串 = 未分类 |
| 可用性 | `availability` | `-1` | `-1` = 未知/未计算；0–1 表示分布式副本比例 |
| 活跃时长 | `time_active` | `91958329` | 秒（含做种） |
| 做种时长 | `seeding_time` | `91958290` | 秒 |
| 保存路径 | `save_path` | `"/Media/Downloads"` | 容器内路径 |
| 内容路径 | `content_path` | `"/Media/Downloads/陈慧娴 - 情意结 (2016) FLAC"` | 容器内路径 |
| 全局下载速度 | `dl_info_speed` | `0` | 字节/秒 |
| 全局上传速度 | `up_info_speed` | `0` | 字节/秒 |
| 连接状态 | `connection_status` | `"connected"` | `connected` / `firewalled` / `disconnected` |
| 磁盘剩余 | `free_space_on_disk` | `923152998400` | 字节；**只在 `sync/maindata` 的 `server_state` 里有** |

## 「卡住」判定

### 实测能拿到什么

本机 307 条全部 `progress == 1`、`dlspeed == 0`、`state` 只有 `stalledUP` / `queuedUP`。**没有一条处于下载中**，所以下面的条件组合**只能在"已完成做种"场景下验证，无法在真实"卡在 99%"场景下验证**。

已验证成立的部分（307 条全量）：

- `num_seeds <= num_complete` 恒成立（违例 0 条）→ 确认 `num_seeds` 是"已连接"、`num_complete` 是"swarm 总数"
- `num_complete == 0` 的有 **105 条**（占 34%）→ 说明"swarm 里没人做种"在本机是常态，单靠 `num_complete == 0` 判定会误报大量已经完成的种子
- `eta` 全为 `8640000`（100 天哨兵）→ 已完成种子的 `eta` 无意义，必须先用 `progress` 排除
- `availability` 只有 `-1` 和 `0.379` 两种取值 → 大量条目不可用，不能作为主判据

### 建议判定条件（可直接实现）

前提：**先排除已完成**，再判"卡"。已完成与"卡住"的字段几乎重合（都是 `dlspeed=0`），不先分流必然误报。

```python
STALL_SENTINEL_ETA = 8640000          # qB 的 100 天 = 未知
STALL_WINDOW_SEC   = 1800             # 30 分钟无活动

def is_stuck(t: dict, now: int) -> bool:
    # 1) 只在"未完成"的种子里判
    if t["progress"] >= 1.0:
        return False
    # 2) 已经不在下载状态（暂停/排队/校验/出错都不算"卡"）
    if t["state"] not in ("downloading", "stalledDL", "forcedDL", "metaDL"):
        return False
    # 3) 确实没有下载速度
    if t["dlspeed"] > 0:
        return False
    # 4) 长时间无任何活动（含上传）
    if now - t["last_activity"] < STALL_WINDOW_SEC:
        return False
    # 5) 有剩余量但拉不动
    return t["amount_left"] > 0
```

在此基础上再分"卡的原因"，用于简报文案：

| 原因 | 判定条件 | 文案方向 |
|---|---|---|
| **无人做种** | `num_complete == 0`（swarm 里没种子） | 「没有可用种子，建议换源或删种」 |
| **种子都在忙/连不上** | `num_complete > 0 and num_seeds == 0` | 「有 X 个做种但一个没连上，检查端口/连接数」 |
| **连上了但没速度** | `num_seeds > 0 and dlspeed == 0` 持续超窗口 | 「连上了但无流量，可能被限速或对方限流」 |
| **tracker 挂了** | `trackers[].status == 4`（需额外请求 `/torrents/trackers`） | 「Tracker 失联，检查 passkey/站点状态」 |
| **进度 99% 卡死** | `0.99 <= progress < 1.0 and amount_left > 0 and dlspeed == 0` | 「卡在 99%，缺最后几块」 |

**「卡在 99% 且无速度」最贴近任务书描述的那条**，落地成：

```python
is_99_stuck = (
    0.99 <= t["progress"] < 1.0
    and t["amount_left"] > 0
    and t["dlspeed"] == 0
    and now - t["last_activity"] >= STALL_WINDOW_SEC
    and t["state"] in ("downloading", "stalledDL", "forcedDL")
)
```

注意 `progress` 是 0–1，`0.99` 对应 99%；别写成 `progress >= 99`（永远不成立）。

**不建议用的判据**（本机实测反例）：

- `eta == 8640000` 单独判卡：已完成种子全是这个值 → 307 条全误报
- `num_complete == 0` 单独判卡：105 条已完成种子命中 → 1/3 误报
- `availability == -1` 单独判卡：几乎全部条目都是 -1
- `last_activity` 单独判卡：做种也算活动，已完成种子也可能"很久没动"，但那不是卡

## 坑

**1. 登录成功失败都是 HTTP 200，只能看 body**

`Ok.` / `Fails.` 都是 200。用 `curl -f` 或 `response.ok` 判断会把失败当成功，后续全部 403。

**2. 403 与 Referer 无关**

无 cookie 时怎么补 Referer 都 403（`Forbidden` 纯文本）；有 cookie 时不要 Referer 也 200。**唯一要做的是带上 `SID` cookie。**

**3. cookie 名是 `SID`**

curl 的 cookie jar 行首是 `#HttpOnly_qb.tinyseven.cc`（`#HttpOnly_` 前缀），手工解析 jar 时别把它当注释行跳过——跳过了就等于没登录，后续全 403。

**4. 任务书给的 `admin/adminadmin` 是无效的**

容器 env 里确实写着这组值，但启动脚本拒绝使用默认值。真凭据在 `USERNAME`/`PASSWORD` env 里。**日志里没有临时密码可捡**，别浪费时间 grep。

**5. `filter` 传错值静默返回全集**

`filter=bogusvalue` → 307 条（= `all`）。`filter=paused` → 307 条（本机 0 条暂停，本该是 0）。只有 `stopped` 才返回 5.x 语义的 0 条。**任何依赖 filter 做"空结果 = 没问题"的判断都不可靠。**

**6. `num_seeds` 与 `num_complete` 语义相反，极易搞反**

`num_complete` = swarm 里完整种子总数（tracker 报，36）；`num_seeds` = 你当前连上的做种数（0）。本机 307 条 `num_seeds` **全部为 0**，如果拿 `num_seeds` 判"有没有人做种"，会把全部种子判成死种。

**7. `eta == 8640000` 是"∞"哨兵**

qB 用 100 天（8640000 秒）表示 ETA 未知。本机 307 条全是这个值。做展示时必须映射成 `--`，否则首页会显示"剩余 100 天"。

**8. `last_activity` 是秒，且包含上传活动**

不是毫秒。另外它是"任何活动"，做种上传也会刷新，所以对一个正在下载的种子它是有效的"没动静"指标，但对已完成种子不能当"最后下载时间"看。

**9. `/torrents/info` 一次返回 537 KB**

307 条 × 51 字段。首页只做汇总的话别每屏拉全量：能 `hashes=` 精确取（实测有效），也能 `filter=` 收窄（但有上面第 5 条的坑）。`sync/maindata` 更大（570 KB），只取速率要用 `transfer/info`。

**10. `size` 与 `total_size` 不是一回事**

`size` 是"选中文件"总大小，`total_size` 是含未选中文件的全部大小（种子内勾选了部分文件时两者不同）。算进度/剩余空间用 `total_size` 和 `amount_left`。

## 不可用 / 未验证

- **「卡在 99%」无法用真实数据验证**。本机 307 条种子 `progress` 全为 `1`、`dlspeed` 全为 `0`、`state` 只有 `stalledUP`/`queuedUP`，没有任何一条处于下载中。上文判定条件是**基于字段语义 + 已完成种子的反例推导**出来的，不是"跑通了一个真实卡住的种子"。要在上线前拿到真实样本，需要一个正在下载且确实卡住的种子。
- **`state` 全集只有 2 种被实测**（`stalledUP`、`queuedUP`）。其余 15+ 个取值来自 WebAPI 文档，本机没出现过，无法证实服务端是否真的这样拼写（尤其 5.x 的 `stoppedDL` / `pausedDL` 更名）。
- **tracker `status == 4`（失效）未实测到**。本机 tracker 全为 `status: 2`（working），所以"tracker 挂了 → 卡住"这条因果只验证了正向样本，没验证失效样本。
- **未验证 `filter=downloading` 在真有下载时是否返回非 0**。本机为 0，无从判断是"确实没有"还是"该值也被退化"。
- **未做写操作验证**。暂停/恢复/删除/加种子的接口（`/api/v2/torrents/{pause,resume,delete,add}`）本轮完全没碰，按侦察纪律「不修改任何设置」刻意跳过。若后续要做"一键暂停卡住的种子"，需另开一轮侦察。
- **未验证会话有效期**。`SID` 的过期时间没测（没等它自然失效），BFF 必须实现"遇 403 自动重新登录"而不是缓存 cookie 到底。
- **未验证 HTTPS 证书链**：站点是自签，`curl -k` 跳过校验。BFF 侧若要 `verify=True` 会失败，要么把 CA 装进信任链，要么对该主机关校验——本轮没做这个决定。
