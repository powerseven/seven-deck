# 0046 · Dockge 工具：AI 读栈清单、只落新栈（启动永远在面板）

日期：2026-10-25 状态：已实施
前置：[0008](0008-write-tools.md)（写工具预览确认链）、[0006](0006-mcp-server.md)（MCP 身份与入口）

## 背景

用户愿景：AI 能调度整个 NAS——包括**加容器**。Dockge 管着全部栈，但 deck
此前不认识它。问题拆两半：

- **读**：回答「现在跑着什么 / 有哪些栈」；
- **写**：加一个新容器。这是整个 NAS 上最重的写操作，0008 预览链必须全程在场。

## 决定

1. **读 = 扫栈目录，不走 Dockge API**。Dockge 的栈就是
   `stacks/<名字>/compose.yaml`，deck 把宿主机的 stacks 目录整挂进容器
   （`DOCKGE_STACKS_DIR=/nasstacks`），`list_stacks` 一次目录扫描读出
   栈名、服务、镜像、端口、env 样本。MCP `list_stacks`（READ_ONLY）与
   ask 的「有哪些容器/栈」意图走同一份实现；页面上给人看的回复**不赶
   env 值**（compose 里常有明文凭据），MCP 客户端全量拿。
2. **写 = 只落新栈的 compose.yaml**（`add_stack`，WRITE 注解）：
   - 栈名 `[a-z0-9][a-z0-9-]{1,40}`；>60KB 拒；compose 无 `services` 拒；
     **目标目录已存在一律拒**（deck 永不改/删已有栈，重名给出目录内容提示）；
   - 默认只预览（before=没有这个栈 / after=名字+compose 头 400 字），
     页面点「确认执行」才落盘；落盘后重读，写进 `.data/writes.log`（`stack.add`）；
   - **不启动容器**。落盘 ≠ 运行；用户去 Dockge 面板看到新栈点「启动」，
     那一步是天生的二次确认。deck 容器里没有 docker socket，也**不该有**。

## 被否方案

- **走 Dockge 的 socket.io 接口**（登录→getSocket→deploy stack）：要新依赖
  `python-socketio` + Dockge 账号凭据进 .env，且「deploy」直接把容器拉起来——
  一步跨过启动确认，比本项目想要的更激进。
- **SSH 到宿主机扫目录**：又开一条出容器的特权通道，扫描一次要一次 ssh；
  挂个只读性质的目录挂载是 NAS-API 形状里最平的一条路。
- **deck 自己 `docker compose up`**：deck 容器要 docker socket（等于拥有宿主机），
  直接违反 0013「deck 不碰 Docker」的进程边界。

## 后果

- `src/seven_deck/stacks.py`：`list_stacks()` / `add_stack(name, compose)`；
  解析不了的栈如实报解析错误，目录没挂上给一句说明，不是异常（硬规则 3）；
- mcp_tools 注册 `list_stacks`（READ_ONLY）、`add_stack`（WRITE）；
  ask 接线：意图 `stacks`（读），LLM 工具 `_run_tool` 预览→确认→apply 分支（写）；
- `compose.yaml` 加挂载 `- /volume5/docker/dockge/stacks:/nasstacks`；
  `.env.example` 记 `DOCKGE_STACKS_DIR=/nasstacks`；
- **v1 边界**：写挂载根目录意味着 deck 拿到的是可写挂载（误删风险）——
  用代码约束（只 mkdir  新名 + 已存在拒绝）；不做删除类操作；真删/改栈去
  Dockge 面板。挂载本身找不到只读挂法可用的旧账（用户改栈仍要走面板编辑器）；
- 测试基线 242（新增 5）。
