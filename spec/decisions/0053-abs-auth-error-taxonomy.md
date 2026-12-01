# 0053 · ABS 代登录的错误分类一直是 NameError：漏掉的导入，与被替身盖住的真函数

日期：2026-10-25 状态：已实施
前置：[0012](0012-sso-handoff.md)（跨应用免登录）、[0017](0017-one-stop-login.md)（一站式登录那张表）、[0052](0052-inprogress-download-cards.md)（同类：真函数被替身盖住）

## 背景

`adapters/abs.py` 第 7 行原本是：

```python
from .base import Adapter, SearchError, get_retry, make_client
```

**没有 `WriteError`，也没有 `AuthError`**。而 `authenticate()` 里六处都在抛它们
（未配置 ABS_URL、连不上、HTTP 非 200、响应不是 JSON、响应里没令牌，
外加密码不对那条 `AuthError`）。实测：

```
>>> asyncio.run(abs.authenticate(St(abs_url=""), "u", "p"))
NameError: name 'WriteError' is not defined
```

这不是「报错难看一点」，是**错误分类被抹平**。`vault.ensure_token` 靠
`except AuthError` 来区分「密码错了，叫人去重新绑定」和「网络抖动，交给浏览器再试」；
`/deck-go` 靠 `except vault.VaultError` 和兜底的 `except Exception` 来决定说哪句话。
六条错误路径全变成 `NameError` 之后，它们一律掉进最后那个兜底分支，
用户在免登录跳转页上看到的是：

> 免登录失败（应用那边暂时联系不上）：NameError: name 'WriteError' is not defined

也就是说——**密码填错会被诊断成「应用联系不上」**，人会去查网络、查容器，
而真正该做的是去「应用绑定」重填一次密码。ABS 是 `kind="localstorage"`，
走的是 `ensure_token` 下半段，那里 `await auth(...)` 没有 try 包着，
`NameError` 原样冒到路由，连 `VaultError` 那层人话包装都绕过去了。

从 `ea8056a`（0012）写下这个函数起就是坏的。为什么 284 个测试没拦住：
`tests/test_sso.py` 里唯一碰到 abs 代登录的那条
（`test_ensure_token_reauths_on_stale`）把 `abs_mod.authenticate`
**换成了替身**，真函数一次也没执行过。这和 [0052](0052-inprogress-download-cards.md)
里 `downloading()` 被 `monkeypatch` 换掉是同一个盲区：**替身盖住了真函数**，
而替身永远是好的。

## 决定

1. 导入补全：`from .base import Adapter, AuthError, SearchError, WriteError, get_retry, make_client`。
   一行的事，但它让六条错误路径第一次真的按设计说话。
2. 跑一遍 `pyflakes` 扫全仓（`uv run --with pyflakes pyflakes src/seven_deck/`，
   临时装、不进 `pyproject.toml`），把**同类地雷**一次清掉：
   - `main.py:1135` 的 `-> Response`：`Response` 没导入。因为文件头有
     `from __future__ import annotations`，注解不求值，FastAPI 解析不出时也优雅退回，
     所以今天不炸（实测 `GET /api/player/<src>/<ref>/<index>` 正常回 404）。
     补进 `fastapi.responses` 那行导入。
   - `adapters/emby.py` 五处 `dict[str, Any]`：`Any` 没导入，同样只在注解里、
     同样靠 future import 兜着。补 `from typing import Any`。
   两处都是**今天不炸、明天可能炸**的形状：谁哪天把 future import 去掉，
   或者某个工具认真调一次 `typing.get_type_hints`，就是新的 NameError。
3. `tests/test_sso.py` 末尾加一节，用 `httpx.MockTransport` 跑**真的**
   `abs.authenticate`：未配置、401、连不上、HTTP 500、非 JSON、没令牌、
   老路径 404 退新路径、新路径直接成功——八条。除了断言抛的是哪个类，
   还断言**消息是人话**（`"not defined" not in str(exc)`），
   因为「话被换成异常类名」正是这次的病症。

## 被否方案

- **只补 abs.py 那一行，不扫全仓**：省事，但 `main.py` 与 `emby.py` 那六处
  是完全同一个毛病，扫一遍的成本是零（一条命令），下次再犯时又要靠人肉发现。
- **把 pyflakes / ruff 写进 `pyproject.toml` 并加进 CI**：方向对，但这是
  「工程约定变了」，得单独一条记录说清用哪个工具、哪套规则、是否阻断合并。
  本条只做「用一次性扫描把已知的 undefined name 清零」，不改工程约定。
- **把 `except AuthError` 那层包装补到 `ensure_token` 下半段**（让 localstorage
  型应用的登录失败也变成 `VaultError` 人话）：这是真的改进，但它改的是
  **vault 往外报的错误说法**，会牵动 `/deck-go`、绑定面板、`cli.py` 三处的措辞与
  测试；而且补完导入之后，`AuthError` 已经能正确冒出来，`/deck-go` 的兜底
  分支至少会说 `AuthError: Audiobookshelf 用户名或密码不对`——能看懂了。
  留给真要统一 vault 的错误说法时一起做。
- **给 `authenticate` 加 `try/except NameError` 兜底**：荒谬，但值得写下来——
  兜底只会把「漏了导入」变成「漏了导入而且没人知道」，正是 0052 要禁的那种静默。
- **删掉那些错误分支，让它自然抛 httpx 的异常**：那就没有「密码不对」和
  「连不上」之分了，vault 的分类逻辑当场失效。

## 后果

- 用户可见的变化，实测过（绑定一个密码错误的 ABS 账号，走 `/deck-go`）：

  | | 页面上的话 |
  |---|---|
  | 改之前 | `免登录失败（应用那边暂时联系不上）：NameError: name 'AuthError' is not defined` |
  | 改之后 | `免登录失败（应用那边暂时联系不上）：AuthError: Audiobookshelf 用户名或密码不对` |

  （401 那条抛的是 `AuthError`，所以 NameError 报的是 `AuthError` 没定义；
  另外五条路径报的是 `name 'WriteError' is not defined`，跟上面「背景」里那次
  实测一致。）

  **只把尾巴换成了人话，前缀仍然是错的**——密码填错被归到「应用那边暂时联系不上」，
  因为 `AuthError` 不是 `VaultError`，掉进了 `/deck-go` 的兜底 `except Exception`。
  前缀要正过来得动 vault 往外报的错误说法（见上「被否方案」第三条），本条不做。
  ABS 没配 / 连不上 / 返回畸形时，`WriteError` 的消息同样能原样冒出来。
- `main.py` 与 `emby.py` 的注解现在能真的解析了；运行时行为**零变化**
  （两处本来就靠 future import 不求值）。
- 测试基线 276 → 284（新增 8 条）。红绿验过：只回退 `abs.py` 那一行导入，
  8 条里 6 条立刻红（报错正是 `NameError`），两条成功路径的照常绿——
  它们本来就不经过错误分支。还原后 25 条全绿。
- **扫出来但故意没动的**：pyflakes 还报了五处「导入未使用」
  （`proxy.py` 的 `WebSocketDisconnect`、`search.py` 的 `WriteError`、
  `octop.py` 与 `hermes.py` 的 `httpx`、`qbittorrent.py` 的 `SearchHit`）。
  它们是噪音不是缺陷，删掉没有收益，还会让这次的 diff 混进无关改动。
  真要清，跟「上 linter」那条一起做。
- **规律记下来**：0052 与 0053 是同一个盲区连着两次——**测试里被 monkeypatch
  换掉的函数，等于没测**。以后给适配器写测试，至少要有一条跑真函数
  （出网用 MockTransport 挡住），替身只用来测调用方怎么把这几步串起来。
