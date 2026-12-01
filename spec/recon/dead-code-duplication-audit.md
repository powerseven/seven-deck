# 死代码与重复实现扫描报告

> 平台工作项：`issue-1796119423011277197` · 提出者：七小家 · 决策级别：`review`
> 上游：`requirement.md`（sha256 `0a25bfc0…7a78`）、`design.md`（sha256 `723a64c8…9e49`）
> 扫描日期：2026-12-01 · 工作分支 `feature/requirement-10-20261201-2349` · 基线 `main` = `8f03313`
> **本报告只做盘点，不删代码、不改代码、不重构。** 第 4 节的建议没有一条是施工令。
>
> **修订（2026-12-01，按评审 D1–D6）**：① §2.2 `tests 引用` 改为逐符号实测值（原为全局同名节点数 15），
> 并把 `stirling`/`moviepilot`/`kavita` 移出「仅测试引用」单列；② §1 `tests importer` 统一为去重模块数
> （原为边数 2 倍）；③ §2.1 补 `favorites.has`、`sso.public_view`，A5 脚本升级为模块限定匹配；
> ④ A3 的 `18` 改 `10`；⑤ DUP-H `5 个` 改 `6 个`；⑥ DUP-B「≥32 处裸字面量」改「12 处裸数字字面量」
> 并写清 AST 判定口径。另补 DUP-M（`sso.APPS` 摊平逻辑重复）与第 9 节决策 6。**只改本文件，源码零改动。**

---

## 方法与检索范围

### 环境（可复核）

| 项 | 实测 | 命令 |
|---|---|---|
| Python | `3.12.16` | `/app/python/bin/python3.12 -V`（`python3.12` **不在 PATH**；`/usr/bin/python3` 是 3.11，解析不了 `ask.py` 的 3.12 f-string，**扫描必须用 3.12**） |
| `uv` | **不在 PATH** | `command -v uv` → 空（与测试环境约定的「已预置」不符） |
| `node` | 可用 | `node -v` |
| 依赖环境 | `/tmp/venv1`（pip 解析，**非** `uv.lock` 锁定） | 见「复现命令」A9 |
| git | 必须清 `GIT_CONFIG_*` | `env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT -u GIT_CONFIG_KEY_0 -u GIT_CONFIG_VALUE_0 git …` |

### 范围

- **被扫描对象**：`src/seven_deck/**/*.py` 共 **61** 个真实源文件（42 个顶层 + 19 个 `adapters/`，含两个 `__init__.py` 与 `base.py`）。
  `find src/seven_deck -name '*.py' | wc -l` → `61`。
- **证据语料**（只读检索）：`src/`、`tests/`、`web/`、`infra/`、`spec/`、`services.yaml`、`compose.yaml`、`pyproject.toml`、`AGENTS.md`、`.env.example`。
- **macOS 元数据**：`find . -name '._*' -not -path './.git/*' | wc -l` → **0**。需求初稿提到的「54 个 `._*` 文件」在本工作区**未检出**（`.gitignore:65` 的 `._*` 已生效），不计入范围。

### 判定口径（与 `design.md` §2 一致）

| 术语 | 可执行判定 |
|---|---|
| **未引用模块** | `src/**/*.py` 的 AST `Import` / `ImportFrom` 中，解析后**没有任何边**指向该模块。`from . import x`（`node.module is None`）与「导入子模块会执行父包 `__init__`」都算边 |
| **仅测试引用** | 上者为真，但 `tests/**/*.py` 有静态边；与「死代码」严格区分（D6） |
| **动态引用风险** | 命中任一：`importlib.import_module` / `__import__` / `getattr(module, name)` / `@server.tool` / `@app.*` / 字符串 `"模块:函数"` / 配置或 YAML 里的模块名 |
| **未被调用的公开符号** | 顶层 `def`/`async def`/`class` 且名不以 `_` 开头；在 `src`+`tests` 的 AST 里**除声明行外零次** `Name`/`Attribute`/`alias` 出现 |
| **「零调用」符号** | 有引用但从未作为 `Call.func` 出现——用于抓「函数对象传递」，**不等于**死代码 |
| **重复实现** | 同一语义在 ≥2 文件出现 ≥90% 结构相似（`difflib.SequenceMatcher`，去 docstring 后比较 `ast.unparse`），或同一常量/兜底字符串 ≥3 处硬编码 |
| **风险分级** | `低`=纯死代码；`中`=仅测试引用或仅字符串引用；`高`=动态导入/装饰器注册/配置驱动/可能被外部脚本调用；`禁止删`=线上入口或决策记录要求保留 |

### 证据形式

每条结论至少满足其一：**(a)** 精确到 `file:line` 的引用位置；**(b)** 一条可直接粘贴执行的检索命令 + 真实输出片段（截断处已标注）。「我查过了没有」不算证据。

### 两个必须写进方法节的坑（本次真实踩到）

1. **`from . import x` 的 `node.module` 是 `None`**。第一版扫描脚本只处理 `node.module` 非空的情况，结果把 42 个顶层模块**全部**误报成「零 importer」。正确做法是把 `level` 按包深度回退后用 `ast.ImportFrom.names` 拼全名。
2. **`from __future__ import annotations` 是假阳性源**。61 个文件里 57 个含这一行，用 `grep -w annotations` 判「`annotations.py` 有没有人 import」会得到 57 个假命中。必须走 AST 的 `ImportFrom` 并排除 `__future__`。

### 扫描脚本

一次性脚本放在 `/tmp/scan.py`、`/tmp/sim.py`、`/tmp/matrix3.py`，**不落库**（`design.md` 硬约束 H1）。报告里只贴命令与输出，不贴脚本文件。

---

## 1) 未被 import 的模块

判定：`src/` 静态零 importer 的模块共 **10** 个。按「是否有别的方式活着」分三类。

| # | 模块 | `file:line` | src importer | tests importer | 疑似动态引用 | 风险 | 结论 |
|---|---|---|---|---|---|---|---|
| 1 | `seven_deck.__main__` | `src/seven_deck/__main__.py:1` | 0 | 0 | **D5**：`python -m seven_deck` 拉起 | 禁止删 | 入口模块，静态零 importer 属正常 |
| 2 | `seven_deck.mcp_server` | `src/seven_deck/mcp_server.py:1` | 0 | 0 | **D5**：`AGENTS.md:154` 的 `uv run python -m seven_deck.mcp_server` | 禁止删 | 入口模块 |
| 3 | `seven_deck.adapters.dsm` | `src/seven_deck/adapters/dsm.py:1` | 0 | 0 | **D1**：`sso.py:269,276,283` 的 `auth="dsm:authenticate"` / `check="dsm:check_session"` | 高 | 靠 `sso.resolve()` 反射活着，**不是死代码** |
| 4 | `seven_deck.adapters.stirling` | `src/seven_deck/adapters/stirling.py:1` | 0 | 0 | **D1**：`sso.py:256` 的 `auth="stirling:authenticate"`；**D7**：`services.yaml:199` 卡片 `id: stirling` | 高 | 同上 |
| 5 | `seven_deck.adapters.lucky` | `src/seven_deck/adapters/lucky.py:1` | 0 | 1 | **D1**：`sso.py:263`；**D6**：`tests/test_sso_apps.py:128` | 高 | 同上 |
| 6 | `seven_deck.adapters.dockge` | `src/seven_deck/adapters/dockge.py:1` | 0 | 1 | **D1**：`sso.py:291`；**D6**：`tests/test_sso_apps.py:92,107` | 高 | 同上 |
| 7 | `seven_deck.adapters.octop` | `src/seven_deck/adapters/octop.py:1` | 0 | 1 | **D1**：`sso.py:298`；**D6**：`tests/test_sso_apps.py:157` | 高 | 同上 |
| 8 | `seven_deck.adapters.hermes` | `src/seven_deck/adapters/hermes.py:1` | 0 | 1 | **D1**：`sso.py:312`；**D6**：`tests/test_sso_apps.py:220` | 高 | 同上 |
| 9 | `seven_deck.adapters.moviepilot` | `src/seven_deck/adapters/moviepilot.py:1` | 0 | 1 | **D1**：`sso.py:241`；**D6**：`tests/test_moviepilot.py:14,116,140` | 高 | 同上 |
| 10 | `seven_deck.adapters.kavita` | `src/seven_deck/adapters/kavita.py:1` | 0 | 0 | **无** | **低（确认死）** | 全仓库唯一「零引用」模块，见下 |

> `tests importer` 是**去重后的测试文件数**（不是 import 语句的边数，也不是 `ast.ImportFrom` 节点数）。
> 所以 `lucky`/`dockge`/`octop`/`hermes`/`moviepilot` 都是 **1**（`tests/test_sso_apps.py` 或
> `tests/test_moviepilot.py`），`dsm`/`stirling`/`kavita` 为 **0**。与下方实测输出、附录三处口径一致。

**证据命令与真实输出**

```console
$ cd seven-deck && PYTHONPATH=src /app/python/bin/python3.12 - <<'PY'
# 见 /tmp/scan.py；核心是把 ast.ImportFrom 的 level 按包深度回退后拼全名
PY
# 零 src importer 模块（distinct importer 取 0）：
seven_deck.__main__            tests=0
seven_deck.adapters.dockge     tests=1
seven_deck.adapters.dsm        tests=0
seven_deck.adapters.hermes     tests=1
seven_deck.adapters.kavita     tests=0
seven_deck.adapters.lucky      tests=1
seven_deck.adapters.moviepilot tests=1
seven_deck.adapters.octop      tests=1
seven_deck.adapters.stirling   tests=0
seven_deck.mcp_server          tests=0
```

```console
$ grep -n '"dsm:\|"dockge:\|"hermes:\|"kavita:\|"lucky:\|"moviepilot:\|"octop:\|"stirling:' src/seven_deck/sso.py
241:        inject=_moviepilot_inject(), auth="moviepilot:authenticate", check="moviepilot:check_token",
256:        inject=_stirling_inject(), auth="stirling:authenticate", check="stirling:check_token",
263:        inject=_lucky_inject(), auth="lucky:authenticate", check="lucky:check_token",
269:        login_js=_dsm_login_js(), auth="dsm:authenticate", check="dsm:check_session",
276:        login_js=_dsm_login_js(), auth="dsm:authenticate", check="dsm:check_session",
283:        login_js=_dsm_login_js(), auth="dsm:authenticate", check="dsm:check_session",
291:        login_js=_dockge_login_js(), auth="dockge:authenticate", check="dockge:check_token",
298:        inject=_octop_inject(), auth="octop:authenticate", check="octop:check_token",
312:        inject=_hermes_inject(), auth="hermes:authenticate", check="hermes:check_token",
```

运行时这条字符串确实被消费（不是「写了没人用」）：

```console
$ grep -rn 'sso.resolve(' src/seven_deck/*.py
src/seven_deck/main.py:702:        info = await sso.resolve(spec.auth)(settings, username, password)
src/seven_deck/main.py:2211:            info = await sso.resolve(spec.auth)(settings, username, password)
src/seven_deck/vault.py:350:            await sso.resolve(spec.auth)(settings, cred["username"], cred["password"])
src/seven_deck/vault.py:357:    check = sso.resolve(spec.check)
src/seven_deck/vault.py:358:    auth = sso.resolve(spec.auth)
```

`resolve()` 本体（`sso.py:336-344`）用 `importlib.import_module(f".adapters.{mod_name}", ...)` + `getattr(mod, fn_name)`——纯文本 grep 永远看不到这些 import 边。

### `adapters/kavita.py`：唯一确认的死模块

```console
$ grep -rn 'kavita' src tests services.yaml compose.yaml .env.example web
src/seven_deck/adapters/kavita.py:3:实测（recon/kavita.md，2026-10-29）：登录是 `POST /api/Account/login`，
src/seven_deck/adapters/kavita.py:24:STORAGE_KEY = "kavita-user"
src/seven_deck/adapters/kavita.py:26:#: 注入 kavita-user 时不该带的东西：token/refreshToken 由帮手页用占位符
src/seven_deck/adapters/kavita.py:33:    url = getattr(st, "kavita_url", "")
src/seven_deck/adapters/kavita.py:68:    url = getattr(st, "kavita_url", "")
tests/test_sso_apps.py:256:    assert "kavita" not in keys  # 0064：Kavita 当天下线，Readest 无登录不入表
```

除模块自身与一条**「必须不出现」的断言**外，全仓库零命中。另外三项也都为空：

```console
$ grep -n 'kavita' src/seven_deck/config.py            # 无输出，exit=1
$ grep -n 'kavita' services.yaml                       # 无输出
$ grep -rn 'seed_kavita' src/seven_deck/               # 无输出
```

`spec/decisions/0064-readest-web-reader.md:41-50` 的撤除清单里明确写了要删 `adapters/kavita.py`
与 `vault.seed_kavita`、`config` 的 `KAVITA_*` 三项——**代码撤了一半**：`seed_kavita`、`KAVITA_*` 配置、
`services.yaml` 卡片都已不在，只剩 `adapters/kavita.py` 这个 76 行文件。这是本报告唯一「确认死」的模块。

> 但它仍**不能**被当作「可以删」：`getattr(st, "kavita_url", "")` 说明它曾经依赖一个已不存在的配置字段，
> 应急回滚（`0064:82-84` 的「如要复活」）需要它。是否删除见第 4 节 P3、第 9 节待人工决策。

### 非结论：两个 `__init__.py`

`src/seven_deck/adapters/__init__.py` 是**空文件**（0 行）。它在 AST 意义上被 29 个模块 import（任何
`from .adapters.x import y` 都会执行它）。**不能删**——删了 `seven_deck.adapters` 就不是包了。

---

## 2) 定义但从未被调用的公开符号

### 2.1 全仓库零引用（5 个：2 个 private + 3 个 public）

> 口径：**静态引用 + `sso.APPS` 的 `"模块:函数"` 字符串引用都为 0**。同名不同模块的符号按
> import alias 解析到定义模块后再比对（`favorites.has` 不会被 `vault.has` 遮挡，`sso.public_view`
> 不会被 `users.public_view` 遮挡）。检索脚本见 A5。

| 符号 | `file:line` | 可见性 | 引用数 | 检索方式 | 风险 | 建议 |
|---|---|---|---|---|---|---|
| `_reply_resume` | `src/seven_deck/ask.py:491` | private | **0** | AST + `grep -rn '_reply_resume' src tests`（仅声明行） | **低** | 可删（见第 4 节 P3） |
| `_save_user_links` | `src/seven_deck/users.py:139` | private | **0** | AST + `grep -rn '_save_user_links' src tests`（仅声明行） | **低** | 可删 |
| `data_file` | `src/seven_deck/users.py:463` | **public** | **0** | AST + `grep -rn 'data_file' src tests web spec services.yaml` | **中** | **保留**（公开名，可能被 NAS 脚本调用） |
| `favorites.has` | `src/seven_deck/favorites.py:46` | **public** | **0** | 模块限定 AST + `grep -rn 'favorites\.has' src tests web` → 0；`favorites` 只用了 `.listing`（`main.py:2678`）与 `.set`（`main.py:2692`） | **低** | 可删（模块在用、函数没人调；公开名，删前按 `data_file` 同口径确认仓库外调用） |
| `sso.public_view` | `src/seven_deck/sso.py:362` | **public** | **0** | 模块限定 AST + `grep -rn 'sso\.public_view' src tests web` → 0；同一段摊平逻辑内联在 `main.py:2285-2292` | **中** | **与 `main.py:2285-2292` 二选一**（见 DUP-M 与第 9 节决策 6，至少保留一份） |

```console
$ grep -rn '_reply_resume\|_reply_brief' src tests --include=*.py
src/seven_deck/ask.py:480:async def _reply_brief(binding: dict[str, str] | None = None) -> str:
src/seven_deck/ask.py:491:async def _reply_resume(binding: dict[str, str] | None = None) -> str:
src/seven_deck/ask.py:775:        return {"ok": True, "reply": await _reply_brief(binding), "pending": None}

$ grep -rn '_save_user_links' src tests --include=*.py
src/seven_deck/users.py:139:def _save_user_links(uid: str, links: list[dict[str, Any]]) -> dict[str, Any] | None:

$ grep -rn 'data_file' src tests web spec services.yaml
src/seven_deck/users.py:463:def data_file() -> Path:

$ grep -rn 'favorites\.has\|sso\.public_view' . \
    --include='*.py' --include='*.html' --include='*.js' --include='*.yaml' --exclude-dir=.git | wc -l
0
```

五条都可解释：

- `_reply_resume:491` 与 `_reply_brief:480` 同构，但调用点 `ask.py:775` 只调 `_reply_brief`。「继续」问法
  的实际实现在 `_resume_out:508`（`decisions/0045` 把继续卡改成直接给播放载荷），`_reply_resume` 是被
  取代后的遗留。
- `_save_user_links:139` 与 `add_my_link:149` 做同一件事（读-改-写 `my_links`），后者把写盘逻辑**内联**了，
  前者没有被任何路径调用。
- `data_file:463` 只是 `return _USERS_FILE` 的一行包装，**没有任何 `_` 前缀**。仓库里没人用，但它是公开名，
  外部脚本/NAS 上的手工调用不可见——按需求 §4 的边界，不能把「本仓库没引用」等同于「可以删」。
- `favorites.has:46` 是一行 `any(...)` 判断「某人有没有收藏某条」。`main.py:44` 只 import 了模块，
  实际调用的是 `listing`（`:2678`）与 `set`（`:2692`）；`vault.has` 的 6 条命中属于另一个模块，不能算到它头上。
- `sso.public_view:362` 把 `sso.APPS` 摊平成 `{key,label,host,kind}`，本仓库零调用；但
  `main.py:2285-2292` 手写了同一段逻辑（并多给 `prefix`/`default_then` 两个字段）。这是「零引用函数」
  与「重复实现」重叠的一项，删除/合并必须二选一，见 DUP-M。

### 2.2 静态零 src 引用的 12 个符号：按活着的机制分三类

这一节一共 **12 个 = 10 个 `check_token` + 2 个真·仅测试**，分三类：字符串反射（9）、真·仅测试（2）、
随死模块（1）。**不能把这 12 个统称为「仅测试引用」**——`stirling`、`moviepilot` 的 tests 引用是 **0**，
`kavita` 连 `sso.APPS` 条目都没有；真正只靠测试活着的只有 `describe` 与 `stats`。

#### 2.2.1 `check_token`：靠 `sso.APPS` 字符串反射活着（9 个）

| 符号 | `file:line` | src 引用 | tests 引用（逐符号实测） | 活着的机制 | 测试兜底 | 风险 |
|---|---|---|---|---|---|---|
| `abs.check_token` | `adapters/abs.py:460` | 0 | **6** | **D1** `sso.py:227` `check="abs:check_token"` | 有（`tests/test_sso.py`） | 高 |
| `dockge.check_token` | `adapters/dockge.py:99` | 0 | **2** | **D1** `sso.py:291` | 有（`tests/test_sso_apps.py`） | 高 |
| `emby.check_token` | `adapters/emby.py:474` | 0 | **3** | **D1** `sso.py:220` | 有（`tests/test_sso.py`） | 高 |
| `hermes.check_token` | `adapters/hermes.py:48` | 0 | **1** | **D1** `sso.py:312` | 有（`tests/test_sso_apps.py`） | 高 |
| `lucky.check_token` | `adapters/lucky.py:56` | 0 | **1** | **D1** `sso.py:263` | 有（`tests/test_sso_apps.py`） | 高 |
| `moviepilot.check_token` | `adapters/moviepilot.py:62` | 0 | **0** | **D1** `sso.py:241` | **无（0 条）** | 高 |
| `octop.check_token` | `adapters/octop.py:59` | 0 | **1** | **D1** `sso.py:298` | 有（`tests/test_sso_apps.py`） | 高 |
| `stirling.check_token` | `adapters/stirling.py:48` | 0 | **0** | **D1** `sso.py:256` | **无（0 条）** | 高 |
| `weknora.check_token` | `adapters/weknora.py:53` | 0 | **1** | **D1** `sso.py:305` | 有（`tests/test_sso_apps.py`） | 高 |

**逐符号计数证据**（`tests` 引用 = 落在该符号所属测试函数/断言里的 `*.check_token` 引用，不是全局同名节点数）：

```console
$ grep -n 'abs_mod\.check_token\|emby_mod\.check_token' tests/test_sso.py
191:    original = emby_mod.check_token
192:    emby_mod.check_token = fake_check
196:        emby_mod.check_token = original
213:    o_check, o_auth = abs_mod.check_token, abs_mod.authenticate
214:    abs_mod.check_token, abs_mod.authenticate = fake_check, fake_auth
218:        abs_mod.check_token, abs_mod.authenticate = o_check, o_auth
231:    o_check = abs_mod.check_token
232:    abs_mod.check_token = fake_check
237:        abs_mod.check_token = o_check
# 合计 abs=6、emby=3

$ grep -n 'mod\.check_token' tests/test_sso_apps.py | sed 's/SimpleNamespace([^)]*)/SimpleNamespace(…)/'
111:    assert asyncio.run(mod.check_token(SimpleNamespace(…), "dockge-jwt")) is True
112:    assert asyncio.run(mod.check_token(SimpleNamespace(…), "expired-jwt")) is False
147:    assert asyncio.run(mod.check_token(SimpleNamespace(…), "lucky-jwt")) is True
179:    assert asyncio.run(mod.check_token(SimpleNamespace(…), "octop-tok")) is True
211:    assert asyncio.run(mod.check_token(SimpleNamespace(…), "wk-tok")) is True
243:    assert asyncio.run(mod.check_token(SimpleNamespace(…), "hm-tok")) is True
# 按各 test 函数内的 `import ... as mod` 归属：dockge=2、lucky/octop/weknora/hermes=1

$ grep -c 'check_token' tests/test_moviepilot.py   # 0
$ grep -rn 'stirling' tests --include=*.py         # 无输出，0 个文件命中
```

> 归类说明：`stirling`、`moviepilot` 属于**仅字符串引用（无测试兜底）**，都不在「仅测试引用」里。
> `tests/test_sso.py:191-192` 里 `emby_mod.check_token` 的 monkeypatch 也只是替身，不是行为测试
> （真正的行为覆盖在 `:213-237` 的 `abs` 与 `test_sso_apps.py` 的各家）。

#### 2.2.2 随死模块一起死（1 个）

| 符号 | `file:line` | src 引用 | tests 引用 | 活着的机制 | 风险 |
|---|---|---|---|---|---|
| `kavita.check_token` | `adapters/kavita.py:66` | 0 | **0**（只有 `tests/test_sso_apps.py:256` 的「必须不出现」反向断言） | 无（`sso.py` **无 kavita 条目**）；模块本身见 §1 末「确认死」 | 低（随模块一起死，建议保留作 0064 回滚备份） |

#### 2.2.3 真·仅测试引用（2 个）

| 符号 | `file:line` | src 引用 | tests 引用 | 活着的机制 | 风险 |
|---|---|---|---|---|---|
| `hermes_agents.describe` | `adapters/hermes_agents.py:72` | 0 | **2** | 仅 `tests/test_agents.py:47,52` | **中（真·仅测试）** |
| `annotations.stats` | `annotations.py:127` | 0 | **1** | 仅 `tests/test_annotations.py:46`；`main.py` 读划线走 `anns.list_for` | **中（真·仅测试）** |

> 结论：9 个有 `sso.APPS` 条目的 `check_token` 的**真实调用者**是 `sso.resolve(spec.check)`
> （`vault.py:357-360`），属协议反射；其中 7 个另有测试兜底，`stirling`/`moviepilot` **没有任何测试兜底**
> （`kavita` 连 `sso.APPS` 条目都没有，是第 10 个）。真正只有测试在用的只有 `describe` 与 `stats`。

### 2.3 「有引用但零调用点」的 9 个公开符号（**全是误报陷阱**）

| 符号 | `file:line` | 引用位置 | 为什么不是死代码 |
|---|---|---|---|
| `Adapter` | `adapters/base.py:58` | 5 个子类 `class XxxAdapter(Adapter)`：`abs.py:185`、`calibre.py:118`、`emby.py:143`、`nba.py:76`、`qbittorrent.py:72` | 基类，引用是 `ast.Name` 在 `ClassDef.bases` 里，不是 `Call.func` |
| `NbaAdapter` | `adapters/nba.py:76` | `snapshot.py:10` 导入、`snapshot.py:17` 放进 `ADAPTERS` 元组，`snapshot.py:41` 才 `a.run()` | 类对象传递后实例化，调用点不在同名符号上 |
| `McpHttpMiddleware` | `mcp_http.py:12` | `main.py:40` 导入、`main.py:3043` `app.add_middleware(McpHttpMiddleware, ...)` | ASGI 中间件由 Starlette 实例化 |
| `get_server_id` | `adapters/emby.py:488` | `main.py:713` `from .adapters.emby import get_server_id as emby_server_id`；`main.py:2231`、`search.py:54`、`vault.py:369` 同款别名 | **以别名导入**，实际调用名是 `emby_server_id`（`main.py:715`）；AST `alias` 已计入引用 |
| `seed_calibre` | `vault.py:264` | `main.py:179` `for seed, label in ((vault.seed_calibre, "Calibre-Web"), ...)` 然后 `await seed()` | **函数对象**放进元组 |
| `seed_moviepilot` | `vault.py:273` | 同上 | 同上 |
| `create_manual_doc` | `adapters/weknora.py:226` | `library.py:161` `_run("create", weknora.create_manual_doc, ...)` | **回调**传给 `_run`，`library.py:157` 里 `await fn(*args)` |
| `update_manual_doc` | `adapters/weknora.py:243` | `library.py:165` | 同上 |
| `delete_doc` | `adapters/weknora.py:255` | `library.py:170` | 同上 |

```console
$ grep -rn 'get_server_id' src/seven_deck/*.py src/seven_deck/adapters/*.py
src/seven_deck/main.py:713:                from .adapters.emby import get_server_id as emby_server_id
src/seven_deck/main.py:2231:                from .adapters.emby import get_server_id as emby_server_id
src/seven_deck/search.py:54:            from .adapters.emby import get_server_id
src/seven_deck/vault.py:369:            from .adapters.emby import get_server_id
```

> 这一节是**给后续清理者的防误删清单**：这 9 个符号用 `grep -c 'name('` 一查都是 0，但删了会直接炸。

### 2.4 装饰器注册（D3/D4）——不在上面的统计里

- `main.py` 共 **112** 处 `@app.*`（`grep -c '@app\.' src/seven_deck/main.py` → `112`）：路由处理函数的
  「调用者」是 ASGI 分发，静态零调用是**设计如此**。
- `mcp_tools.py` 共 **26** 处 `@server.tool`（`grep -c '@server.tool' src/seven_deck/mcp_tools.py` → `26`）。
  `tool_*` 函数（`mcp_tools.py:87-441`，28 个公开符号）部分还被 `ask.py` 直接调用
  （如 `ask.py:1286` `tool_get_brief(...)`），部分只由 MCP 协议注册消费——**两种都不能删**。

---

## 3) 重复实现

> 相似度数字来自 `/tmp/sim.py`：同名顶层函数去 docstring 后 `ast.unparse`，用
> `difflib.SequenceMatcher(None, a, b).ratio()` 比较。片段一律 ≤6 行。

### DUP-A｜代登录 `authenticate` + `check_token`（13 个适配器，最大的重复面）

`adapters/base.py` 提供了 `make_client`（`:11`）与 `get_retry`（`:21`），但**没有** `authenticate` 帮助函数。
13 个适配器各写一份：

```console
$ grep -rn '^async def authenticate' src/seven_deck/adapters/*.py
abs.py:429        calibre.py:54     dockge.py:47     dsm.py:28
emby.py:439       hermes.py:22      kavita.py:31     lucky.py:25
moviepilot.py:29  octop.py:25       qbittorrent.py:226  stirling.py:21  weknora.py:22
```

其中 **9 个**含同一组「连不上 X / 登录返回 HTTP / 响应不是 JSON / 响应里没有令牌」四连文案：

```console
$ grep -l '登录响应里没有令牌' src/seven_deck/adapters/*.py
adapters/abs.py  adapters/emby.py  adapters/hermes.py  adapters/kavita.py
adapters/lucky.py  adapters/moviepilot.py  adapters/octop.py
adapters/stirling.py  adapters/weknora.py
# count = 9；另有 12 处 `raise WriteError(f"... 登录返回 HTTP ...")`
```

片段对照（`hermes.py:22-45` 与 `stirling.py:21-45`，相似度 **0.839**）：

```python
# src/seven_deck/adapters/hermes.py:26-33
    try:
        async with make_client(st) as client:
            resp = await client.post(f"{url}{LOGIN_PATH}", json={"username": username, "password": password})
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Hermes：{type(exc).__name__}: {exc}") from exc
    if resp.status_code in (429, 503):
        raise AuthError("Hermes 限流中（次数过多了），稍后再试")
```

```python
# src/seven_deck/adapters/stirling.py:25-31
    try:
        async with make_client(st) as client:
            resp = await client.post(
                f"{url}{LOGIN_PATH}",
                json={"username": username, "password": password, "mfaCode": ""},
            )
    except Exception as exc:  # noqa: BLE001
        raise WriteError(f"连不上 Stirling PDF：{type(exc).__name__}: {exc}") from exc
```

`check_token` / `check_session` 同理，**13 个**，相似度极高：

| 对照 | 相似度 |
|---|---|
| `hermes.py:48` ↔ `weknora.py:53` | **0.980** |
| `abs.py:460` ↔ `stirling.py:48` | **0.979** |
| `moviepilot.py:62` ↔ `stirling.py:48` | **0.971** |
| `abs.py:460` ↔ `kavita.py:66` | 0.954 |
| `calibre.py:108` ↔ `qbittorrent.py:256`（`check_session`） | **0.936** |

**合并建议**：在 `base.py` 抽 `async def login_and_probe(...)`，把「POST → 状态码分类 → JSON 解析 →
取令牌 → 错误文案」收口；各适配器只留「URL 字段名、请求体形状、令牌在 JSON 的哪个键、check 的探测路径」四个参数。
风险：**高**（13 个外部服务的错误语义不同，`hermes` 的 429/503、`moviepilot` 的 `X-MFA-Required`、
`dockge` 的 socket.io 协议不能硬合并）。见第 4 节 P2。

### DUP-B｜HTTP 客户端构造与超时策略（24 处直连绕开 `make_client`）

```console
$ grep -rn 'httpx.AsyncClient(' src/seven_deck --include=*.py | grep -v 'base.py:18' | wc -l
24
$ grep -rln 'httpx.AsyncClient(' src/seven_deck --include=*.py | grep -v base.py
./adapters/hermes_agents.py  ./adapters/moviepilot_dl.py  ./adapters/octop_chat.py
./family.py  ./inprogress.py  ./llm.py  ./main.py  ./proxy.py  ./summaries.py
```

`base.make_client`（`base.py:11-18`）是唯一统一入口（`verify=st.verify_tls`、`Timeout(8.0, connect=4.0)`、
`follow_redirects=True`），**14** 个适配器在用它。但 9 个模块绕过它各建各的：

| 文件 | 直连处 | 超时 | 是否尊重 `verify_tls` |
|---|---|---|---|
| `adapters/hermes_agents.py` | `:112` | `_TIMEOUT`（`:37` connect 10 / read 300） | ❌ **写死 `verify=False`** |
| `adapters/moviepilot_dl.py` | `:59`, `:75` | `15.0` / `40.0` | ❌ 默认 `True`，不看配置 |
| `adapters/octop_chat.py` | `:55`, `:72` | `10.0` ×2 | ❌ 默认 `True` |
| `family.py` | `:75,112,133,164,176,185` | 20/15/20/15/20/8 各不同 | ❌ |
| `inprogress.py` | `:81,153,195` | 4/1.2/8 | ❌ |
| `llm.py` | `:68,91` | 变量 / `20.0` | ❌ |
| `main.py` | `:245,303,361,414,2165,2928` | 4/1.2/1.2/1.5/2/8 | ❌ |
| `proxy.py` | `:49` | `Timeout(8, connect=4, read=None…)` | ✅ `verify=settings.verify_tls` |
| `summaries.py` | `:176` | `Timeout(TIMEOUT, connect=3.5)` | ✅ `verify=settings.verify_tls` |

只 `proxy.py:50`、`summaries.py:179` 与 `base.py:13` 读了 `verify_tls`。**`hermes_agents.py:112` 的
`verify=False` 是硬编码**：

```python
# src/seven_deck/adapters/hermes_agents.py:112
    async with httpx.AsyncClient(timeout=_TIMEOUT, verify=False) as client:
```

这是重复实现导致**安全口径不一致**的实例（需求 §4 允许作为风险标注，不评估漏洞本身）。

**超时字面量**：`grep -rn 'timeout=' src/seven_deck --include=*.py | wc -l` → **40 处 / 16 文件**
（其中 2 处是 `open_timeout=`）。按 AST 口径（`Call` 的关键字参数名恰为 `timeout`）是 **38 个**，
其中**裸数字字面量只有 12 个**（`ast.Constant` 且值为 int/float）；其余 26 个是
`httpx.Timeout(...)` 全字面量构造、命名常量或变量，去重后共 **27 种**写法。`base.py:14` 的
`Timeout(8.0, connect=4.0)` 名义上是默认，实际只在 14 个适配器里生效。

```console
$ grep -rn 'timeout=' src/seven_deck --include=*.py | wc -l
40
$ grep -rln 'timeout=' src/seven_deck --include=*.py | wc -l
16
# AST 口径：timeout= kwarg 38 个；值为数字常量的 12 个；distinct value forms = 27
```

**合并建议**：给 `make_client` 加参数化超时（已有 `**kwargs` 透传，`weknora.py:276` 就在用
`make_client(st, timeout=httpx.Timeout(25.0, connect=4.0))`），把 24 处直连逐步换成 `make_client`；
`hermes_agents.py` 的 `verify=False` 单独review。风险：**中**（改了会动 9 个模块的外部调用语义）。

### DUP-C｜重试 / 轮询（4 套互不相同的实现）

| 实现 | 位置 | 策略 |
|---|---|---|
| `get_retry` | `base.py:21-31` | 捕获 `ConnectError`/`ConnectTimeout`/`ReadTimeout`，`sleep(0.4)` 后重试一次；**仅 4 个适配器使用**（`abs`、`emby`、`nba`、`qbittorrent`） |
| 巡检内联 | `watcher.py:82-90` | `for attempt in (1, 2)` + `sleep(1.0)`，另写一份 |
| 写后轮询 | `writes.py:26-37` | `while not want(state) and time.time() < deadline: sleep(0.4)` |
| socket.io 轮询 | `dockge.py:69`, `:113` | `for _ in range(2)` 各一处，等 `"431"` 确认包 |

```console
$ grep -l 'get_retry' src/seven_deck/adapters/*.py | wc -l
5            # 含定义处 base.py，即 4 个真实使用者
$ grep -rn 'range(2)\|for attempt in (1, 2)' src/seven_deck --include=*.py
src/seven_deck/adapters/dockge.py:69:            for _ in range(2):
src/seven_deck/adapters/dockge.py:113:            for _ in range(2):
src/seven_deck/watcher.py:82:            for attempt in (1, 2):
```

**合并建议**：`watcher.py:82-90` 可换成 `get_retry` 的等价物（但注意它判定的是 `status_code < 500`，
`get_retry` 只处理连接异常，语义不同，需先确认）。`writes.py` 的轮询与重试**不是同一件事**
（前者等状态收敛，后者对瞬时网络错误重试），不建议合并。风险：**中**。

### DUP-D｜`Set-Cookie` 解析（4 个文件 / 5 处）

```python
# src/seven_deck/adapters/calibre.py:46-51
def _session_cookie(resp) -> str:
    """从 Set-Cookie 里取出 session 的值（Flask 签名 cookie，整段带走）。"""
    for raw in resp.headers.get_list("set-cookie"):
        if raw.startswith(SESSION_COOKIE + "="):
            return raw.split(";", 1)[0].split("=", 1)[1]
    return ""
```

```python
# src/seven_deck/adapters/qbittorrent.py:245-250
    sid = ""
    for raw in resp.headers.get_list("set-cookie"):
        if raw.startswith(SESSION_COOKIE + "="):
            sid = raw.split(";", 1)[0].split("=", 1)[1]
```

这两处几乎逐字相同（同为 `get_list("set-cookie")` + `startswith` + `split`）。另外：

- `main.py:254` 用 `"; ".join(c.split(";")[0] for c in (r1.headers.get_list("set-cookie") or []))`（拼成请求头，**语义不同**）
- `main.py:265-268` 用 `partition("=")` 取 `session`（又一个变体）
- `book_session.py:110-113` 走 `urllib` 的 `e.headers.get_all("Set-Cookie")` + 正则 `session=([^;]+)`（**另一套栈**）

**合并建议**：`calibre.py:46-51` 抽成 `adapters/base.py` 里的 `extract_cookie(resp, name)`，`qbittorrent.py`
与 `main.py:265` 改调它。`book_session.py` 属 urllib 栈，单独处理。风险：**低**（纯函数，可单测）。

### DUP-E｜TTL 缓存（5 套各自实现 + 2 套时间戳变体）

| # | 位置 | 形状 |
|---|---|---|
| 1 | `probe.py:9-10,24-33` | 模块级 `_cache = {"ts": 0.0, "data": {}}` + `PROBE_TTL = 60.0` |
| 2 | `adapters/emby.py:898,905-910,962` | `_PATH_INDEX = {"at": 0.0, ...}` + `ttl: int = 900` 参数 |
| 3 | `adapters/moviepilot_dl.py:29-31,53-69,115,132-133` | `_token_cache: dict[str, tuple[float, str]]` + `_results` + `_RESULT_TTL = 600` |
| 4 | `adapters/octop_chat.py:29,53-65` | `_token = {"value": "", "exp": 0.0}` + `max(60, ttl - 60)` |
| 5 | `main.py:2369,2376-2388` | `_cal_sess_cache: dict[str, tuple[float, bool]]` + 60 秒 + >200 条清空 |
| 变体 a | `snapshot.py:109` + `config.py:47` | `settings.cache_ttl`（`DECK_CACHE_TTL`，默认 600）判 `entry["ts"]` |
| 变体 b | `summaries.py:36-38,249-250` | `TTL = 30*24*3600` / `ERROR_TTL = 3600` 判 `fetched_at` |

3 与 4 是同一件事——**登录令牌缓存**——在同一个 `adapters/` 目录里写了两遍：

```python
# src/seven_deck/adapters/moviepilot_dl.py:52-55
    now = time.time()
    hit = _token_cache.get(uid)
    if hit and hit[0] > now:
        return hit[1]
```

```python
# src/seven_deck/adapters/octop_chat.py:52-55
    now = time.time()
    if _token["value"] and float(_token["exp"]) > now:
        return str(_token["value"])
```

**合并建议**：抽一个小 `TTLCache`（`get(key)` / `set(key, value, ttl)`），至少把 3、4、5 与 1 收口。
`snapshot.py` 的 `settings.cache_ttl` 语义是「简报快照刷新间隔」，**不建议**塞进同一个类。风险：**中**
（缓存语义一旦改错，表现为「数据不刷新」而不是报错，测试不一定抓得住）。

### DUP-F｜JSON 原子落盘（9 个 `_save` + 2 个同款，11 处）

```console
$ grep -rn '^def _save\|^def _save_tokens\|^def _write_json' src/seven_deck --include=*.py
annotations.py:49  bookmarks.py:49  chatlog.py:36  favorites.py:34  publish_tokens.py:45
reminders.py:44    summaries.py:65  users.py:220     users.py:486   vault.py:77  watcher.py:56
$ grep -rn '^def _load\|^def _read_json' src/seven_deck --include=*.py
annotations.py:39 bookmarks.py:39 chatlog.py:28 favorites.py:23 publish_tokens.py:32
reminders.py:33   summaries.py:55 users.py:207  users.py:475  vault.py:67  watcher.py:50
```

相似度（`/tmp/sim.py`）：

| 对照 | 相似度 |
|---|---|
| `bookmarks.py:49` ↔ `summaries.py:65` | **1.000** |
| `annotations.py:49` ↔ `summaries.py:65` | **0.973** |
| `annotations.py:49` ↔ `bookmarks.py:49` | **0.973** |
| `favorites.py:34` ↔ `publish_tokens.py:45` | 0.941 |
| `bookmarks.py:39` ↔ `summaries.py:55`（`_load`） | 0.979 |
| `annotations.py:39` ↔ `bookmarks.py:39`（`_load`） | 0.978 |

片段（两份 1.000 相似的）：

```python
# src/seven_deck/bookmarks.py:49-57
def _save(data: dict[str, Any]) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_FILE)
    try:
        os.chmod(_FILE, 0o600)
    except OSError:  # noqa: BLE001 - 某些挂载点改不了就别挡道
        pass
```

```python
# src/seven_deck/summaries.py:65-73 —— 与上面逐字相同（difflib = 1.000）
def _save(data: dict[str, Any]) -> None:
    _FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = _FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_FILE)
```

**注意：同构 ≠ 可无脑合并**（`design.md` R6）。差异清单：

| 文件 | 差异 | 行为等价？ |
|---|---|---|
| `favorites.py:39` | `os.replace(tmp, p)` 而非 `Path.replace` | 等价（`Path.replace` 内部就是 `os.replace`） |
| `chatlog.py:37` | `with_suffix(".json.tmp")`，**不建父目录** | 不等价：父目录不存在时会抛异常 |
| `watcher.py:58` | `with_suffix(path.suffix + ".tmp")`，**不 chmod** | 不等价：少一道权限收紧 |
| `publish_tokens.py:49` | `indent=2`，**不 chmod** | 落盘格式不同（2 空格 vs 1 空格） |
| `users.py:486` | `_save_tokens`，不 chmod | 令牌文件**没**收紧到 0600 |
| `reminders.py:48` | 写 `{"reminders": rows}`，外面又包一层 | 结构不同 |
| `resumes.py:41`、`plays.py:71` | 非原子 `write_text` / JSONL | 不是同一模式 |

`chmod(0o600)` 另重复 4 处：`annotations.py:55`、`bookmarks.py:55`、`summaries.py:71`、`vault.py:53`
（后者包成 `_harden()`，`vault.py:50-56`）。

`_path()` 重复 6 处：`chatlog.py:24`、`favorites.py:19`、`plays.py:24`、`publish_tokens.py:28`、
`reminders.py:29`、`resumes.py:24`——都是 `return data_dir() / "xxx.json"` 的一行包装。

**合并建议**：见第 4 节 P1。风险：**中高**（持久化层，`users.py:486` 少 chmod 这一条已是现存的**口径不一致**，
合并时会顺带改变 `tokens.json` 的权限——这是行为变更，需要单独决策记录）。

### DUP-G｜存活判定 `status_code < 500`

| 位置 | 代码 |
|---|---|
| `probe.py:17` | `return resp.status_code < 500` |
| `watcher.py:85` | `return resp.status_code < 500` |
| `bindcheck.py:53-55` | `return r.status < 500` / `return e.code < 500`（urllib，`r.status` 不是 `status_code`） |

三处语义相同、写法两套（httpx vs urllib）。**合并建议**：`probe`/`watcher` 可共用一个 `is_alive(resp)`；
`bindcheck` 属另一栈。风险：**低**。

### DUP-H｜错误分类与异常文案

`base.py` 定义了 `SearchError:34`、`AuthError:43`、`WriteError:51` 三个语义明确的异常；但各模块又各自起了
6 个新异常：`AgentError`（`hermes_agents.py:40`）、`OctopError`（`octop_chat.py:34`）、`AnnotationError`
（`annotations.py:33`，继承 `ValueError`）、`BookmarkError`（`bookmarks.py:33`，继承 `ValueError`）、
`LLMError`（`llm.py:27`）、`VaultError`（`vault.py:46`）。

其中 `AgentError` 与 `OctopError` 的职责完全重叠（都是「远端 agent 协议失败」），且都在
`adapters/` 下：

```python
# src/seven_deck/adapters/hermes_agents.py:40
class AgentError(RuntimeError):
# src/seven_deck/adapters/octop_chat.py:34
class OctopError(RuntimeError):
```

**合并建议**：两者可统一成 `base.py` 的一个 `AgentError`。风险：**低**（纯异常类型，改调用方即可）。
`AnnotationError`/`BookmarkError` 继承 `ValueError` 是**有意的**（校验错误 vs 远端错误），不建议合并。

### DUP-I｜第二套 HTTP 栈：`urllib`

`bindcheck.py` 与 `book_session.py` 完全不走 `httpx`/`make_client`：

```console
$ grep -rn 'urllib' src/seven_deck --include=*.py | head
src/seven_deck/bindcheck.py:15:    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
src/seven_deck/book_session.py:23:CW_BASE = "http://192.168.31.231:8083"
```

`bindcheck.py` 里 **3 处**硬编码内网 IP：

```console
$ grep -n '192\.168\.31\.231' src/seven_deck/bindcheck.py
32:    url = "http://192.168.31.231:8396/Users/AuthenticateByName"
43:        "http://192.168.31.231:13378/login",
52:        with urllib.request.urlopen(f"http://192.168.31.231:{port}/", timeout=TIMEOUT) as r:
```

`book_session.py:23` 又一处（`CW_BASE`），且**不支持环境变量覆盖**。这两处与 `config.settings`
的 `*_URL` 体系是两套地址来源，NAS 换 IP 时要改代码。

**合并建议**：`bindcheck` 是「绑定校验」工具，可以改成读 `settings`；但它是 `urllib` 同步栈，与
`make_client` 的异步栈不同，**不建议**强行合并。风险：**中**（改地址来源会改变运行期行为）。

### DUP-J｜内网地址兜底 `READER_URL`（3 个文件共 6 处，逐字重复）

```console
$ grep -rn 'READER_URL' src/seven_deck --include=*.py
src/seven_deck/family.py:55:    return (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/")
src/seven_deck/inprogress.py:151:    base = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/")
src/seven_deck/main.py:300:                _u = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
src/seven_deck/main.py:358:                url = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
src/seven_deck/main.py:412:        url = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
src/seven_deck/main.py:2163:        url = (os.environ.get("READER_URL") or "http://192.168.31.231:3310").rstrip("/") + "/reader/api/home"
```

**合并建议**：`config.py` 加 `reader_url` 字段（`_url("READER_URL") or "http://192.168.31.231:3310"`），
6 处改读 `settings.reader_url`。风险：**低**（取值逻辑不变，只是收口）。注意 `config.py:36` 的注释说
`*_URL` 应当指向内网——这个兜底是**地址策略的最后一块飞地**（`decisions/0082`）。

### DUP-K｜配置重复赋值（手滑级）

```python
# src/seven_deck/config.py:82
        self.octop_url = _url("OCTOP_URL")           # Octop
# src/seven_deck/config.py:94
        self.octop_url = _url("OCTOP_URL")
```

同一次 `__init__` 里对同一字段赋值两次，值相同（都读 `OCTOP_URL`），后者覆盖前者。**不是死代码，是噪音**；
删任一行都对行为无影响。风险：**低**。

### DUP-L｜`_settings()` 逐字相同

```console
$ diff <(sed -n '95,98p' src/seven_deck/adapters/abs.py) <(sed -n '14,17p' src/seven_deck/adapters/emby.py)
# 无输出（完全相同）
```

两份都是延迟导入 `settings` 以避免循环依赖。相似度 **1.000**。可提到 `base.py`。风险：**低**。

### DUP-M｜`sso.APPS` 摊平逻辑重复（2 处）

`sso.public_view`（`sso.py:362-367`）与 `/api/sso-apps` 的处理函数（`main.py:2285-2292`）各写一遍：

```python
# src/seven_deck/sso.py:362-367
def public_view() -> list[dict[str, Any]]:
    return [
        {"key": a.key, "label": a.label, "host": a.host, "kind": a.kind}
        for a in APPS
    ]
```

```python
# src/seven_deck/main.py:2285-2292
        for a in sso.APPS:
            apps.append({
                "key": a.key,
                "label": a.label,
                "host": a.host,
                "kind": a.kind,
                "prefix": a.then_prefix,
                "default_then": a.default_then,
            })
```

两者字段不完全相同：`main.py` 多 `prefix`/`default_then`。`sso.public_view` 零调用，`main.py` 是实际在用的那份。

**合并建议**：**二选一，不要两份都留**——(a) 让 `main.py` 调 `sso.public_view()` 再补两个字段；
或 (b) 直接删 `public_view`、保留 `main.py` 现状。风险：**中**（`/api/sso-apps` 的响应形状是页面契约，
改错会让登录门/服务卡失效，改动时需补接口测试）。见第 4 节 P3、第 9 节决策 6。

---

## 4) 合并与删除建议

> **本期不执行任何一条。** 排序依据：先做「纯机械、可单测、影响面在持久化」的，再做「动外部调用语义」的。
> 每项都写清「为什么现在不做」——不是没价值，而是需要独立的实现节点 + review。

| 优先级 | 改什么 | 影响面 | 风险等级 | 建议动作 | 为什么现在不做 |
|---|---|---|---|---|---|
| **P1** | JSON 原子落盘收口（DUP-F）：抽 `storage.atomic_write_json(path, data, *, indent=1, mode=0o600)` + `read_json(path, default)` | `annotations`、`bookmarks`、`chatlog`、`favorites`、`publish_tokens`、`reminders`、`summaries`、`users`(×2)、`vault`、`watcher` 共 11 处 | **中高** | 先抽函数 + 补单测，再逐文件替换；**一次只换一个模块**，每换一个跑全量 | 持久化层，且**已知口径不一致**：`users.py:486`（`tokens.json`）与 `watcher.py:58` 少 `chmod(0o600)`、`publish_tokens.py:49` 用 `indent=2`、`chatlog.py:37` 不建父目录。合并会**改变落盘行为**，按 `AGENTS.md` 需要一条 `spec/decisions/` 记录，不是纯重构 |
| **P2** | 在 `base.py` 抽代登录模板（DUP-A），保留各家的状态码特例 | 13 个适配器 | **高** | 只抽「POST → 异常包裹 → `.json()` → 取令牌」的骨架，`hermes` 的 429/503、`moviepilot` 的 `X-MFA-Required`、`dockge` 的 socket.io 全留原样 | 动的是 13 个**外部服务**的登录语义；`design.md` R7 明确「建议不是施工令」。且 `check_token` 的 10 个实现有 `sso.APPS` 字符串耦合（D1），改签名会同时破 `vault.py:357` 与 `tests/test_sso.py`；**`stirling`、`moviepilot` 的 `check_token` 测试引用为 0（无测试兜底），`kavita` 无 `sso.APPS` 条目**——合并前必须为这三家补测试 |
| **P2** | 24 处直连 `httpx.AsyncClient(` 换 `make_client`（DUP-B） | 9 个模块 | **中** | 从 `moviepilot_dl.py:59,75`、`octop_chat.py:55,72` 这种「只差超时」的开始；`family`/`inprogress`/`main` 的短超时是**刻意的**（1.2s/1.5s），不要统一成 8s | 超时值是**产品决策**（首页不能等 8 秒），统一会改延迟表现；`hermes_agents.py:112` 的 `verify=False` 要单独确认是否有自签证书的正当理由 |
| **P2** | TTL 缓存抽 `TTLCache`（DUP-E 的 1/3/4/5） | `probe`、`emby`、`moviepilot_dl`、`octop_chat`、`main` | **中** | 先抽类 + 单测，再替换；`snapshot.py`/`summaries.py` 的两套「时间戳」**不进**同一个类 | 缓存失效的错误表现是「数据不刷新」而非报错，现有测试覆盖不到；`octop_chat` 的 `exp` 带 `ttl-60` 提前量，语义与 `moviepilot_dl` 的绝对 `+1800` 不同 |
| **P3** | `READER_URL` 兜底收口到 `config.settings`（DUP-J） | 3 文件 6 处 | **低** | `config.py` 加 `reader_url`，6 处改读 | 纯机械且有测试覆盖（`tests/test_inprogress.py`），适合作为**第一个**落地项；本报告不代做 |
| **P3** | `Set-Cookie` 解析抽 `extract_cookie`（DUP-D） | `calibre`、`qbittorrent`、`main` | **低** | 抽纯函数 + 单测 | 同上，可安全做；`book_session.py` 的 urllib 版不并 |
| **P3** | `AgentError` / `OctopError` 统一（DUP-H） | 2 个文件 | **低** | 统一到 `base.py` | 纯类型，但会动 `ask.py`/`main.py` 的 `except` 分支，需一次改全 |
| **P3** | `config.py:82` 与 `:94` 的 `octop_url` 重复赋值（DUP-K） | 1 行 | **低** | 删一行（值相同） | 顺手改一行也是「未授权的重构」；留给下一次真正改 `config.py` 的人 |
| **P3** | `_settings()` 提到 `base.py`（DUP-L） | `abs`、`emby` | **低** | 提到 `base.py` | 同上 |
| **P3** | `sso.APPS` 摊平逻辑二选一（DUP-M）：删 `sso.public_view`，或让 `main.py` 调它 | 2 个文件 | **中** | 先补 `/api/sso-apps` 接口测试，再二选一；**不能两份都留** | 响应形状是页面契约（多/少 `prefix`、`default_then` 都会影响服务卡与登录门），改错会 500 或让前端少字段 |
| **P4** | 删 `_reply_resume`（`ask.py:491`）、`_save_user_links`（`users.py:139`） | 2 个函数 | **低** | 可直接删 | 决策级别 `review`，**本期不删**；且需先确认没有任何外部脚本 import（本仓库不可见） |
| **P4** | `data_file`（`users.py:463`） | 1 个函数 | **中** | **建议保留** | 公开名（无 `_` 前缀），可能被 NAS 上的脚本当工具函数用；「本仓库没引用」≠「没人用」 |
| **P4** | `favorites.has`（`favorites.py:46`）/ `sso.public_view`（`sso.py:362`） | 2 个函数 | 低 / **中** | `favorites.has` 可删（删前按 `data_file` 同口径确认仓库外调用）；`sso.public_view` 与 `main.py` 二选一（DUP-M），**至少留一份** | 两者都是公开名；`public_view` 涉及 `/api/sso-apps` 的响应形状，不是纯删除 |
| **P4** | `adapters/kavita.py`（76 行，唯一确认死模块） | 1 个文件 | **低（确认死）** | **建议保留，标「确认死但暂不删」** | `0064:82-84` 写了「如要复活」的步骤，数据也原样保留；留作回滚备份的成本是 76 行，删错的成本是重新写一遍。见第 9 节待人工决策 |

**措辞声明**：以上全部是「建议」。本报告不提供、也不授权任何可直接执行的删除命令——
不写 shell 删除、不写版本控制删除、不写语言内建的删除语句。要清理请另开实现节点逐项 review。

### 禁改清单（看着像死代码，实际碰不得）

1. `__main__.py`、`mcp_server.py`（入口，D5）
2. `main.py`（112 处 `@app.*` 路由，D4）
3. `mcp_tools.py` 的 26 个 `@server.tool` 与 `tool_*`（D3）
4. 7 个靠 `sso.APPS` 字符串活着的适配器：`dsm`、`stirling`、`lucky`、`dockge`、`octop`、`hermes`、`moviepilot`（D1）
5. 9 个 `check_token` 与 3 个 `check_session`（`sso.APPS` 的 `check=` 字段，D1；`kavita.check_token` 无条目）
6. 第 2.3 节的 9 个「有引用但零调用点」符号
7. `adapters/__init__.py`（空文件，删了包结构就缺一层）

---

## 疑似死代码但可能被动态引用

逐条对应 `requirement.md` §6 的 D1–D7：排除了什么、依据是什么。

### D1 · `sso.resolve()` 按 `"模块:函数"` 反射导入

- **机制**：`sso.py:336-344`，`importlib.import_module(f".adapters.{mod_name}", package=__package__)` + `getattr(mod, fn_name)`。
- **字符串引用**：`sso.py:220,227,234,241,249,256,263,269,276,283,291,298,305,312`（14 个 `AppSpec`，`grep -c 'auth="' sso.py` → `14`）。
- **排除了什么**：把「静态零 importer」直接当死代码。**实际 8 个适配器里有 7 个靠这行字符串活着**。
- **依据**：`main.py:702,2211`、`vault.py:350,357-358` 四处 `sso.resolve(...)` 调用点（上面已贴命令输出）。
- **结论**：`dsm`、`stirling`、`lucky`、`dockge`、`octop`、`hermes`、`moviepilot` **禁止删**；`kavita` 不在此列（`sso.APPS` 无条目）。

### D2 · `vault._seed_with_password()` 按服务名反射导入

- **机制**：`vault.py:283,289`，`import_module(f".adapters.{svc}", package=__package__)`，`svc` 来自调用方的字面量。
- **排除了什么**：`vault.py:264 seed_calibre` / `:273 seed_moviepilot` 看似零调用，实际由 `main.py:179` 的启动播种循环以函数对象消费。
- **依据**：
  ```console
  $ sed -n '278,290p' src/seven_deck/vault.py
      from importlib import import_module
      from . import users as users_mod
      ...
      mod = import_module(f".adapters.{svc}", package=__package__)
      svc_auth = mod.authenticate
  ```
- **结论**：`adapters/calibre.py`、`adapters/moviepilot.py` 的 `authenticate` **禁止删**；这个反射路径在启动时执行，删了是**静默失败**（`main.py:182-184` 把异常吞成 warning）。

### D3 · MCP 工具装饰器注册

- **机制**：`mcp_tools.py:469` `build_mcp_server()` 内的 26 个 `@server.tool(...)`。
- **排除了什么**：`tool_*` 系列（`mcp_tools.py:87-441`，28 个公开符号）里，部分只由协议注册消费，纯文本 grep 看不到调用者。
- **依据**：`grep -c '@server.tool' src/seven_deck/mcp_tools.py` → `26`；部分 `tool_*` 还被 `ask.py:943,1086,1231,1286` 直接调用。
- **结论**：`tool_*` 一个都不能按「零调用」删。

### D4 · FastAPI 路由装饰器注册

- **机制**：`main.py` 的 `@app.*`。
- **排除了什么**：路由处理函数（如 `_calibre_ok` 之外的 `api_*`）看起来没有调用者。
- **依据**：`grep -c '@app\.' src/seven_deck/main.py` → `112`。
- **结论**：`main.py` 禁止按「零引用符号」处理。

### D5 · 入口模块

- **机制**：`python -m seven_deck` / 容器 command。
- **排除了什么**：`__main__.py`、`mcp_server.py` 的「零 importer」。
- **依据**：`__main__.py:1-15` 调 `cli.main()`；`cli.py` 只被 `__main__.py` import（`src=1`）。`AGENTS.md:154` 明确 `uv run python -m seven_deck.mcp_server`。
- **结论**：两个入口模块禁止删。

### D6 · 仅 `tests/` 引用

- **机制**：`dockge`、`hermes`、`lucky`、`moviepilot`、`octop` 被 `tests/test_sso_apps.py:92,107,128,157,220` 与 `tests/test_moviepilot.py:14,116,140` 直接 import。
- **排除了什么**：把这些适配器标成「零引用」。
- **依据**：见第 1 节表格「tests importer」列。
- **结论**：标「测试引用 + 字符串反射」，**不叫死代码**；但它们同时也是 D1 的线上入口，删了测试先红。
  注意 `tests importer = 1` 只说明**模块**被测试导入，不等于 `check_token` 有覆盖：`moviepilot` 的
  `check_token` 测试引用是 0，`stirling` 整个模块一条测试都没有（见 2.2.1）。

### D7 · 前端/配置里的字符串

- **机制**：`web/*.html`、`services.yaml`、`infra/web-front/`。
- **排除了什么**：把「配置文件里出现的服务名」当成 Python 符号引用，或反过来。
- **依据**：
  ```console
  $ grep -n 'stirling\|octop\|hermes\|dockge' services.yaml
  156:- id: octop
  173:- id: hermes
  199:- id: stirling
  262:- id: dockge
  $ grep -rn 'kavita' web/*.html     # 无输出
  ```
- **结论**：`services.yaml` 的 `id` 与 `adapters/` 文件名**部分对应**（`stirling` 靠它多一层活着的证据）；
  但 `web/` 里没有 `kavita` 残留，这加强了 `adapters/kavita.py` 是死代码的判断。**服务 id ≠ Python 符号**，
  两套检索口径不能混用。

---

## 附录：61 个源文件逐文件矩阵

> `src importer` / `tests importer` 是**去重后的模块数**（不是边数）：`anthropic` 风格的计数会让
> `base.py` 从 25 个 importer 膨胀成 68 条边。`公开符号` 是顶层 `def`/`async def`/`class` 且名不以 `_` 开头。
> `重复实现命中` 对应第 3 节的 DUP-A…M。

| # | 文件 | 模块 | src importer | tests importer | 公开符号 | 零引用符号 | 仅测试/字符串引用 | 重复实现命中 | 结论 |
|---|---|---|---|---|---|---|---|---|---|
| 1 | `__init__.py` | `seven_deck` | 53 | 38 | 0 | — | — | — | in use (package init) |
| 2 | `__main__.py` | `seven_deck.__main__` | 0 | 0 | 0 | — | — | — | entry (D5) — never remove |
| 3 | `adapters/__init__.py` | `seven_deck.adapters` | 29 | 21 | 0 | — | — | — | in use (package init, empty) |
| 4 | `adapters/abs.py` | `seven_deck.adapters.abs` | 7 | 4 | 8 | — | `check_token:460` | A auth/check_token; B make_client | in use |
| 5 | `adapters/base.py` | `seven_deck.adapters.base` | 25 | 7 | 6 | — | — | canonical make_client/get_retry | in use |
| 6 | `adapters/calibre.py` | `seven_deck.adapters.calibre` | 5 | 3 | 3 | — | — | A authenticate; D Set-Cookie | in use |
| 7 | `adapters/dockge.py` | `seven_deck.adapters.dockge` | 0 | 1 | 3 | — | `check_token:99` | A authenticate; C range(2) poll | alive by string (D1) + tests (D6) |
| 8 | `adapters/dsm.py` | `seven_deck.adapters.dsm` | 0 | 0 | 2 | — | — | A authenticate | alive by string (D1) |
| 9 | `adapters/emby.py` | `seven_deck.adapters.emby` | 10 | 7 | 17 | — | `check_token:474` | A auth/check_token; E TTL index | in use |
| 10 | `adapters/hermes.py` | `seven_deck.adapters.hermes` | 0 | 1 | 2 | — | `check_token:48` | A authenticate/check_token | alive by string (D1) + tests (D6) |
| 11 | `adapters/hermes_agents.py` | `seven_deck.adapters.hermes_agents` | 2 | 3 | 7 | — | `describe:72` | B raw httpx + verify=False; H AgentError | in use |
| 12 | `adapters/kavita.py` | `seven_deck.adapters.kavita` | 0 | 0 | 2 | — | `check_token:66`（0 测试，随死模块） | A authenticate/check_token | **confirmed dead** (zero ref anywhere) |
| 13 | `adapters/lucky.py` | `seven_deck.adapters.lucky` | 0 | 1 | 2 | — | `check_token:56` | A authenticate/check_token | alive by string (D1) + tests (D6) |
| 14 | `adapters/moviepilot.py` | `seven_deck.adapters.moviepilot` | 0 | 1 | 2 | — | `check_token:62`（仅字符串，**0 测试**） | A authenticate/check_token | alive by string (D1) + tests (D6) |
| 15 | `adapters/moviepilot_dl.py` | `seven_deck.adapters.moviepilot_dl` | 1 | 1 | 2 | — | — | B raw httpx; E token/TTL cache | in use |
| 16 | `adapters/nba.py` | `seven_deck.adapters.nba` | 1 | 2 | 3 | — | — | — | in use |
| 17 | `adapters/octop.py` | `seven_deck.adapters.octop` | 0 | 1 | 2 | — | `check_token:59` | A authenticate/check_token | alive by string (D1) + tests (D6) |
| 18 | `adapters/octop_chat.py` | `seven_deck.adapters.octop_chat` | 2 | 2 | 5 | — | — | B raw httpx; E token cache; H OctopError | in use |
| 19 | `adapters/qbittorrent.py` | `seven_deck.adapters.qbittorrent` | 5 | 3 | 5 | — | — | D Set-Cookie; F JSON | in use |
| 20 | `adapters/stirling.py` | `seven_deck.adapters.stirling` | 0 | 0 | 2 | — | `check_token:48`（仅字符串，**0 测试**） | A authenticate/check_token | alive by string (D1) + services.yaml |
| 21 | `adapters/weknora.py` | `seven_deck.adapters.weknora` | 2 | 2 | 15 | — | `check_token:53` | A authenticate/check_token | in use |
| 22 | `annotations.py` | `seven_deck.annotations` | 1 | 1 | 4 | — | `stats:127` | F JSON save/load + chmod; H AnnotationError | in use |
| 23 | `ask.py` | `seven_deck.ask` | 1 | 9 | 5 | `_reply_resume` | — | — | in use |
| 24 | `audit.py` | `seven_deck.audit` | 20 | 1 | 3 | — | — | — | in use |
| 25 | `bindcheck.py` | `seven_deck.bindcheck` | 1 | 0 | 1 | — | — | I urllib + hardcoded IP; G <500 | in use |
| 26 | `book_session.py` | `seven_deck.book_session` | 1 | 0 | 0 | — | — | D Set-Cookie; I urllib + hardcoded IP | in use |
| 27 | `bookmarks.py` | `seven_deck.bookmarks` | 3 | 2 | 9 | — | — | F JSON save/load + chmod; H BookmarkError | in use |
| 28 | `brief.py` | `seven_deck.brief` | 1 | 1 | 2 | — | — | — | in use |
| 29 | `chatlog.py` | `seven_deck.chatlog` | 1 | 1 | 3 | — | — | F JSON save/load; _path | in use |
| 30 | `cli.py` | `seven_deck.cli` | 1 | 0 | 1 | — | — | — | in use |
| 31 | `config.py` | `seven_deck.config` | 26 | 13 | 2 | — | — | K octop_url x2 | in use |
| 32 | `family.py` | `seven_deck.family` | 1 | 0 | 3 | — | — | B raw httpx; J READER_URL fallback | in use |
| 33 | `favorites.py` | `seven_deck.favorites` | 1 | 0 | 3 | `has` | — | F JSON save/load; _path | in use |
| 34 | `handoff.py` | `seven_deck.handoff` | 1 | 2 | 3 | — | — | — | in use |
| 35 | `inprogress.py` | `seven_deck.inprogress` | 1 | 2 | 2 | — | — | B raw httpx; J READER_URL fallback | in use |
| 36 | `library.py` | `seven_deck.library` | 1 | 1 | 3 | — | — | — | in use |
| 37 | `llm.py` | `seven_deck.llm` | 2 | 0 | 5 | — | — | B raw httpx; H LLMError | in use |
| 38 | `main.py` | `seven_deck.main` | 1 | 23 | 2 | — | — | B raw httpx; D cookie; E TTL; J READER_URL x4; M APPS flatten | in use (ASGI app, D4) |
| 39 | `mcp_http.py` | `seven_deck.mcp_http` | 1 | 0 | 1 | — | — | — | in use |
| 40 | `mcp_server.py` | `seven_deck.mcp_server` | 0 | 0 | 1 | — | — | — | entry (D5) — never remove |
| 41 | `mcp_tools.py` | `seven_deck.mcp_tools` | 3 | 6 | 28 | — | — | — | in use |
| 42 | `models.py` | `seven_deck.models` | 10 | 6 | 5 | — | — | — | in use |
| 43 | `music_playlists.py` | `seven_deck.music_playlists` | 1 | 0 | 3 | — | — | — | in use |
| 44 | `pages.py` | `seven_deck.pages` | 2 | 2 | 10 | — | — | — | in use |
| 45 | `player.py` | `seven_deck.player` | 1 | 1 | 7 | — | — | — | in use |
| 46 | `plays.py` | `seven_deck.plays` | 1 | 1 | 2 | — | — | F _path; JSONL writer | in use |
| 47 | `probe.py` | `seven_deck.probe` | 3 | 0 | 1 | — | — | E TTL cache; G <500 | in use |
| 48 | `proxy.py` | `seven_deck.proxy` | 1 | 1 | 5 | — | — | B raw httpx (honours verify_tls) | in use |
| 49 | `publish_tokens.py` | `seven_deck.publish_tokens` | 1 | 1 | 4 | — | — | F JSON save/load; _path | in use |
| 50 | `registry.py` | `seven_deck.registry` | 8 | 3 | 3 | — | — | — | in use |
| 51 | `reminders.py` | `seven_deck.reminders` | 3 | 1 | 6 | — | — | F JSON save/load; _path | in use |
| 52 | `resumes.py` | `seven_deck.resumes` | 2 | 1 | 3 | — | — | F _path; JSON write | in use |
| 53 | `search.py` | `seven_deck.search` | 2 | 2 | 2 | — | — | — | in use |
| 54 | `snapshot.py` | `seven_deck.snapshot` | 4 | 2 | 5 | — | — | E TTL variant (cache_ttl) | in use |
| 55 | `sso.py` | `seven_deck.sso` | 3 | 2 | 6 | `public_view` | — | M APPS flatten (public_view) | in use |
| 56 | `stacks.py` | `seven_deck.stacks` | 2 | 1 | 4 | — | — | — | in use |
| 57 | `summaries.py` | `seven_deck.summaries` | 2 | 1 | 3 | — | — | F JSON save/load + chmod; H own TTL | in use |
| 58 | `users.py` | `seven_deck.users` | 8 | 17 | 35 | `_save_user_links`, **`data_file`** | — | F JSON save/load x2 | in use |
| 59 | `vault.py` | `seven_deck.vault` | 7 | 6 | 13 | — | — | F JSON save/load; chmod(_harden); H VaultError | in use |
| 60 | `watcher.py` | `seven_deck.watcher` | 1 | 2 | 10 | — | — | C retry; F _write_json; G <500 | in use |
| 61 | `writes.py` | `seven_deck.writes` | 2 | 2 | 4 | — | — | C poll | in use |

**矩阵自检**：表格 61 行（`#` 1–61），与 `find src/seven_deck -name '*.py' | wc -l` = `61` 相等。

---

## 复现命令

以下命令在仓库根目录 `seven-deck/` 执行，Python 用 `3.12.16`。脚本本身放 `/tmp`（不提交）。

### A1 · 报告存在

```console
$ test -f spec/recon/dead-code-duplication-audit.md && echo OK
OK
```

### A2 · 范围与矩阵

```console
$ find src/seven_deck -name '*.py' | wc -l
61
$ find . -name '._*' -not -path './.git/*' | wc -l
0
# 附录行数要限定在附录区间内数，否则正文里的编号表格会被算进来
$ sed -n '/^## 附录：61 个源文件逐文件矩阵/,/^## 复现命令/p' \
    spec/recon/dead-code-duplication-audit.md | grep -c '^| [0-9]'
61
```

### A3 · 8 个规定章节

`grep -c '^## '` 会得到 **10**（8 个规定章节 + 本文档额外增加的「待人工决策」「未验证项汇总」2 节），
所以检查要**逐条比对标题**，不能只数个数：

```console
$ R=spec/recon/dead-code-duplication-audit.md; ok=0
$ for h in '## 方法与检索范围' '## 1) 未被 import 的模块' \
    '## 2) 定义但从未被调用的公开符号' '## 3) 重复实现' '## 4) 合并与删除建议' \
    '## 疑似死代码但可能被动态引用' '## 附录：61 个源文件逐文件矩阵' '## 复现命令'; do
    grep -qxF "$h" "$R" && ok=$((ok+1)) || echo "MISSING: $h"
  done
$ echo "required headings present: $ok/8"
required headings present: 8/8
```

### A4 · 模块导入图（核心命令，**必须走 AST**）

```bash
/app/python/bin/python3.12 - <<'PY'
import ast, os
SRC = "src/seven_deck"
mods = {}
for d, _, fs in os.walk(SRC):
    for f in fs:
        if f.endswith(".py"):
            p = os.path.join(d, f)
            rel = os.path.relpath(p, "src")[:-3].replace(os.sep, ".")
            mods[rel[:-9] if rel.endswith(".__init__") else rel] = p
edges = []
for mod, p in mods.items():
    pkg = mod if p.endswith("__init__.py") else mod.rsplit(".", 1)[0]
    tree = ast.parse(open(p, encoding="utf-8").read())
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            base = n.module or ""
            if n.level:                       # 关键 1：relative import
                up = n.level - 1
                parts = pkg.split(".")[:-up] if up else pkg.split(".")
                base = ".".join(parts + ([base] if base else []))
            for a in n.names:                 # 关键 2：`from . import x`
                edges.append(base + "." + a.name if base else a.name)
        elif isinstance(n, ast.Import):
            edges += [a.name for a in n.names]
targets = set()
for t in edges:
    parts = t.split(".")
    for i in range(len(parts), 0, -1):
        cand = ".".join(parts[:i])
        if cand in mods:
            targets.add(cand)
            # 关键 3：导入子模块会执行每一层父包的 __init__
            sub = cand
            while "." in sub:
                sub = sub.rsplit(".", 1)[0]
                if sub in mods:
                    targets.add(sub)
            break
zero = sorted(m for m in mods if m not in targets)
print(len(mods), "modules;", len(zero), "zero src importer")
for m in zero:
    print(" ", m)
PY
```

预期输出（本次实测）：

```text
61 modules; 10 zero src importer
  seven_deck.__main__
  seven_deck.adapters.dockge
  seven_deck.adapters.dsm
  seven_deck.adapters.hermes
  seven_deck.adapters.kavita
  seven_deck.adapters.lucky
  seven_deck.adapters.moviepilot
  seven_deck.adapters.octop
  seven_deck.adapters.stirling
  seven_deck.mcp_server
```

### A5 · 符号引用图（模块限定 + `sso.APPS` 字符串引用）

裸名匹配会让「同名不同模块」互相遮挡（`favorites.has` 被 `vault.has` 盖住、`sso.public_view` 被
`users.public_view` 盖住）。因此本脚本：**(a)** 把 `模块.符号` 按 import alias 解析回定义模块；
**(b)** 把 `sso.APPS` 里 `auth="模块:函数"` / `check="模块:函数"` 的字符串也算作引用；
**(c)** 只对无法确定归属的 `.属性` 回退到裸名匹配（如 `vault.py:290` 的动态 `mod.authenticate`）。

```bash
/app/python/bin/python3.12 - <<'PY'
import ast, os, re
SRC = "src/seven_deck"
def files(b):
    return [os.path.join(d, f) for d, _, fs in os.walk(b) for f in fs if f.endswith(".py")]
def modname(p):
    rel = os.path.relpath(p, "src")[:-3].replace(os.sep, ".")
    return rel[:-9] if rel.endswith(".__init__") else rel
mods = {modname(p): p for p in files(SRC)}
defs = []
for p in files(SRC):
    for n in ast.parse(open(p, encoding="utf-8").read()).body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defs.append((p, n.lineno, n.name, modname(p)))
defnames = {(m, n) for _, _, n, m in defs}
modq, importref, localref, dyn = {}, {}, {}, {}
def add(d, k, p, ln):
    d.setdefault(k, []).append((p, ln))
for p in files(SRC) + files("tests"):
    tree = ast.parse(open(p, encoding="utf-8").read())
    m = modname(p) if p.startswith(SRC) else None
    aliases = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            base = n.module or ""
            pkg = m if m and os.path.basename(p) == "__init__.py" else (m.rsplit(".", 1)[0] if m else "")
            if n.level:
                up = n.level - 1
                parts = pkg.split(".")[:-up] if up else pkg.split(".")
                base = ".".join(parts + ([base] if base else []))
            for a in n.names:
                if a.name == "*":
                    continue
                cand = f"{base}.{a.name}" if base else a.name
                if cand in mods:
                    aliases.setdefault(a.asname or a.name, set()).add(cand)
                elif (base, a.name) in defnames:
                    add(importref, (base, a.name), p, n.lineno)
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.asname:
                    aliases.setdefault(a.asname, set()).add(a.name)
    for n in ast.walk(tree):
        if isinstance(n, ast.Name):
            if m:
                add(localref, (m, n.id), p, n.lineno)
        elif isinstance(n, ast.Attribute):
            cur, attrs = n, []
            while isinstance(cur, ast.Attribute):
                attrs.append(cur.attr)
                cur = cur.value
            root = getattr(cur, "id", None)
            modset = aliases.get(root, set()) if root else set()
            if len(modset) == 1:                       # 归属唯一的模块别名
                owner = next(iter(modset))
                chain = list(reversed(attrs))
                full = ".".join([owner] + chain)
                if full in mods:
                    continue
                if full.rsplit(".", 1)[0] in mods:
                    add(modq, (owner, chain[0]), p, n.lineno)
                else:
                    add(dyn, chain[0], p, n.lineno)
            else:                                      # 动态/歧义 base：保守回退裸名
                add(dyn, attrs[0], p, n.lineno)
svc2mod = {m.rsplit(".", 1)[-1]: m for m in mods}
for svc, fn in re.findall(r'(?:auth|check)="([\w]+):([\w]+)"', open(f"{SRC}/sso.py", encoding="utf-8").read()):
    if svc in svc2mod:
        add(modq, (svc2mod[svc], fn), f"{SRC}/sso.py", 0)
print(f"toplevel_defs={len(defs)} public={sum(1 for _, _, x, _ in defs if not x.startswith('_'))}")
zero = []
for p, ln, name, m in defs:
    hits = []
    for src in (modq.get((m, name), []), importref.get((m, name), []),
                localref.get((m, name), []), dyn.get(name, [])):
        hits += [r for r in src if r != (p, ln)]
    if not hits:
        zero.append((p, ln, name, m))
for p, ln, name, m in zero:
    print(f"  {p}:{ln} {name}")
print("zero_refs =", len(zero))
PY
```

预期输出（本次实测）：

```text
toplevel_defs=474 public=300
  src/seven_deck/ask.py:491 _reply_resume
  src/seven_deck/favorites.py:46 has
  src/seven_deck/sso.py:362 public_view
  src/seven_deck/users.py:139 _save_user_links
  src/seven_deck/users.py:463 data_file
zero_refs = 5
```

> 与旧版（裸名匹配输出 3 个）的差异：补出了 `favorites.has`、`sso.public_view` 两个被同名符号遮挡的
> 零引用函数。`sso.py:362` 的 `public_view` 与 `main.py:2285-2292` 属重复实现，见 DUP-M。

### A6 · 动态引用排雷（D1–D5）

```console
$ grep -rn 'import_module\|__import__' src/seven_deck --include=*.py
src/seven_deck/sso.py:341:    from importlib import import_module
src/seven_deck/sso.py:343:    mod = import_module(f".adapters.{mod_name}", package=__package__)
src/seven_deck/vault.py:283:    from importlib import import_module
src/seven_deck/vault.py:289:    mod = import_module(f".adapters.{svc}", package=__package__)

$ grep -c '@app\.' src/seven_deck/main.py
112
$ grep -c '@server.tool' src/seven_deck/mcp_tools.py
26
$ grep -c 'auth="' src/seven_deck/sso.py
14
```

### A7 · 重复实现逐项复核

```console
$ grep -rn '^async def authenticate' src/seven_deck/adapters/*.py | wc -l
13
$ grep -l '登录响应里没有令牌' src/seven_deck/adapters/*.py | wc -l
9
$ grep -rn '^def _save(\|^def _save_tokens\|^def _write_json' src/seven_deck --include=*.py | wc -l
11
# 注意：`^def _save` 不加 `(` 会把 `_save_user_links` 也算进来（多 1 条，得 12）
$ grep -rn 'httpx.AsyncClient(' src/seven_deck --include=*.py | grep -vc 'base.py:18'
24
$ grep -rln 'httpx.AsyncClient(' src/seven_deck --include=*.py | grep -v base.py | wc -l
9
$ grep -rn 'READER_URL' src/seven_deck --include=*.py | wc -l
6
$ grep -rn '192\.168\.31\.231' src/seven_deck/bindcheck.py | wc -l
3
# 只数真正的解析点；不加这个限定会把 3 处注释里的「Set-Cookie」也算进来（得 8）
$ grep -rn 'get_list("set-cookie")\|get_all("Set-Cookie")' src/seven_deck --include=*.py
src/seven_deck/adapters/calibre.py:48:    for raw in resp.headers.get_list("set-cookie"):
src/seven_deck/adapters/qbittorrent.py:245:    for raw in resp.headers.get_list("set-cookie"):
src/seven_deck/book_session.py:110:        for sc in (e.headers.get_all("Set-Cookie") or []):
src/seven_deck/main.py:254:                    c.split(";")[0] for c in (r1.headers.get_list("set-cookie") or []))
src/seven_deck/main.py:265:                for c in (r2.headers.get_list("set-cookie") or []):
$ grep -rn 'chmod' src/seven_deck --include=*.py
src/seven_deck/annotations.py:55:        os.chmod(_FILE, 0o600)
src/seven_deck/bookmarks.py:55:        os.chmod(_FILE, 0o600)
src/seven_deck/summaries.py:71:        os.chmod(_FILE, 0o600)
src/seven_deck/vault.py:53:        os.chmod(path, 0o600)
```

相似度复跑（`/tmp/sim.py` 的核心 3 行）：

```bash
/app/python/bin/python3.12 - <<'PY'
import ast, difflib, os
def norm(p, want):
    for n in ast.walk(ast.parse(open(p, encoding="utf-8").read())):
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == want:
            if isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant):
                n.body = n.body[1:]          # 去 docstring
            return ast.unparse(n)
a = norm("src/seven_deck/bookmarks.py", "_save")
b = norm("src/seven_deck/summaries.py", "_save")
print("bookmarks._save <-> summaries._save :", round(difflib.SequenceMatcher(None, a, b).ratio(), 3))
PY
# bookmarks._save <-> summaries._save : 1.0
```

### A8 · 零源码改动

```console
# git 必须先清掉平台注入的 GIT_CONFIG_*，否则报
# fatal: unable to parse command-line config（退出码 128）
$ G() { env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT -u GIT_CONFIG_KEY_0 \
        -u GIT_CONFIG_VALUE_0 "$@"; }
$ G git diff --stat main...HEAD -- src web tests infra
（空输出）
$ G git diff --name-status main...HEAD
A	spec/recon/dead-code-duplication-audit.md
$ G git diff --stat main...HEAD
 spec/recon/dead-code-duplication-audit.md | 1300 +++++++++++++++++++++++++++++
 1 file changed, 1300 insertions(+)
$ G git status --porcelain
（空输出）
```

### A9 · 测试基线（真实输出）

本沙箱**没有 `uv`**（`command -v uv` 为空），用 `/tmp/venv1`（Python 3.12.16 + pip）等价复跑：

```console
$ cd seven-deck && PYTHONPATH=src TZ=UTC /tmp/venv1/bin/python -m pytest -q
........................................................................ [ 20%]
........................................................................ [ 40%]
........................................................................ [ 60%]
........................................................................ [ 80%]
.......................................................................  [100%]
=============================== warnings summary ===============================
tests/test_pages.py: 9 warnings
tests/test_sso_apps.py: 1 warning
  /tmp/venv1/lib/python3.12/site-packages/starlette/testclient.py:518: DeprecationWarning: Setting per-request cookies=<...> is being deprecated, ...
-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
359 passed, 10 warnings in 30.43s
```

复核：报告定稿前又跑了一遍，结果一致——`359 passed, 10 warnings in 30.94s`（同一解释器、同一 `PYTHONPATH`）。
两次全程无 failed、无 error、无 skipped。

**限制（必须如实写）**：这不是 `uv run pytest -q`。依赖由 `pip` 解析，**不是** `uv.lock` 锁定；
本沙箱 `uv` 不在 PATH。若在有 `uv` 的环境复跑，以 `uv run pytest -q` 为准，本数字可被覆盖。
**未验证项**：无 `uv` 环境下的 `uv sync` 一致性。
**为什么不需要基线提交作对照**：本次全量 **0 failed**，没有失败集合可比对，「是否新增失败」的前提不成立。

### A10 · 无凭据

```console
$ grep -nEi '(api[_-]?key|token|password|secret)[[:space:]]*=[[:space:]]*"[^"]{8,}"' \
    spec/recon/dead-code-duplication-audit.md
（无命中，exit=1）
```

报告只出现变量名（`EMBY_TEST_API_KEY` 等），不含任何值。本任务纯静态扫描，**未使用** `EMBY_TEST_*`。

### A11 · 无删除指令

```console
$ grep -nE '\brm -|\bgit rm\b|\bdel \b' spec/recon/dead-code-duplication-audit.md
（无命中，exit=1）
```

### A12 · 初筛项逐条处置

| `requirement.md` §8 初筛项 | 本报告处置 | 位置 |
|---|---|---|
| 61 个源文件 / 0 个 `._*` | **确认** | 方法节、附录 |
| 474 定义 / 300 公开 | **确认** | A5 |
| 3 个零引用符号 | **修正为 5 个**（模块限定复核补出 `favorites.has`、`sso.public_view`；原裸名匹配被同名符号遮挡） | 2.1 |
| 8 个零 importer 适配器 | **推翻为 10 个**（加两个入口 `__main__`/`mcp_server`；8 个适配器数字本身正确） | 第 1 节 |
| `kavita.py` 全仓库零引用 | **确认** | 1 节末 |
| JSON 落盘 9 个 `_save` + 2 个同款 | **确认**（11 处） | DUP-F |
| `Set-Cookie` 两处同构 | **确认**，并补充 `main.py` 2 处、`book_session.py` 1 处 | DUP-D |
| 13 个 `authenticate` / 9 个四连文案 | **确认** | DUP-A |
| 14 个适配器用 `make_client` | **确认**（15 个文件含定义处，即 14 个使用者） | DUP-B |
| 24 处直连 `httpx.AsyncClient` | **确认** | DUP-B |
| `get_retry` 4 个使用者 | **确认** | DUP-C |
| 5 套 TTL 缓存 | **确认**，并补充 `snapshot`/`summaries` 两套变体 | DUP-E |
| `READER_URL` 3 文件 6 处 | **确认** | DUP-J |
| `bindcheck` 3 处硬编码 IP | **确认** | DUP-I |
| 存活判定 `< 500` 3 处 | **确认** | DUP-G |
| `config.py:82` / `:94` 重复赋值 | **确认** | DUP-K |
| 测试基线 359 passed | **确认**（用等价解释器，非 `uv`） | A9 |

**推翻/修正的两项**：
1. 需求初稿写「8 个零 importer 适配器」——数字对，但**零 importer 模块总数是 10**（含两个入口模块）。
   报告按「模块」而非「适配器」统计，两者不矛盾，但下游引用时不要混。
2. 需求初稿的「54 个 macOS `._*` 元数据文件」在本工作区**未检出**（实测 0）。已排除，不编造。

### A13 · 无横向溢出/版式验证

**未验证**：本任务不涉及前端，未做 375px 版式检查，也不需要。

### A14 · 多账号隔离 / 降级

**未验证（本任务不适用）**：纯静态扫描，未访问任何真实服务，未使用 `EMBY_TEST_*`。
「多账号隔离」「接口降级」属运行期验收项，不在本节点范围。

---

## 待人工决策（`review` 级）

| # | 问题 | 本报告建议 | 理由 |
|---|---|---|---|
| 1 | 报告之后要不要真的删？ | **本期不删** | 决策级别 `review`；删代码需要独立实现节点逐项 review。本报告不为删除背书 |
| 2 | `adapters/kavita.py`（76 行，唯一确认死） | **先保留，标「确认死但暂不删」** | `0064:82-84` 有「如要复活」的回滚步骤，数据也原样保留；留着的成本是 76 行 |
| 3 | 合并优先级：HTTP/超时/重试（P2）vs JSON 落盘（P1） | **先 JSON 落盘** | 11 处逐字重复、可机械抽取、可单测；HTTP 收口会动 13 个外部服务的登录语义，风险不对称 |
| 4 | `users.py:486`（`tokens.json`）缺 `chmod(0o600)` | **单独开一条决策记录再改** | 这是**现存口径不一致**（别的 `.data/*.json` 都收紧，令牌文件没收紧）。合并 DUP-F 时会顺带改变权限，属行为变更，不是纯重构 |
| 5 | `_reply_resume` / `_save_user_links` / `data_file` / `favorites.has` / `sso.public_view` 去留 | 前四个中 `data_file` **保留**；其余三个 private/公开零引用函数**可删**；`sso.public_view` 与 `main.py` **二选一** | 前两个 private 且被新实现取代；`data_file`、`favorites.has` 是公开名，NAS 上的脚本不可见，删前需确认；`sso.public_view` 不是单纯删除问题，而是与 `main.py:2285-2292` 的重复实现二选一 |
| 6 | `sso.public_view` 与 `main.py:2285-2292` 谁留下？ | **建议保留 `main.py` 现状、删 `public_view`**；或反过来让 `main.py` 调它 | 两种实现**至少要保留一份**，否则 `/api/sso-apps` 会 500；`main.py` 多 `prefix`/`default_then` 两个字段，是页面正在消费的形状。改前先补接口测试 |

---

## 未验证项汇总（诚实清单）

| 项 | 状态 | 原因 |
|---|---|---|
| `uv run pytest -q` | **未验证** | 本沙箱 `uv` 不在 PATH；用 `/tmp/venv1`（pip）等价跑，**不等价于 `uv.lock` 锁定** |
| `uv sync` 依赖一致性 | **未验证** | 同上 |
| 375px 版式 | **不适用** | 纯静态扫描，不动前端 |
| 多账号隔离（`EMBY_TEST_USER2_*`） | **不适用** | 未访问真实服务 |
| 接口降级（停服/错误密钥） | **不适用** | 同上 |
| 外部脚本/NAS 手工调用 | **不可见** | 仓库外的调用方无法扫描；这是第 4 节「不建议直接删」的根本原因 |
| `.data/` 运行时数据 | **未扫描** | `tests/test_no_plaintext_secrets.py` 的 `_SKIP_PARTS` 同样跳过；且属用户数据，不在代码范围 |
