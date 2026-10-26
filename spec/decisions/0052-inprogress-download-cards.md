# 0052 · 「正在进行的」第三份账一直是死的：导入写错 + 异常被静默吞掉

日期：2026-10-25 状态：已实施
前置：[0045](0045-ai-first-home.md)（AI 驾驶舱 / 「正在进行的」三份账）

## 背景

0045 把首页那一行定成三份真账：页内播放快照、服务续播正账、qBittorrent 在下的
任务。第三份从来没出现过，而且**没有任何地方报错**。原因是两个独立缺陷叠在一起，
各自把对方盖住了：

1. `adapters/qbittorrent.py` 的 `downloading()` 里写的是
   `from .config import settings as _cfg`。这行在 `seven_deck.adapters` 包里，
   `.config` 解析成 `seven_deck.adapters.config`——**没有这个模块**。
   它在 `try:` 之外，所以每次调用都直接把 `ModuleNotFoundError` 抛出去。
2. `inprogress.now_items()` 接它的那段是 `except Exception: pass`。异常落地无声，
   这一块就永远空着。

为什么这么久没人发现：这张卡空着**看起来是正常的**——没种子在下时它本来就该空。
正确行为和一个死函数在页面上长得一模一样。测试也没拦住：`tests/test_player.py`
里那条 `downloading` 是被 `monkeypatch` 换掉的替身，真的函数一次都没跑过；
仓库里当时没有 `tests/test_inprogress.py`。

顺带说明硬规则 3 的边界：规则要的是「一个服务挂了，页面不能倒」，
不是「挂了不许出声」。`except Exception: pass` 把两件事混成了一件。

## 决定

1. `from .config import settings` → `from ..config import settings`。保持函数内
   导入（仓库里 `player.py` 等处的既有写法），不提到模块头。
2. `inprogress.py` 加 `log = logging.getLogger(__name__)`，把两处
   `except Exception: pass` 换成带上下文的 `log.warning`——续播快账那一处也一起改，
   它是同一个毛病。**except 保留**，页面照旧不倒（硬规则 3），只是从此会说话。
3. 新建 `tests/test_inprogress.py`，用 `httpx.MockTransport` 假装 qBittorrent
   （登录给 `Ok.`、`torrents/info` 给四条：在下快的、在下慢的、做完的、暂停的），
   直接跑**真的** `downloading()`。钉住：返回列表、按 dlspeed 倒排、
   过滤掉做完与暂停的、`limit` 生效、没配时给空列表且不打网。
4. 再加一条护栏 `test_now_items_swallows_but_speaks`：让 `downloading()` 抛
   `ModuleNotFoundError`，断言 `now_items()` 照常返回列表（页面不倒），
   **并且** caplog 里留了含「qBittorrent」的 warning。这条就是冲着
   「静默」来的——它管的是下一个同类 bug，不只是这一个。

## 被否方案

- **把导入提到模块头**：能修，但 `adapters/*.py` 现在一律不在模块头引
  `..config`（配置从 `st` 参数进来，适配器不该自己摸全局），只有
  `downloading()` 这个「不接 st 的小函数」例外。提到头部等于给这个例外
  再开一个口子，还会让 `adapters` 包在导入期就依赖 config。
- **让 `downloading()` 也接 `st` 参数**：形状更干净，但调用方
  （`inprogress.now_items`、`/api/now`）本来就没有 st，得一路把 settings
  传下去；这是重构，不是修 bug，留给真要给适配器统一签名时再做。
- **把 `except Exception: pass` 直接删掉，让异常冒到路由**：违反硬规则 3。
  qBittorrent 挂了不该让首页 500，该让那一格空着。
- **只修导入、不加日志**：今天的 bug 就查不出来了。真正让它隐身的是静默，
  不是那一行拼写——拼写错至少还有个 `ModuleNotFoundError`，是 `pass` 把它吃了。
- **给 `downloading()` 加 `@pytest.mark.skipif(没配 qb)` 之类的真网测试**：
  单测不许打真网（`conftest.py` 三个 autouse fixture 就是干这个的），
  而且真网测试在 CI / 别人机器上必然是 skip，等于没测。MockTransport 才测得到
  「过滤与排序逻辑对不对」这件事本身。

## 后果

- 有种子在下时，「正在进行的」会**多出下载卡**（`kind=download`、`tag=下载`、
  `sub=下载中`、带 `progress`）。按 0045，这些卡只归「全部」镜头，不属于任何
  内容镜头——前端滤镜不用改。
- 日志里从此能看到「这一块为什么空着」。NAS 上排查时
  `docker logs seven-deck | grep 正在进行的` 就够了。
- 测试基线 271 → 276（新增 5 条）。两处红绿分别验过：
  只回退导入那一行 → 4 条红（报错正是 `No module named 'seven_deck.adapters.config'`）；
  只回退日志那一处 → 护栏那条红。两边都还原后 5 条全绿。
- **没能对着真服务验到底**：改完在开发机上跑真的 `downloading()`，它不再抛异常
  （这正是要修的），但返回空列表——因为 `POST <QB_URL>/api/v2/auth/login`
  现在回 `Unauthorized`，`GET /api/v2/app/version` 回 `403 Forbidden`。
  而 `.data/writes.log` 里 2026-10-21 有两条 `set_torrent_paused` 成功记录
  （`stoppedUP` → `stalledUP`），说明同一条登录路径四天前来是通的。
  两次失败登录后就**停手了**：qBittorrent 有「失败若干次封 IP」的机制，
  再试可能把家里的出口 IP 封掉，把整个 qb 集成弄成真坏。
  所以「下载卡会出现」这件事目前只有单测证据（MockTransport），
  线上要等 qb 那边登录恢复后才算验完。这是**本条之外的另一个问题**，
  而且它恰好是本条要暴露的那类问题：qb 连不上时，页面只是少一张卡，
  什么话都不说。改完之后容器日志里会有一行 warning 说明原因。
- **更正（2026-10-26，本机起服务实跑验出来的）**：上面那句"会有一行 warning"
  说宽了。`inprogress.py` 的 warning 只在 `downloading()` **自己抛**的时候响
  （也就是本条修的那个 NameError 形状）；而"qb 连不上 / 密码错"会先被
  `adapters/qbittorrent.py:299` 的 `except Exception: return []` 吞掉，
  那一处在本条的遗留清单里、还没收。所以 qb 真坏了的时候，容器日志里
  **没有**这一行 warning，只有快照那条路径在页面上显示「降级」。
  2026-10-26 本机起服务、把 `QB_URL` 指到死地址实测确认：页面照常渲染、
  qb 进降级、日志里没有 warning。要补的是那一处适配器里的吞，另开记录。
- **遗留（另开记录）**：仓库里还有十几处 `except Exception: pass`
  （`proxy.py` 四处、`ask.py` 两处、`main.py` 两处、`adapters/emby.py` 两处、
  `adapters/calibre.py`、`adapters/octop.py`、`adapters/qbittorrent.py` 各一处），
  同属「静默吞掉一类内容」的形状。这次只收了 `inprogress.py` 的两处，因为它们是
  本次事故的直接成因；其余的等真出问题时按同一套路（保留降级 + 加 warning +
  补护栏测试）逐个收，不一次性大改——`proxy.py` 那四处是 WebSocket 双向搬运的
  收场路径，加日志前得先分清「客户端正常断开」和「上游真坏了」，否则会刷一堆噪音。
