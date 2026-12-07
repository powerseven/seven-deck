# 0095 · 前端 Node 测试改用 `--input-type=module`

- 日期：2026-12-07
- 状态：已实施（本地提交，待主人验收）
- 交叉链接：[0086](0086-frontend-es-modules.md)（原生 ES modules 与 Node 行为桩）
- 前置：无

## 背景

`tests/test_frontend_*.py` 与 `tests/test_web_dom.py` 用 `node -e` 跑一小段 ES module
脚本。2026-12-07 本机 Node 升到 v26 后，这些测试全部在启动阶段失败：

```
node: bad option: --experimental-default-type=module
```

Node 26 已移除该参数（Node 22 起模块语法可自动识别，`-e` 下的顶层 `await` 也不需要它）。
测试跑不起来，前端回归就等于没有护栏。

## 决定

把测试里调用 Node 的参数从 `--experimental-default-type=module` 改成
`--input-type=module`。后者在 Node 22 / 26 都支持，仍然明确把 `-e` 脚本按 ESM 求值，
不需要 `package.json`、`.mjs` 文件或 `type: module` 声明。

**被否的方案**：直接删掉参数。Node 26 能自动识别，但 Node 20/22 的 `-e` 默认仍是
CommonJS，顶层 `await import(...)` 会失败；CI 或旧机器上会变成“本机能过、别处不过”。

**被否的方案**：给每个临时脚本写 `.mjs` 文件再执行。多一轮文件生命周期和清理，
收益只是换一种传参方式，测试可读性反而下降。

**被否的方案**：固定测试依赖某个 Node 版本。仓库没有 Node 构建链，也不该为了测试
锁定宿主机运行时。

## 兼容性与影响

| 位置 | 变更 | 兼容性 |
|---|---|---|
| `tests/test_frontend_api.py` | Node 参数改为 `--input-type=module` | Node 22+ 均可 |
| `tests/test_frontend_bootstrap.py` | 同上 | 同上 |
| `tests/test_frontend_import.py` | 同上 | 同上 |
| `tests/test_frontend_interactions.py` | 同上 | 同上 |
| `tests/test_web_dom.py` | 同上 | 同上 |

生产代码、部署方式和前端模块本身不变。

## 验证

- `node --version` → v26.0.0
- `uv run pytest -q tests/test_web_dom.py tests/test_frontend_interactions.py tests/test_frontend_api.py tests/test_frontend_bootstrap.py tests/test_frontend_import.py` → 全部通过
- `uv run pytest -q` → 全量通过（结果见提交说明）

## 已知限制

- 若以后 CI 镜像降到 Node 20 以下，需要重新评估；当前 CI 与开发机均 ≥ Node 22。
