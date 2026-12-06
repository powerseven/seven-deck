# 0090 · 服务地址配置：Settings 与 services.yaml 的职责

> 状态：**实施中（待人工验收）**
> 关联：`0005`（取数/输出地址分开）、`0017`（一站式登录一张表）、`0082`（服务地址规则）、`0088`（统一账号）、`0089`（Krea 别名）
> 基线：`main@cc9b175`

## 背景

`bindcheck.py` 写死 `192.168.31.x` 与端口；`api/deck.py`、`api/health.py`、
`inprogress.py`、`family.py`、`services/sso.py` 多处用
`os.environ.get("READER_URL") or "http://192.168.31.231:3310"` 兜底；`sso.py` 的必需
5 个应用把公网/内网地址写成字面量。结果是同一地址散落多处，换部署或没有该服务时
既改不全，也无法在账号中心诚实表达「未配置」。

## 决策

1. **必需服务以 `Settings` 为唯一事实源**：`EMBY_*` / `ABS_*` / `CALIBRE_*` / `QB_*` /
   `MP_*` 的取数与输出地址从 `core/config.py` 读；`services/sso.public_url()` /
   `internal_url()` 按应用解析，`sso.py` 只保留非必需应用的既有字面量（不在本期清理）。
2. **新增/收口键**：`READER_URL`、`READER_PUBLIC_URL`、`KREA_URL`、`KREA_PUBLIC_URL`
   （`KREA_*` 优先，二者不同时生效）、`TING_URL`、`TING_PUBLIC_URL`、`POD_URL`、
   `POD_PUBLIC_URL`、`QB_PUBLIC_URL`、`CW_URL`。`.env.example` 同步占位符。
   `ting/pod` 的公网地址未配置时由 `ABS_PUBLIC_URL + /ting|/pod` 派生。
3. **公网输出**：`Settings` 额外保留 `emby_public_raw` 等原始值；账号中心先取显式
   raw 值，仍为空时回退 `services.yaml` 卡片 `url` 的 **origin**，绝不回退 `*_URL`
   的内网取数地址；其它深链继续沿用「未配置 PUBLIC 时回退内网」的兼容语义（`0005`）。
   显式 raw 与卡片回退都要过内网校验：RFC1918、回环、链路本地、IPv6 私网/回环、
   `100.64/10`（Tailscale/CGNAT）都返回空并禁用「打开」。`.env.example` 因此把
   `QB_PUBLIC_URL` 写为 `https://qb.tinyseven.cc:7777`，不能拿 CGNAT 展示地址冒充公网。
4. **删掉三处硬编码**：`bindcheck.py` 的内网 IP/端口、`inprogress.py` 的
   `audiobook.tinyseven.cc`/`book.tinyseven.cc`、`book_session.py` 的 CW IP。reader/CW
   基址为空时不发请求、只降级该块。
5. **`services.yaml` 只做展示与非必需服务的兜底**（`0082`）：必需服务（Emby / ABS /
   reader / qB / MoviePilot）的健康目标只从 `Settings` 解析；设为空即不产生探测目标，
   接口返回 `unconfigured`，不允许 YAML 的历史内网地址顶替。`TING_URL` / `POD_URL`
   参与探测，其它非必需应用仍可回退 YAML。配置缺失不阻止启动。
6. **不泄露**：`/api/health/services`、`/api/me/bindings` 不返回内网地址/密钥；
   `/api/sso-apps` 新增能力与配置状态，但不下发内部地址。

## 备选与不选理由

- **继续各处 `os.environ.get` 兜底**：同一键多种解析、无默认值契约，且容易把内网地址
  写进响应；不选。
- **把地址全搬进 `services.yaml`**：YAML 是展示/健康清单，含内网与 Tailscale 地址；
  用它做账号中心输出会泄露，也不适合放密钥相关配置；不选。
- **本期清理全部 14 个应用的字面量**：会扩大 diff 与回归面，且非必需应用不在验收内；
  不选（列入后续清理，ADR 不声称已清）。
- **探测地址缺失时显示离线**：会误导成服务故障；改为 `unconfigured`。

## 后果与风险

- 未配置 `READER_*` 时账号中心「看书」为未配置；不影响 Emby/ABS/qB/MP。
  `.env.example` 给出可直接工作的 reader 内网/公网示例，`QB_PUBLIC_URL` 显式写公网；
  默认配置下 qB 与 reader 都能得到「打开」，但 qB 不再依赖 CGNAT 卡片回退。
- `ting/pod` 未配置公网时相关入口禁用，但 `/api/now` 仍可返回已解析条目（无链接）。
- 回滚：删除新增配置键不会影响旧地址；`sso.py` 非必需应用字面量保持原样。
- `probe_cache.status` 已加列，旧缓存按 up 布尔回退。

## 验证

```bash
uv run pytest -q tests/test_config_contract.py tests/test_account_hub.py tests/test_mapping_status.py
uv run ruff check src tests
```

- 必需服务 `configured` 只依赖 `Settings`；清空地址仍能启动。
- 改 `EMBY_URL` 后 `health_targets()['emby']` 跟着变；清空后不产生目标。
- `src/seven_deck/{bindcheck,inprogress,api/health,api/deck,services/sso,book_session}.py`
  不再出现 `http://192.168.31`。
- `/api/health/services` 返回结构化 `services` 与 `checked_at`，未配置优先返回
  `unconfigured`，不被旧探测缓存覆盖。
- 账号中心 `public_url` 拒绝显式内网/CGNAT/IPv6 回环；默认 `.env.example` 的 qB
  是 `https://qb.tinyseven.cc:7777`（`tests/test_config_contract.py`）。
