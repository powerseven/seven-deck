# 0084 · CI 质量门禁：pytest + ruff + 覆盖率记录

日期：2026-12-05 状态：已采纳
前置：[0053](0053-abs-auth-error-taxonomy.md)（把 pyflakes/ruff 入 CI 明确留给单独记录）、
[0001](0001-architecture.md)（单进程分层与测试边界）、
[0083](0083-normalization-cleanup.md)（测试基线回到绿）

## 背景

仓库已有 43 个测试文件、**359 条 pytest**，是当前最值钱的质量资产，但 `.github/workflows/`
不存在：测试只在人记得时本地跑，回归没有服务端拦截，红灯也能进 `main`。
`pyproject.toml` 只有 `[tool.pytest.ini_options]`，没有 lint、类型检查或覆盖率配置。

`0053` 在「被否方案」里已经把这件事说清：**把 pyflakes/ruff 写进 `pyproject.toml` 并加进 CI
是工程约定变更，必须单独一条记录说清工具、规则和是否阻断**。本记录就是补这一条。

2026-12-05 在 `05349a2` 的工作树上实测：

- `uv sync --frozen` 成功；`TZ=UTC uv run pytest -q` 为 **359 passed / 0 failed**；
- 选定低争议规则 `F401/F811/F821/F822/F823` 下 **26 error**（`F401` 25、`F811` 1）；
- 清理前语句覆盖率 **61%**（8372 statements / 3305 miss）；
- 仓库无 `.github/workflows/`，无 ruff / coverage 配置，无 `spec/architecture.md`。

## 决定

### 1. 一个 workflow、三个 job、只读权限

新增 `.github/workflows/ci.yml`：

- 触发：`pull_request` 到 `main`、`push` 到 `main`、`workflow_dispatch`；**不设** `paths` /
  `paths-ignore`，保证所有 PR 都跑；
- 顶层 `permissions: contents: read`，不读 secrets，不用 `pull_request_target`；
- `concurrency` + `cancel-in-progress: true`，同一 PR 的新提交取消旧运行；
- `ubuntu-latest`，每个 job `timeout-minutes: 15`；
- 三个 job：`test`、`lint`、`coverage`。

### 2. 工具链固定，依赖必须冻结

- `astral-sh/setup-uv@v5`，uv 固定 **0.13.12**，Python 固定 **3.12**，workflow 级 `TZ: UTC`；
- 每个 job 都执行 **`uv sync --frozen`**，不允许裸 `uv sync`，避免 CI 与本地依赖漂移；
- 不缓存 `.venv`，只用 setup-uv 的包缓存；缓存键依赖 `uv.lock`。

### 3. ruff 只开五条低争议规则

`pyproject.toml` 增加：

- dev 依赖：`pytest>=8,<9`、`ruff>=0.17,<0.18`、`coverage>=7,<8`；
- `[tool.ruff] target-version = "py312"`；
- `[tool.ruff.lint] select = ["F401", "F811", "F821", "F822", "F823"]`。

这五条只会抓「代码可能直接坏掉」的问题：未使用 import、重复定义、未定义名、未定义导出、
赋值前引用。**不启用** `F841`、`F541` 等风格类规则，**不启用**默认规则集或 `ALL`，
**不加** `per-file-ignores`、全局 `ignore` 或 `noqa`。

为使 `lint` 从第一次就 0 error，本工作项对 `src/` 与 `tests/` 做了 **import-only 清理**：
删除 25 处确认未使用的 import，消除 1 处重复导入（`main.py` 的 `Response` 保留
`fastapi.responses.Response`）。不改表达式、控制流、函数签名、测试断言或 mock 目标；
清理后重新跑 359 条测试，仍为 359 passed。

### 4. 覆盖率只记录，不设门槛

`pyproject.toml` 增加：

- `[tool.coverage.run] source = ["src/seven_deck"]`、`branch = false`；
- `[tool.coverage.report] show_missing = true`、`skip_covered = true`、`fail_under = 0`。

`coverage` job 执行 `uv run coverage run -m pytest -q` 与 `uv run coverage report`，
把报告写进 job summary，**本轮不是必需检查**。清理 import 后重新实测的最终基线：

```text
2026-12-05 / 基于 ef45b98（含本工作项 import-only 清理；父提交 640c86f）
uv run coverage run -m pytest -q && uv run coverage report
TOTAL 8364 statements / 3301 miss / 61%
statement coverage，branch=false，source=src/seven_deck
```

后续开闸计划（非本轮验收）：至少连续 5 个合并 PR 的 coverage 数字稳定、无解释不了的下跌后，
单独把 `fail_under` 改为 60，并把 `coverage` 加入必需检查。清理前 61%、清理后仍是 61%，
只比 60 高约 1 个百分点，**不适合本轮直接设硬门槛**。

### 5. `main` 分支保护

在 CI 至少成功跑过一次、`test` / `lint` 检查名已经出现后，为 `main` 开启保护：

- 必须走 PR，禁止直接 push；
- required status checks：**`test`、`lint`**（与 job `name` 大小写完全一致）；
- require branches to be up to date（strict）；
- block force pushes、block deletions；
- include administrators / 不允许绕过；确需 bypass 时必须在记录里写例外、原因和补偿措施；
- 不新增审批人数要求；`coverage` 本轮不加入必需检查。

**实际开启状态以分支保护 API 或等价截图证据为准。** 本工作区未验证到可用的 GitHub 管理员
凭据，不能用“配置已写”代替“门禁已生效”；拿不到权限时，交付必须如实标记为阻塞 / 需人工，
由仓库 owner 执行。本记录只固定目标配置，不声称已经生效。

### 6. 架构索引

新增 `spec/architecture.md`：运行时全景、代码分层、数据与状态、工程质量、83 条 ADR 索引
（现有 82 条 + 本记录）与维护规则。它是导航，不是第二套决策源；与 ADR 冲突时以 ADR 为准。
`0001` 与本记录末尾各加一行回链。

## 备选方案与为什么没选它

**继续无 CI**
没选它，因为：359 条测试没有服务端拦截，回归只能靠自觉；红灯 PR 可以直接进 `main`，
这正是本工作项要解决的问题。

**只做 pre-commit**
没选它，因为：pre-commit 可本地绕过（`--no-verify`），也不是服务端门禁；
PR 上的检查才是对所有人的硬约束。

**ruff 全量规则或默认规则集**
没选它，因为：实测 `--select ALL` 有 12686 条、默认启用集有 345 条，会制造大量噪声，
第一次运行就把主干打红；本轮只开五条低争议规则，后续加规则单独 PR、先在当前代码上跑绿。

**mypy / pyright 全量类型检查**
没选它，因为：本轮目标是建立最小可运行门禁；全量类型检查会引入大量历史类型缺口，
需要单独评估与分阶段清理，混进来会让 PR 无法评审。

**本轮直接设 60% 覆盖率硬门槛**
没选它，因为：清理前只有 61%，删除 import 还会改变总语句数；只比门槛高约 1 个百分点，
很容易造成假红。先记录清理后的最终值，稳定后再单独开闸。

**用 `uvx ruff` 临时工具而非 dev 依赖**
没选它，因为：CI 与本地会各自解析版本，无法冻结、无法复现；写进 dev 依赖并用
`uv sync --frozen` 才能保证两边同一版本（ruff 0.17.6）。

**多 Python 版本矩阵**
没选它，因为：当前声明与镜像只支持 3.12，矩阵只增加 CI 时间，不增加有效覆盖；
将来真要支持多版本时另开工作项。

**外部 CI 服务（非 GitHub Actions）**
没选它，因为：会引入外部依赖、账号与凭据，GitHub Actions 已足够承载这三个 job；
本需求不授权新增外部服务。

## 后果

- 每个 PR 增加约 1–2 分钟（三个 job 并行；本地测试约 30–45 秒，coverage 再跑一遍）。
- dev 依赖增加 ruff / coverage，`uv.lock` 只增加这两个包及其条目；运行时依赖不变。
- 26 处历史 lint 告警一次清理完，`ruff check src tests` 为 0 error；测试仍为 359 passed。
- 覆盖率有可追踪基线（61%），但本轮不阻断；后续开 60% 需要单独工作项。
- `main` 保护依赖 GitHub 管理员权限；缺权限时交付阻塞，不能声称门禁已生效。
- 新增 `spec/architecture.md` 后，新增 / 移动 ADR 必须在同一次改动更新索引，否则会产生死链或漏项。

## 链接

- [架构索引](../architecture.md)
- [0001 · 单进程 BFF + 适配器 + 原生前端](0001-architecture.md)
- [0053 · ABS 代登录的错误分类](0053-abs-auth-error-taxonomy.md)
- [0083 · 规范化整修](0083-normalization-cleanup.md)

---

[架构索引](../architecture.md)
