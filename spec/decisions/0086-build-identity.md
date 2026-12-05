# 0086 · 构建身份：commit / built_at / image_digest

日期：2026-12-05 状态：已实施
前置：[0004](0004-deploy.md)（部署方式）

## 背景

`/api/version` 只返回前端 HTML 的 md5 与 mtime。线上构建（11-30）早于 main（12-03），
但接口无法判断跑的是哪个 commit、哪次构建、哪个镜像；也没有任何“取不到”的显式语义。

## 决定

1. 启动时解析一次 `BuildInfo`，存 `app.state.build`；请求处理不执行 `git`、不读 Docker socket。
2. 字段来源与校验：
   - `commit`：`DECK_GIT_COMMIT`；缺失时若仓库根有 `.git`，`git -C <root> rev-parse HEAD`
     （1 秒超时）。合法 `^[0-9a-fA-F]{7,64}$`，小写输出。
   - `built_at`：`DECK_BUILT_AT`，必须带时区；输出 ISO-8601 秒精度。
   - `image_digest`：`DECK_IMAGE_DIGEST`，必须 `sha256:<64 hex>`。
   - 非法值 → `null` + `identity_source="invalid"`；缺失 → `null` + `"unknown"`；
     来自 env/git 分别标 `env`/`git`。
3. `/api/version` 保留 `hash/built/size/uptime`，增量返回 `version/commit/commit_short/
   built_at/image_digest/identity_source`，`Cache-Control: no-store`。
4. `compose.yaml` 显式透传三个 env（空值也透传）；`.env.example` 只写注释与空值。
5. 启动日志打印一行构建身份，取不到打印 `null`，不打印环境变量全量或凭据。

## 备选与否决

- **请求时执行 `git rev-parse`**：容器里可能没有 git、每个请求都慢、结果随工作树变化，
  不可复现；启动时解析一次。
- **用当前时间填 `built_at`**：会把“没注入”伪装成“刚构建”；禁止。
- **用镜像 tag 冒充 `image_digest`**：tag 可变，digest 不可变，语义不同；禁止。
- **读 Docker socket**：给应用增加宿主机权限面，且 NAS 上不一定挂载；改由部署侧注入。

## 影响与限制

部署侧必须导出 `DECK_GIT_COMMIT` / `DECK_BUILT_AT` / `DECK_IMAGE_DIGEST` 才能对应到真值；
取不到时接口明确返回 `null + unknown`。`image_digest` 的真值无法仅由代码验证。
