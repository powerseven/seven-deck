# pytest 基线盘点：24 failed / 301 passed 逐条归因

> **24 failed 是历史数字（609b4e6），当前基线全绿，不是当前回归判据。**

实测日期：2026-12-01（需求/设计节点取证；implement 节点同日复核）
取证提交：`609b4e6`（`chore: 初始化 seven-deck 仓库（从生产环境首个快照）`）
当前基线：`a0236c6`（`baseline: 以生产环境为准重建 main`）
环境：Python 3.12.16、`TZ=UTC`、仓库无 `.env`、`EMBY_TEST_*` 四变量未设置；
取证节点有 `uv 0.13.10`，implement 节点 `uv`/`jq` 不在 PATH，改用仓库
`.venv/bin/python`（同为 Python 3.12.16）复跑；本沙箱 `node v22.23.5` 可用。

---

## 0. 结论摘要

| 项 | 结论 |
|---|---|
| 24 条的主分类计数 | 缺依赖/环境不可达 **3**、断言与实现不符 **14**、测试自身缺陷 **1**、代码真 bug **5**、其他（需拍板）**1**（现状：#16 已裁决 A，见 §5.3）；合计 **24** |
| 当前基线是否全绿 | **是**。`a0236c6` 干净 checkout：`359 passed / 0 failed`（implement 节点复跑，§7.2）；`91a18cc` 亦为 `359 passed` |
| 历史 24 条是否已消项 | 24 条中 **23 条同名用例在 `a0236c6` 全通过**；第 10 条被重命名为 `test_sw_is_self_destructing_and_manifest_icons_all_exist` 并继续守图标完整性 |
| 已确认独立代码缺陷 | **5 个**（BUG-01…05）：4 个是失败主因，1 个由失败输出暴露；均已在 `a0236c6` 修复，见 §5 |
| 给提出者的一句话 | 这 24 个失败全部属于 `609b4e6` 的历史状态，其中 5 条是真的把页面改坏了（`/go` 倒计时、通知铃铛、跳转白名单、内联 JS 转义、重复音乐卡），其余是旧契约、环境依赖和测试自身写法问题；当前基线已全部转绿，**不要再用 24 作为回归判据**。 |
| 另一个假红来源 | 在**生产部署目录**（容器 `/app`，有真实 `.env`/`.data`）跑 pytest 会得到 `5 failed / 352 passed / 2 skipped`；这 5 条是测试依赖“干净状态”的误报，与历史 24 条无交集、**不并入**本表，见 §9 |

---

## 1. 为什么是 `609b4e6`

`spec/decisions/0083-normalization-cleanup.md` 第 13 行记录：

> 2026-11-29 在 `609b4e6` 上实测：Python 3.11 下 `src/seven_deck/ask.py` 的
> f-string 含反斜杠，`import` 即 `SyntaxError`，23 个测试文件在收集阶段全部失败。
> 切到 3.12 后能收集，但仍有 **24 failed / 301 passed**。

本次在同一提交、Python 3.12.16、`TZ=UTC` 下复现，数字与失败集合完全一致：

```text
$ uv sync
$ TZ=UTC uv run pytest -q
...
24 failed, 301 passed, 10 warnings in 27.65s
```

而当前基线：

```text
$ uv run pytest -q
...
359 passed, 10 warnings in 44.65s
```

两者相差 34 条测试（325 → 359），**不是同一套用例集**，不能直接比较通过率。
`91a18cc`（0083 整修进入仓库的基线）实测同样是 `359 passed`；24 条在该提交
已经全部转绿。

### 1.1 时区会让 24 变成 23

```text
$ TZ=Asia/Shanghai uv run pytest -q
...
23 failed, 302 passed, 10 warnings in 24.59s
```

唯一差异是 `tests/test_reminders.py::test_parse_relative_minutes`：它把
`+08:00` 写死，在 UTC 机器上失败、在东八区机器上通过。

**因此“24”不是绝对数字。** 本报告的复现口径固定为 `TZ=UTC`；如果团队口径是
东八区，应写“23 failed / 302 passed”，并单独说明这条时区用例。

### 1.2 当前基线的“已转绿”核对（implement 节点实跑）

不只跑总数，把 24 条按名字在当前基线上逐个挑出来跑（第 10 条在 `HEAD` 已改名）：

```bash
$ cd seven-deck
$ .venv/bin/python -m pytest -q \
    tests/test_external_cards.py::test_public_host_only_returns_external_cards \
    tests/test_go.py::test_go_renders_countdown \
    ...（共 23 个在 HEAD 仍同名的用例）...
23 passed in 3.48s
```

第 10 条 `test_sw_icons_match_manifest` 在 `HEAD` 不存在同名用例，被重写为
`tests/test_pwa.py:102 test_sw_is_self_destructing_and_manifest_icons_all_exist`，
守的还是「manifest 指的图标必须真实存在」这条不变量（另加「自毁版 SW 不许再有
`ASSETS`」）。所以 **23 条同名全绿 + 1 条等价重写**，24 条的历史问题在当前基线
已全部关闭。

`91a18cc`（0083 整修进入仓库的提交）本身也是全绿：

```bash
$ git worktree add "$W2/base-91a18cc" 91a18cc && cd "$W2/base-91a18cc"
$ PYTHONPATH="$PWD/src" TZ=UTC /workspace/seven-deck/.venv/bin/python -m pytest -q
359 passed, 10 warnings in 30.94s
```

---

## 2. 24 条逐条清单

> 分类口径见 §3。每条**有且只有一个主分类**；次分类最多两个，只标注“同一失败还暴露了什么”。
> “建议动作”列每行**只有一个值**，取值限定为 `修代码` / `修测试` /
> `补决策记录后修测试` / `标记 skip（说明）` 四者之一（本报告没有任何一条建议 skip）。
> 本任务**未执行**任何修改。

| # | 文件 | 用例 | 报错首行（截断） | 主分类 | 次分类 | 根因证据 | 建议动作 | 0083 类 |
|---|---|---|---|---|---|---|---|---|
| 1 | `tests/test_external_cards.py` | `test_public_host_only_returns_external_cards` | `AssertionError: assert {'emby', 'emb...r', 'tingshu'} == {'abs', 'cali...mby', 'music'}` | 断言与实现不符 | 代码真 bug（重复卡） | 测试写死 4 张卡 `{emby, calibre, abs, music}`；同条件实跑公网下发 6 张 `{emby, music, emby-music, tingshu, podcast, reader}`（提升为 admin 后 `visibility.services` 为 `None` 不过滤）。差集：多 `emby-music`（重复卡，BUG-05）、`tingshu`/`podcast`/`reader`，少 `calibre`/`abs`（`609b4e6:services.yaml` 标 `external: false`，2026-11-05 分层后只在服务抽屉里）。`services.yaml` 才是 0071 的唯一事实源 | 修测试 | B |
| 2 | `tests/test_go.py` | `test_go_renders_countdown` | `assert '<div class="cnt" id="n">5</div>' in r.text` | 代码真 bug | —— | `609b4e6:src/seven_deck/main.py:1230` 为 `sec: int = Query(1)`；0047 勘误 3 明确“`/go` 页默认倒计时都改成 5 秒”，测试断言 5 是对的（BUG-01） | 修代码 | E |
| 3 | `tests/test_go.py` | `test_go_sec_param_clamps` | `assert 'id="n">5<' in ...` | 代码真 bug | 与 #2 同源 | 同 #2：缺省 `sec` 时渲染 1 秒；`sec=0→1`、`sec=999→60` 两条夹取断言都通过，只有缺省值错（BUG-01） | 修代码 | E |
| 4 | `tests/test_mcp.py` | `test_check_health_tool_uses_display_names` | `KeyError: 'Emby'` | 断言与实现不符 | —— | `609b4e6:services.yaml:14` 的显示名已是「视频」、`:111` 是「家庭书库」；`mcp_tools.tool_check_health()` 用 `{c.id: c.name}` 反查显示名，测试写死旧名 `Emby`/`Calibre-Web` | 修测试 | B（0083 未逐条列名） |
| 5 | `tests/test_moviepilot.py` | `test_bind_moviepilot_and_handoff` | `AssertionError: assert {'username': 'admin'} is True` | 断言与实现不符 | —— | `609b4e6:src/seven_deck/vault.py:218` 的 `status()` 返回 `{svc: {"username": …} 或 None}`；测试在 `/api/me` 的 `vault` 字段上仍按 bool 断言 | 修测试 | B |
| 6 | `tests/test_normalize.py` | `test_episode_progress_and_deeplink` | `assert item.deep_link.endswith(f"?appstart=item-1811422_{SID}")` | 断言与实现不符 | —— | `609b4e6:src/seven_deck/adapters/emby.py:72` 已改为详情页 `#!/item?id=…&serverId=…`；`spec/decisions/0074-subpath-app-host-matching.md` 末节明确“以后不要再改回 `?appstart=play-`”（0003 第 34 行是旧文） | 修测试 | B |
| 7 | `tests/test_notify.py` | `test_page_has_notification_ui` | `assert 'onclick="openNotif()"' in html` | 代码真 bug | —— | 0026 仍是现行决策（“顶栏铃铛 + 未读红点”）；`609b4e6:web/index.html:1957` 的 `paintBell()` 每 60 秒仍在跑，页面却 0 处 `id="btnBell"`/`id="bellBadge"`；空指针被 `catch` 吞掉（BUG-02） | 修代码 | A |
| 8 | `tests/test_pwa.py` | `test_sw_route_no_cache_and_conservative` | `AssertionError: assert 'no-store, no...te, max-age=0' == 'no-cache'` | 断言与实现不符 | —— | `609b4e6:src/seven_deck/main.py:1502-1510` 的 `/sw.js` 头已收紧为 `no-store, no-cache, must-revalidate, max-age=0`；`web/sw.js` 是自毁版，已无 `ASSETS`/预缓存（0025 勘误） | 修测试 | B |
| 9 | `tests/test_pwa.py` | `test_index_head_has_pwa_tags` | `assert "serviceWorker.register('/sw.js')" in html` | 断言与实现不符 | —— | `609b4e6:web/index.html:1935-1947` 已改为注销历史 SW + 清 cache，不再 `register`；测试仍按旧版断言注册 | 修测试 | B |
| 10 | `tests/test_pwa.py` | `test_sw_icons_match_manifest` | `IndexError: list index out of range` | 断言与实现不符 | 测试自身缺陷 | 自毁版 SW 已无 `ASSETS = […]`；`609b4e6:tests/test_pwa.py:95` 直接 `sw.split("ASSETS = ")[1]`，结构不存在就 IndexError（不是断言失败而是取下标崩） | 修测试 | B |
| 11 | `tests/test_reminders.py` | `test_parse_relative_minutes` | `AssertionError: ... '+08:00' in '2026-10-24T12:10:00+00:00'` | 缺依赖/环境不可达 | 测试自身缺陷 | 测试写死东八区；UTC 机器上 `now` 是 `+00:00`。实跑 `TZ=Asia/Shanghai` 时该条转绿、失败数 24→23 | 修测试 | D |
| 12 | `tests/test_search.py` | `test_emby_search_hit_movie` | `assert '...#!/item?id=37875&serverId=d31809' == '...?appstart=item-37875_d31809'` | 断言与实现不符 | —— | `609b4e6:src/seven_deck/adapters/emby.py:122` 与 `src/seven_deck/search.py:70` 都产出详情页深链；测试仍是旧的 `?appstart=item-_sid` 形态 | 修测试 | B |
| 13 | `tests/test_search.py` | `test_emby_search_raises_on_auth_failure` | `Failed: DID NOT RAISE <class 'seven_deck.adapters.base.SearchError'>` | 缺依赖/环境不可达 | 测试自身缺陷 | `609b4e6:src/seven_deck/adapters/emby.py:224`（`search()` 的早退；`:266` 是 `list_items()` 的同形早退）在 `emby_key` 为空时提前 `return []`，走不到 401 分支；测试没有自己补 key（依赖 shell/`.env`） | 修测试 | D |
| 14 | `tests/test_search.py` | `test_abs_search_raises_when_every_library_fails` | `Failed: DID NOT RAISE <class 'seven_deck.adapters.base.SearchError'>` | 缺依赖/环境不可达 | 测试自身缺陷 | 同 #13：`609b4e6:src/seven_deck/adapters/abs.py:366`（`search()` 的早退；`:285` 是 `list_items()`）在 `abs_key` 为空时提前 `return []` | 修测试 | D |
| 15 | `tests/test_sso.py` | `test_check_then_guard` | `AssertionError: assert '/' == '/audiobookshelf/'` | 代码真 bug | 断言与实现不符（默认落点已变） | `609b4e6:src/seven_deck/handoff.py:69-73`：`allowed = prefixes[0]`、`p = allowed.rstrip("/")`，当 `then_prefix="/"` 时 `p=""`，`then.startswith("/")` 放行一切站内路径。实测 `check_then("abs","/api/users")`、`"/etc/passwd"`、`"//evil.example/x"`、`"/%2e%2e/api/users"` 全部放行（BUG-03）。测试同时期望 ABS 旧前缀 `/audiobookshelf/`，但 `609b4e6:src/seven_deck/sso.py:220` 已按独立域改为 `/` | 修代码 | C |
| 16 | `tests/test_sso.py` | `test_ticket_roundtrip_and_replay_and_expiry` | `Failed: DID NOT RAISE <class 'ValueError'>` | 其他（需拍板） | 断言与实现不符 | `0012` 正文第 43/46 行写“TTL 30 秒、单次使用”；`609b4e6:src/seven_deck/handoff.py:7-10` 注释写 2026-11-01 起改为 `REUSE_WINDOW=60` 幂等，但 `609b4e6` 的 `0012` 里**没有**对应勘误（HEAD 的 `0012:142` 才有，是随 `91a18cc` 补的）。**已裁决：A（30 秒单次）；代码改动不在本工作项范围，已另开工单**（#14 / `issue-1796131441688241699`），见 §5.3 | 补决策记录后修测试 | E |
| 17 | `tests/test_sso.py` | `test_bind_lifecycle` | `AssertionError: assert {'abs': None,...} == {'abs': False,...}` | 断言与实现不符 | —— | 同 #5：`vault.status()` 一直是 `{svc: {"username": …} 或 None}`（`609b4e6:src/seven_deck/vault.py:218`），`/api/me` 的 `vault` 也由它派生（`609b4e6:src/seven_deck/main.py:1675`；`:1666` 是 `@app.get("/api/me")`，`:1717` 已落在 `/api/tokens` 里） | 修测试 | B |
| 18 | `tests/test_sso.py` | `test_bind_calibre_and_handoff` | `AssertionError: assert {'username': 'kiwi'} is True` | 断言与实现不符 | —— | 同 #5/#17：`/api/me` 的 `vault` 返回对象而非 bool | 修测试 | B |
| 19 | `tests/test_sso.py` | `test_handoff_ticket_flow` | `assert url.startswith("https://testserver/deck-go?ticket=")` | 断言与实现不符 | —— | `609b4e6:src/seven_deck/sso.py:219` 的 ABS `public_url` 已是 `https://audiobook.tinyseven.cc:7777`；票据基址读表，测试仍按 `testserver` 断言 | 修测试 | E→B |
| 20 | `tests/test_sso.py` | `test_handoff_emby_helper_writes_credentials_blob` | `assert ('"etok"' in body and 'e.ConnectionMode=1' in body)` | 断言与实现不符 | —— | `609b4e6:src/seven_deck/sso.py:77-82` 明确“字段名必须是 `LastConnectionMode`（Emby 4.9.3 的 `credentials.js` 只认这个）”；代码已改，测试仍断言旧字段 | 修测试 | E→B |
| 21 | `tests/test_web_dom.py` | `test_every_getelementbyid_target_exists` | `AssertionError: JS 在取页面上没有的 id：['accMsg', 'bellBadge', ...]` | 断言与实现不符 | 代码真 bug（铃铛） | 报错列出 **20** 个 id（含 `bellBadge`），完整集合见下：`accMsg`/`bellBadge`/`bindList`/`bmWho`/`bov`/`btnAdmin`/`btnLogin`/`btnUsers`/`ext`/`groups`/`me`/`meName`/`pagenote`/`pages`/`pwNew`/`pwOld`/`rdcard`/`rdmore`/`rdnote`/`snote`。其中 **18 个**是 11-05 改版后有意撤掉的旧壳、有 0083 §2 判“删引用”的依据（`accMsg`/`bindList`/`bmWho`/`bov`/`btnAdmin`/`btnLogin`/`btnUsers`/`ext`/`groups`/`meName`/`pagenote`/`pages`/`pwNew`/`pwOld`/`rdcard`/`rdmore`/`rdnote`/`snote`）；`me` **不在 0083 §2 的枚举里**，是 `syncLoginButton()` 里对 `me` 做空值判断（`if (!me ...) return`）保护住的历史残留（HEAD 已改取 `#btnAccount`），单列、不算“0083 判删引用”；**只有 `bellBadge` 是 0026 仍生效却被删的真回归**（`btnBell` 不在该列表里，但同样缺失且被 `paintBell`/`closest('#btnBell')` 引用，见 BUG-02）。因为“补回铃铛”也消不掉另外 19 个（18 个旧壳 + `me`）断言，失败主因仍是测试过期，故建议动作取“修测试”；铃铛修复见 BUG-02 与 §6.4 | 修测试 | A |
| 22 | `tests/test_web_dom.py` | `test_token_panels_do_not_share_elements` | `AssertionError: 找不到函数 loadTokens` | 断言与实现不符 | —— | 个人令牌面板 `myTok*` 随 11-05 改版整体下线；`609b4e6:src/seven_deck/main.py:1707-1729` 的 `/api/tokens` 增删查接口保留（0030 的 `HEAD` 勘误才写明“接口保留”）；测试仍要求 `loadTokens` 函数存在 | 修测试 | A→B |
| 23 | `tests/test_web_dom.py` | `test_no_html_only_escaper_in_js_string_slot` | `AssertionError: 内联事件属性里用 esc() 喂 JS 串……` | 代码真 bug | —— | `609b4e6:web/index.html:2194` 的 `onclick="delPage('${esc(slug)}','${esc(title).replace(...)}')"` 共 2 处用 `esc()` 喂 JS 串；`esc()` 不转单引号，可截断 JS 串执行；0055 明确要求 `jsq()`（BUG-04） | 修代码 | A |
| 24 | `tests/test_web_dom.py` | `test_brief_sits_at_the_page_end` | `ValueError: substring not found`（`class="split"`） | 测试自身缺陷 | —— | 失败发生在 `609b4e6:tests/test_web_dom.py:173` 的 `html.index('class="split"')`；当时 `.split` 容器已删，但简报顺序实际正确：`id="svcblock"`(502) < `class="front"`(531) < `class="foot"`(542)，`#lead`/`#blist` 都在 `front` 段内（0059 要的顺序成立，坏的只是锚点） | 修测试 | A→测试缺陷 |

> **运行环境提醒：** 上表是 `TZ=UTC`、干净 checkout、无 `.env` 下的**历史**集合。
> 在同一提交的**生产部署目录**（有真实 `.env`/`.data`）跑，会多出 5 条与这 24 条
> **无关**的失败（`5 failed / 352 passed / 2 skipped`）——那是测试依赖“干净状态”
> 造成的误报，不是代码回归。机制、复现与建议见 §9。

---

## 3. 分类口径

| 标签 | 定义 | 处理方向 |
|---|---|---|
| 缺依赖/环境不可达 | 缺依赖、未配凭据、时区/区域设置导致；换到约定环境即消失 | 让测试自洽（固定 TZ / 显式给测试 key），不 skip |
| 断言与实现不符 | 测试断言旧契约；实现按更新的决策/唯一事实源运行 | 修测试，必要时同批补决策记录 |
| 测试自身缺陷 | 测试写法本身有问题：写死环境、锚点不存在、mock/结构缺失时裸取 | 修测试 |
| 代码真 bug | 测试守的契约现在仍有效，实现违背；换环境/换写法都消不掉 | 修代码，不许靠改测试变绿 |
| 其他 | 契约冲突/未拍板，或证据不足 | 先补证据或拍板，再决定修哪边 |

判定顺序：**先排环境 → 再看契约 → 再看测试写法 → 仍不能判断才归其他。**
每条只取一个主分类；计数只按主分类。

---

## 4. 分类汇总

| 主分类 | 条数 | 失败编号 |
|---|---:|---|
| 缺依赖/环境不可达 | 3 | #11、#13、#14 |
| 断言与实现不符 | 14 | #1、#4、#5、#6、#8、#9、#10、#12、#17、#18、#19、#20、#21、#22 |
| 测试自身缺陷 | 1 | #24 |
| 代码真 bug | 5 | #2、#3、#7、#15、#23 |
| 其他（需拍板） | 1 | #16（现状：#16 已裁决 A，见 §5.3；此处保留历史主分类口径） |
| **合计** | **24** | —— |

> 说明：#10 还有“测试自身缺陷”的次分类；#1、#21 还有“代码真 bug”的次分类。
> 按主分类计数，避免重复统计。
>
> **不并入本表：** §9 的 5 条是**当前基线**在**部署目录**里跑出来的误报，不属于
> `609b4e6` 的 24 条历史集合，也不计入上面的 24；它们的主分类同为
> “测试自身缺陷”（测试假定 `.env`/运行时状态是干净的）。

### 4.1 按 0083 的 A–E 逐条对照

0083 是“允许的修法”分类，不是逐条清单，且它的表头条数是按**修法条目**数的
（例如 `/go` 默认秒数的 #2/#3 同源，只算 1 条 E），所以不能拿它和 24 行直接对数字。
逐条映射见 §2 最后一列“0083 类”，这里给汇总与差异。

**0083 原口径（照抄，作对照）：**

| 0083 类 | 条数 | 含义 |
|---|---|---|
| A 真实回归 | 5 | 只改实现 |
| B 契约变更未同步 | 11 | 改断言 + 同批补记录 |
| C 安全边界退化 | 1 | 只改实现 |
| D 环境依赖 | 3 | 让测试自洽 |
| E 需先拍板 | 4 | 定契约后再动 |

**按测试行还原 0083 的归属（本报告复核，24 行恰好分完）：**

| 0083 类 | 按行还原的用例 | 行数 |
|---|---|---:|
| A 真实回归 | #7、#21、#22、#23、#24 | 5 |
| B 契约变更未同步 | #1、#4、#5、#6、#8、#9、#10、#12、#17、#18 | 10 |
| C 安全边界退化 | #15 | 1 |
| D 环境依赖 | #11、#13、#14 | 3 |
| E 需先拍板 | #2、#3、#16、#19、#20 | 5 |
| **合计** | —— | **24** |

> 与 0083 表头的差异：按行还原是 A5/B10/C1/D3/E5，0083 写的是 A5/B11/C1/D3/E4。
> 0083 从未逐条列名，所以**无法唯一还原**它的行级归属；能确定的两处口径差是：
> ① #2/#3 同源，0083 把“`/go` 默认秒数”算 **1 个 E 条目**，按测试行是 2 行；
> ② 0083 的 B=11 比按行还原多 1，可能是把 #24 或 #22 记在了 B 语义下（两条都能讲通）。
> **这不影响本报告的逐条结论**：每条都有自己的代码/命令证据，
> 0083 只作为“已有结论”对照，不作为证据本身。若评审能提供 0083 的行级清单，
> 可直接替换上表，24 行与主分类不受影响。

**本报告对 0083 的两个推翻（其余一致）：**

| # | 0083 判 | 本报告判 | 推翻依据 |
|---|---|---|---|
| #2、#3 | E（需拍板） | **代码真 bug（BUG-01）** | `spec/decisions/0047-go-launcher.md:59-63` 的“勘误 3”原文：“倒数从 10 秒改 5 秒……`/go` 页默认倒计时都改成 5 秒；`sec` 参数仍可 1–60 覆盖。”契约已在，不需要再拍板 |
| #19、#20 | E（需拍板） | **断言与实现不符（B）** | `609b4e6:src/seven_deck/sso.py:219` 的 `public_url` 已写死 `https://audiobook.tinyseven.cc:7777`；同文件 `:77-82` 注释写明“字段名必须是 `LastConnectionMode`（Emby 4.9.3 的 `credentials.js` 只认这个）”。实现依据充分，属测试未同步 |

**本报告另外两处细化（0083 未区分）：**

- **#24** 0083 记在 A（真实回归），但实测失败只是 `html.index('class="split"')`
  找不到锚点；页面顺序 `svcblock`(502) < `front`(531) < `foot`(542) 当时是对的，
  故改判“测试自身缺陷”。
- **#21** 0083 整条记在 A，但报错里的 20 个缺失 id（含 `bellBadge`）中，
  18 个有 0083 §2 的“删引用”依据，`me` 在 0083 §2 的枚举里**没有**（属被
  `if (!me || !me.parentNode) return` 空值保护住的历史残留），只有
  `bellBadge` 是真回归（`btnBell` 未被 `getElementById` 取，故不在列表里，但同样缺失）。
  本报告主分类取“断言与实现不符”，次分类标“代码真 bug（铃铛）”，避免把
  “旧壳断言”也当成必须改代码。

---

## 5. 代码真 bug（单独成节）

### 5.1 A. 失败主因是代码 bug

> 下表“代码位置”全部是 `609b4e6` 的 `文件:行`（已用
> `git show 609b4e6:<file>` 逐条核对）；“当前 HEAD 状态”是 `a0236c6` 的实际行。

| bug | 关联失败 | `609b4e6` 代码位置 | 契约依据 | 影响 | 当前 HEAD 状态 | 最小修法 | 回归护栏 |
|---|---|---|---|---|---|---|---|
| BUG-01 `/go` 默认倒计时 1 秒 | #2、#3 | `src/seven_deck/main.py:1230`（`sec: int = Query(1)`） | 0047 勘误 3（`0047-go-launcher.md:59-63`）：“倒数从 10 秒改 5 秒……`/go` 页默认倒计时都改成 5 秒；`sec` 参数仍可 1–60 覆盖” | 用户从收藏/外链进入时只看到 1 秒倒数，来不及看清目标站 | **已修**：`a0236c6` 的 `src/seven_deck/main.py:1271` 为 `Query(5)` | 缺省值改 5；`sec` 仍 1–60 覆盖 | `test_go_renders_countdown`、`test_go_sec_param_clamps` |
| BUG-02 通知铃铛入口被删 | #7、#21 | `web/index.html:1957-1961`：`paintBell()` 仍在轮询（`:1992` 每 60 秒调一次），但全文 0 处 `id="btnBell"`、0 处 `id="bellBadge"`；`b.hidden` 直接裸用无 null 保护 | 0026 第 36 行（页面内通知中心仍是现行决策）：“页面开着就有铃铛和红点……顶栏铃铛 + 未读红点” | 通知面板永远打不开；`paintBell()` 每 60 秒抛一次 TypeError 被 `catch` 吞掉，问题不可见 | **已修**：`a0236c6` 的 `web/index.html:443-445` 补回按钮，`:1817-1818` 是 `const b = document.getElementById('bellBadge');` 后接 `if (!b) return;`（空值保护在 `:1818`） | 补回 `#btnBell` + `#bellBadge`，并保留 `onclick="openNotif()"` | `test_page_has_notification_ui`、`test_every_getelementbyid_target_exists` |
| BUG-03 `check_then` 白名单越权 | #15 | `src/seven_deck/handoff.py:69-73`：`allowed = prefixes[0]` → `p = allowed.rstrip("/")`（`"/"` → `""`）→ `ok = … or then.startswith(p + "/")`，等价于放行一切 `/` 开头 | 0012 第 44 行“`then` 有白名单”；安全边界“票据只许落回本应用” | 实测放行 `/api/users`、`/etc/passwd`、`//evil.example/x`（协议相对，浏览器当跨站）、`/%2e%2e/api/users`（编码穿越）；属开放跳转/越权读取面 | **已修**：`a0236c6` 改读 `sso.AppSpec.allow_then`（`sso.py:47`），`handoff.py:35` 的 `_allowed()`，并加三条硬拒绝 | 用 `allow_then` 显式前缀；根前缀只放行根本身 | `test_check_then_guard` 的拒绝段 |
| BUG-04 内联事件属性用 `esc()` 喂 JS 串 | #23 | `web/index.html:2194`：`delPage('${esc(slug)}','${esc(title).replace(/'/g,"&#39;")}')`，共 2 处 `'${esc(` 命中同一行 | 0055：“HTML 文本位用 `esc()`，内联事件属性里的 JS 串必须用 `jsq()`” | 成员名/页面标题里的单引号可截断 JS 串，执行注入脚本；CSP 因内联脚本留 `'unsafe-inline'` 拦不住 | **已修**：`a0236c6` 的 `web/index.html:2057` 已改为 `delPage('${jsq(slug)}','${jsq(title)}')` | 把该位置的 `esc()` 换成 `jsq()`；`jsq` 先 JS 转义再过 `esc` | `test_no_html_only_escaper_in_js_string_slot`、`test_jsq_escapes_the_three_js_string_breakers` |

**统计：** 5 条失败（#2、#3、#7、#15、#23）的主因是代码 bug，其中 #2/#3 同源，
独立缺陷 **4 个**（BUG-01…04）。

### 5.2 B. 失败主因不是 bug、但失败输出暴露的独立缺陷

| bug | 暴露它的失败 | `609b4e6` 证据（文件:行） | 影响 | 当前 HEAD 状态 | 最小修法 | 回归护栏 |
|---|---|---|---|---|---|---|
| BUG-05 `emby-music` 与 `music` 重复卡 | #1 | `services.yaml:36-45`（`emby-music`：`name: 音乐`、`url: /music`、`external: true`）与 `:25-34`（`music`：`name: 音乐`、`url: /music`、`external: true`）完全重合 | 首页出现两张同名卡；健康探测按显示名建 key，两条撞成一个 key：实测 `health_targets()` 30 个目标映射后只剩 29 个 key（0083 §5 同结论） | **已修**：`a0236c6` 的 `services.yaml` 已无该条目（`:25-27` 留了说明注释） | 删除重复条目；存量用户 `visibility.services` 读取时映射到 `music` | 服务卡 id 唯一 + 显示名唯一 + `test_public_host_only_returns_external_cards` |

**注意：** BUG-05 不是 #1 断言的唯一原因——即使去掉 `emby-music`，`reader`/`podcast`/
`tingshu` 仍会让写死 4 张卡的断言失败。因此 #1 的主分类仍是“断言与实现不符”，
BUG-05 只算“失败输出暴露的独立缺陷”。

### 5.3 #16 已裁决（A：30 秒单次）——不算已确认 bug、本轮不改代码

> **已裁决：A（30 秒单次）。** 代码改动**不在本工作项范围，已另开工单**
> #14 / `issue-1796131441688241699`（「票据重放窗口改为 30 秒单次 + 解决夸克预取白屏」，
> 状态 backlog，决策级别 review），走正常的 clarify→design→implement 流程；
> 本工作项不修改 `handoff.py`，也不修改任何测试。
> 下表保留拍板前的两选项原文作为**背景**，现状以「裁决结果」列为准。

| 项 | 关联失败 | 冲突（含 609b4e6 行号） | 裁决结果 | 两个选项（背景，选 A） |
|---|---|---|---|---|
| 票据重放是否允许 | #16 | `spec/decisions/0012-sso-handoff.md:43,46` 写“TTL 30 秒、单次使用”；`src/seven_deck/handoff.py:7-10` 注释写 2026-11-01 起改 60 秒幂等（防夸克预取/重试白屏），`handoff.py:42` 是 `REUSE_WINDOW = 60.0`。`609b4e6` 上的 0012 **没有**这条勘误（HEAD 的 `0012:142` 才有，随 `91a18cc` 补入） | **已裁决：A（30 秒单次）**——按 `0012` 的原始意图改回 30 秒**单次**、非幂等，并需解决夸克预取白屏；代码改动已另开工单 #14 / `issue-1796131441688241699`，**不在本工作项范围** | **A（选此）** 保持单次：改代码 + 测试不动（需解决预取白屏）；B. 保持幂等：补决策记录 + 改测试（需接受 60 秒重放窗口） |

---

## 6. 逐类处理建议

### 6.1 缺依赖/环境不可达（3 条）

- **修测试**，不要 skip：
  - #11：`now` 用 `datetime.now().astimezone()` 的时区，断言 `utcoffset()` 与 `now` 一致，
    不写死 `+08:00`。
  - #13/#14：显式 `monkeypatch.setattr(settings, "emby_key"/"abs_key", "test-key")`，
    让 401 分支可达；不要依赖 shell/`.env`。
- 这类失败不是产品 bug；但测试若不自洽，会在不同机器上假红/假绿。

### 6.2 断言与实现不符（14 条）

- **修测试**，把断言改成“从唯一事实源推导”，不要写死：
  - 显示名/卡片集合 → `load_services()` / `services.yaml`（#1、#4）；
  - vault 状态 → `{svc: {"username": …} | None}`（#5、#17、#18）；
  - 深链 → 0074 详情页形态（#6、#12）；
  - PWA → 自毁版 SW 契约（#8、#9、#10）；
  - ABS/Emby 域与字段 → 独立域 + `LastConnectionMode`（#19、#20）；
  - 旧壳 id → 按“能力是否还在”拆断言（#21）；
  - 个人令牌 UI → 面板不在时明确跳过该段，接口另测（#22）。
- 其中 #8/#9/#10/#12/#17/#18/#19/#20/#22 在当前 `HEAD` 已随测试更新转绿；
  报告保留历史原因，不代表现在仍红。

### 6.3 测试自身缺陷（1 条）

- #24：把 `class="split"` 锚点换成现存的 `id="svcblock"` / `class="front"` /
  `class="foot"`，守“顺序”而不是守“旧容器名”。**修测试**。

### 6.4 代码真 bug（5 条失败 / 4 个缺陷）

- **修代码**，一条测试都不许为此删除或放宽：
  - BUG-01：`Query(1)` → `Query(5)`；
  - BUG-02：补回 `#btnBell`/`#bellBadge`，恢复 `openNotif()` 入口；
  - BUG-03：用 `allow_then` 显式白名单，拒绝 `//`、`..`、非 `/` 开头；
  - BUG-04：`esc()` → `jsq()`。
- #15 修完代码后，测试里“ABS 默认落点 `/audiobookshelf/`”的旧断言也要按
  ABS 独立域更新；这是同一失败里的“契约变更”部分，不是放宽安全断言。
- #21 修完铃铛后，测试仍需拆掉其余 19 个（18 个有 0083 §2 依据的旧壳 + `me`）
  有意撤除的旧 id 断言；不能因为补了铃铛就把整条测试删掉。

### 6.5 其他（1 条）——#16 已裁决（A：30 秒单次）

- #16：**已裁决 A（30 秒单次）**。按 `decisions/0012` 的原始意图改回 30 秒**单次**、
  非幂等语义，并需解决夸克预取白屏。
  **代码改动不在本工作项范围，已另开工单**（#14 / `issue-1796131441688241699`，
  含夸克预取白屏的处理），走 clarify→design→implement。
  **本工作项不改 `handoff.py` / 不改测试**，代码改动已另开工单。
  第 16 行的主分类仍保留“其他（需拍板）”，那是 `609b4e6` 历史基线的主分类口径，
  不随裁决回改（回改会让 §0/§4 的 3/14/1/5/1 汇总与 §10 全部失配）。

### 6.6 防复发建议（不要求本任务实施）

1. CI 固定“提交 + `TZ` + 锁文件”三要素；基线数字必须带环境说明。
2. 测试断言优先从 `services.yaml` / 决策记录推导，少写死显示名、卡片集合、时区。
3. 给“显示名唯一”“`allow_then` 拒绝越权”“内联 JS 串只用 `jsq`”补独立护栏，
   避免一条大测试同时承担多个语义。
4. 建立“历史失败登记”而不是把旧数字当“已知”；每次基线变更记录
   `commit + 命令 + failed 集合`。

---

## 7. 复现命令与真实输出

### 7.1 历史基线（24 failed）

```bash
$ WORK=$(mktemp -d)
$ git worktree add "$WORK/base-609b4e6" 609b4e6
$ cd "$WORK/base-609b4e6"
$ uv sync
$ TZ=UTC uv run pytest -q -rf --tb=short
...
=========================== short test summary info ============================
FAILED tests/test_external_cards.py::test_public_host_only_returns_external_cards
FAILED tests/test_go.py::test_go_renders_countdown
FAILED tests/test_go.py::test_go_sec_param_clamps
FAILED tests/test_mcp.py::test_check_health_tool_uses_display_names
FAILED tests/test_moviepilot.py::test_bind_moviepilot_and_handoff
FAILED tests/test_normalize.py::test_episode_progress_and_deeplink
FAILED tests/test_notify.py::test_page_has_notification_ui
FAILED tests/test_pwa.py::test_sw_route_no_cache_and_conservative
FAILED tests/test_pwa.py::test_index_head_has_pwa_tags
FAILED tests/test_pwa.py::test_sw_icons_match_manifest
FAILED tests/test_reminders.py::test_parse_relative_minutes
FAILED tests/test_search.py::test_emby_search_hit_movie
FAILED tests/test_search.py::test_emby_search_raises_on_auth_failure
FAILED tests/test_search.py::test_abs_search_raises_when_every_library_fails
FAILED tests/test_sso.py::test_check_then_guard
FAILED tests/test_sso.py::test_ticket_roundtrip_and_replay_and_expiry
FAILED tests/test_sso.py::test_bind_lifecycle
FAILED tests/test_sso.py::test_bind_calibre_and_handoff
FAILED tests/test_sso.py::test_handoff_ticket_flow
FAILED tests/test_sso.py::test_handoff_emby_helper_writes_credentials_blob
FAILED tests/test_web_dom.py::test_every_getelementbyid_target_exists
FAILED tests/test_web_dom.py::test_token_panels_do_not_share_elements
FAILED tests/test_web_dom.py::test_no_html_only_escaper_in_js_string_slot
FAILED tests/test_web_dom.py::test_brief_sits_at_the_page_end
24 failed, 301 passed, 10 warnings in 27.65s
```

同一提交、`TZ=Asia/Shanghai`：

```text
23 failed, 302 passed, 10 warnings in 24.59s
```

> 本报告在设计节点用仓库 `.venv`（Python 3.12.16、当前 `uv.lock` 依赖）对上述
> 两组数字各复核了一次，失败集合与需求记录逐条一致：
> `TZ=UTC` → `24 failed, 301 passed, 10 warnings in 26.46s`；
> `TZ=Asia/Shanghai` → `23 failed, 302 passed, 10 warnings in 24.44s`。
> 命令为 `PYTHONPATH=<worktree>/src TZ=... .venv/bin/python -m pytest -q -rf`
> （本沙箱 `uv` 不在 PATH，故直接用 `.venv` 解释器）。

> **implement 节点复核（2026-12-01）**：同一 worktree、同一命令再跑一次，
> `TZ=UTC` → `24 failed, 301 passed, 10 warnings in 32.19s`；
> `TZ=Asia/Shanghai` → `23 failed, 302 passed, 10 warnings in 24.70s`。
> 两次的 24 条 `FAILED` 名单与 §7.1 逐行相同。`TZ` 只影响
> `test_parse_relative_minutes` 一条，已单列于 §1.1。

### 7.2 当前基线（359 passed）

```bash
$ cd seven-deck
$ uv run pytest -q
...
359 passed, 10 warnings in 44.65s
```

> **implement 节点实跑**（`uv` 不在 PATH，用仓库 `.venv`，Python 3.12.16）：

```text
$ .venv/bin/python -m pytest -q
........................................................................ [ 20%]
........................................................................ [ 40%]
........................................................................ [ 60%]
........................................................................ [ 80%]
.......................................................................  [100%]
359 passed, 10 warnings in 33.43s
```

> **test 节点复跑（本轮修订后）**：同一命令、同一解释器，`359 passed, 10 warnings in 29.72s`，
> 0 failed；本轮只改了本报告文字，未触碰任何被测试代码。

### 7.3 环境

```text
HEAD=a0236c68d5e23a376102d9b7b6387bc938aa8e84
BRANCH=feature/requirement-9-20261201-1848
PY=Python 3.12.16
UV=uv 0.13.10（取证节点）；implement 节点 uv 不在 PATH
NODE=node v22.23.5（implement 节点实测，故 2 条 node 用例在干净环境会真跑）
TZ=<unset>   # 运行环境为 UTC，date -Is 输出 +00:00
EMBY_TEST_URL / EMBY_TEST_API_KEY / EMBY_TEST_USER2_NAME / EMBY_TEST_USER2_API_KEY
四个变量均未设置；仓库无 .env
```

> 复核备注：本沙箱 `uv`/`jq` 不在 PATH，复跑用仓库内
> `.venv/bin/python -m pytest`；解释器为 Python 3.12.16，与 `uv.lock` 解析结果一致。
> 上表的 `uv 0.13.10` 是取证节点（有 uv 的环境）记录，未在本节点重新验证。

---

## 8. 未验证项与限制

- **真实 Emby 对账：未验证。** 无 `.env`，`EMBY_TEST_*` 四变量均未设置；
  本任务也不涉及真实服务，所有适配器测试都在 `127.0.0.1:9` 的离线桩上。
- **375px 版式：未验证。** 无浏览器；本任务不涉及版式。
- **Node 行为/竞态用例：** 仓库内不存在需求提到的 `tests/music_view_race.js`，该条
  **不适用**。但 `tests/test_web_dom.py` 里有 2 条真用 `node` 的用例
  （`:328` 的 `test_landing_emby_hash_by_node`、`:398` 的
  `test_render_completes_so_the_headline_is_not_marked_as_a_read_failure`）；
  implement 节点环境 `node v22.23.5` 可用，全量跑时这 2 条是**真跑并通过**，
  不是 skip。
- **Docker/Lucky/公网四门槛：不适用。** 本任务不改部署、不起容器。
- **依赖版本：** 使用 `uv.lock` 解析出的当前版本（Python 3.12.16）。换 Python/依赖版本
  可能改变失败集合；本报告只对上述环境负责。
- **本任务只出报告：** 本轮**未修改**任何测试、`src`、`web`、配置、决策记录。
  BUG-01…05 在 HEAD 的“已修”是历史提交 `91a18cc` / `a0236c6` 带进来的，**不是本轮修的**；
  §5 的“最小修法”是给后来者看的口径，不代表本工作项动过代码。
- **生产部署目录的 5 条失败：未在本沙箱直接执行。** 本沙箱没有生产容器 `/app`
  的访问权；§9 只做了“本地起桩服务 + 生产形状 `.env`”的受控复现，用于确认机制，
  不等同于对生产目录的实测。生产侧的原始观测数字由人工补充提供。

---

## 9. 部署目录运行 pytest 的误报：测试依赖“干净状态”

### 9.1 事实：两种结果都对

同一份提交、同一套 359 条用例，在两个环境得到两个结果：

| 运行位置 | 环境 | 结果 |
|---|---|---|
| 干净 git checkout | 无 `.env`、无 `.data` 真数据、`TZ=UTC`、有 node | **359 passed / 0 failed** |
| 生产部署目录（容器 `/app`） | 有真实 `.env`（及线上 `.data` 目录）、`TZ=UTC` | **5 failed / 352 passed / 2 skipped** |

`5 + 352 + 2 = 359`，用例集合没有变；差异**不是代码回归**，而是测试默认自己
运行在“干净初始状态”。这 5 条与 §2 的 24 条历史失败**没有关系**，不计入 24。

### 9.2 5 条失败与本地复现的机制

| 序 | 用例 | 部署目录报错首行 | 机制（代码/夹具证据） | 主分类 | 建议 |
|---|---|---|---|---|---|
| P1 | `tests/test_sso.py::test_bind_lifecycle` | `{'moviepilot': {'username': 'admin'}} != {'moviepilot': None}` | `create_app` 的 lifespan 会调 `vault.seed_calibre` / `vault.seed_moviepilot`（`a0236c6:src/seven_deck/main.py:177-190`），用真实 `.env` 的 `MP_USER`/`MP_PASSWORD` 现登一次并把绑定写进**测试自己的临时 vault**；`tests/test_sso.py:25-31` 的 `no_env_tokens` 只清了 emby/abs 的 key，没清 MP 的两个变量 | 测试自身缺陷 | 修测试（隔离夹具） |
| P2 | `tests/test_search.py::test_search_all_keeps_going_when_one_source_fails` | `assert result["count"] == 2` → `assert 1 == 2` | `search_all` 默认 `mode="auto"`，先跑语义检索（`src/seven_deck/search.py:146-169`）；测试只替换了 `SEARCHABLE` 三个假适配器，没关语义路。部署目录配了 `WEKNORA_*` 且索引有数据时，语义命中直接返回，绕开“2 条字面结果”的断言 | 测试自身缺陷 | 修测试（固定 `mode="rule"` 或隔离语义依赖） |
| P3 | `tests/test_bindings.py::test_me_binding_wrong_password_is_401_and_does_not_store` | `assert True is False`（`vault.has(uid, "abs")`） | `create_app` 里 `vault.seed_from_env()`（`a0236c6:src/seven_deck/main.py:1914`）会用真实 `ABS_API_KEY` 给管理员播种；`tests/test_bindings.py:42` 建的第一个用户 `kiwi` 就是管理员（注释写明“第一个账号 = 管理员”），于是“原本没绑 abs”的前提不成立 | 测试自身缺陷 | 修测试（隔离 `.env` 派生配置） |
| P4 | `tests/test_bindings.py::test_admin_can_bind_on_behalf_of_a_member` | `assert True is False`（管理员自己的 emby 被播种） | 同上，真实 `EMBY_API_KEY` 在 `create_app` 时已播种到管理员；测试最后断言“不该顺手把管理员自己也绑上”因此失败 | 测试自身缺陷 | 修测试（隔离 `.env` 派生配置） |
| P5 | `tests/test_ask.py::test_dispatcher_falls_back_to_rules_when_llm_breaks` | `assert 'AI 暂时用不了' in '我是家庭 bot，这是假回答'` | `.env` 配了 `ASK_AGENT` 时，`ask()` 先问 agent（`src/seven_deck/ask.py:683-690`），成功就**不会**走到测试桩住的 LLM 失败分支；测试只桩了 `llm_enabled`/`llm_chat`，没桩 agent 路 | 测试自身缺陷 | 修测试（隔离 agent 配置） |

### 9.3 `.data` 与 `.env`：到底依赖了什么

1. **`.data` 本身：当前夹具已大部分隔离，但仍是潜在雷。**
   `tests/conftest.py:8-22` 的 autouse 夹具把 `DECK_DATA_DIR`、`users.*`、
   `vault._VAULT_FILE`/`_KEY_FILE` 指到 `tmp_path`；`annotations`/`bookmarks`/
   `summaries` 的夹具再各自 patch 自己不隔离的文件。因此这 5 条复现跑完，
   仓库 `.data/` 仍是空的（见 §9.4）。
   但 `annotations._FILE`、`bookmarks._FILE`、`summaries._FILE`、`users._USERS_FILE`、
   `vault._VAULT_FILE` 都是**模块导入时**用 `data_dir()` 算出来的；新加测试或新夹具
   一旦漏 patch，就会直接读写部署目录的真实 `.data`。这是“干净状态”假设的另一半。
2. **`.env`：这 5 条的实际输入源。**
   `config.load_env()`（`config.py:10-24`）在导入时加载 `.env`；`create_app` 与
   lifespan 又用这些值**主动播种**（Emby/ABS key、Calibre/MoviePilot 账号密码），
   `ASK_AGENT`/`WEKNORA_*` 还会切换代码路径。测试把“没有绑定 / 没有 agent /
   没有语义索引”当成默认前提，部署目录里这些前提全不成立。
3. **2 skipped 不是缺覆盖率。** 容器里没有 `node`，`tests/test_web_dom.py:328-330`
   与 `:398-400` 按设计 skip 两条动态 DOM 校验；干净 checkout 里有 node，所以是
   359 passed。这是环境差异，不是测试坏了，但会让两边的“通过数”不可直接比较。
   （implement 节点的沙箱有 `node v22.23.5`，这两条是跑过的，见 §8。）

> 结论：这不是“测试写得全错”，而是**测试把运行环境当成了测试输入**。
> 在部署目录跑 pytest，等于拿线上 `.env`/`.data` 当夹具——“在部署目录跑 pytest
> 会误报”这个陷阱必须写进回归手册。

### 9.4 本地受控复现（不是生产容器实测）

在干净 checkout 上，仅注入“生产形状”的环境变量，并用本地桩服务代替真实
MoviePilot / WeKnora / Hermes（值均为非生产占位，不涉及任何真实凭据）。
桩只实现三条最小契约：MP `POST /api/v1/login/access-token` 回 `access_token`；
WeKnora 列库回 `deck-library`、hybrid-search 回 1 条命中；Hermes 回 SSE
`data: {...}` + `[DONE]`。桩脚本是本次临时文件，未入仓。

```bash
# P1：本地桩 MP，返回 access_token
$ MP_URL=http://127.0.0.1:18899 MP_USER=admin MP_PASSWORD=<占位> \
    .venv/bin/python -m pytest -q tests/test_sso.py::test_bind_lifecycle
...
E       Differing items:
E       {'moviepilot': {'username': 'admin'}} != {'moviepilot': None}
FAILED tests/test_sso.py::test_bind_lifecycle - AssertionError: assert {'abs'...

# P2：本地桩 WeKnora，deck-library 命中 1 条
$ WEKNORA_URL=http://127.0.0.1:18901 WEKNORA_API_KEY=<占位> \
    .venv/bin/python -m pytest -q \
    tests/test_search.py::test_search_all_keeps_going_when_one_source_fails
...
E       assert 1 == 2
FAILED tests/test_search.py::test_search_all_keeps_going_when_one_source_fails

# P3/P4：只给 Emby/ABS 的部署形状 key，不联网
$ EMBY_API_KEY=<占位> ABS_API_KEY=<占位> EMBY_USER_ID=probe \
    .venv/bin/python -m pytest -q tests/test_bindings.py
...
E       AssertionError: assert True is False
E        +  where True = <function has at ...>('u_...', 'abs')
FAILED tests/test_bindings.py::test_me_binding_wrong_password_is_401_and_does_not_store
E       AssertionError: assert True is False
E        +  where True = <function has at ...>('u_...', 'emby')
FAILED tests/test_bindings.py::test_admin_can_bind_on_behalf_of_a_member

# P5：本地桩 Hermes 网关，agent 正常回话
$ ASK_AGENT=family HERMES_GATEWAY_URL=http://127.0.0.1:18900 \
    HERMES_API_KEY=<占位> HERMES_AGENTS='family=家庭助手' \
    .venv/bin/python -m pytest -q \
    tests/test_ask.py::test_dispatcher_falls_back_to_rules_when_llm_breaks
...
E       AssertionError: assert 'AI 暂时用不了' in '我是家庭 bot，这是假回答'
FAILED tests/test_ask.py::test_dispatcher_falls_back_to_rules_when_llm_breaks

# 跑完检查：仓库 .data/ 未被写入
$ ls -la .data
total 0
```

这 5 条与人工在生产目录观测到的 5 条**逐条同名**：P1/P2/P5 的报错与人工描述
同形，P3/P4 复现到同一条断言失败（`True is False`）。但这是机制复现，不是对
生产容器的实测，报告不据此声称“已在生产复验”。

### 9.5 处理建议（本任务不实施）

- **修测试，不 skip。** 这 5 条在隔离环境下都能真实通过，skip 会掩盖“测试依赖
  线上状态”的缺陷。
- 后续单独立项时，最小修法是给 `tests/conftest.py` 加一个 autouse 夹具：
  1. 清空/固定所有从 `.env` 派生的运行配置：`EMBY_API_KEY`、`ABS_API_KEY`、
     `MP_USER`/`MP_PASSWORD`、`CALIBRE_USER`/`CALIBRE_PASSWORD`、`ASK_AGENT`、
     `WEKNORA_*`、`HERMES_*`；
  2. 把所有 `*_url` 指到 `127.0.0.1:9`，包括目前 `no_real_services`
     （`tests/conftest.py:44-60`）漏掉的 `mp_url`、`weknora_url`、`octop_url`、
     `hermes_gateway_url`（现有列表只有 `emby_*`/`abs_*`/`calibre_*`/`qb_url`/`nba_url`）；
  3. `DECK_DATA_DIR` 必须指向 `tmp_path`，并对导入时快照 `data_dir()` 的模块
     统一 patch（`tests/conftest.py:16-21` 已覆盖 users/vault，但
     `annotations._FILE`/`bookmarks._FILE`/`summaries._FILE` 是各测试文件自己 patch 的，
     新测试容易漏）。
- **运行纪律：** 不要在 `/app` 生产目录跑 `pytest`。需要复验时用干净 checkout
  或 CI，并在启动前显式把 `DECK_DATA_DIR` 指向临时目录；这是只读红线的一部分
  （测试可能写 `tokens.json`、`vault.key`、`writes.log`）。
- **可加的启动护栏：** 在 `conftest.py` 里断言 `DECK_DATA_DIR` 是临时目录、
  且未检测到生产 `.env`，否则直接 fail，而不是“跑出一堆假红/假绿”。
- **验收口径：** 同一提交在“干净 checkout”和“带生产形状 `.env` 的 shell”下，
  这 5 条结果必须一致；`.data` 不出现在 `git status`，也不被测试写入。

---

## 10. 结论

1. **24 failed 是历史数字（`609b4e6`），当前基线全绿，不是当前回归判据。**
   `a0236c6` 干净 checkout 为 `359 passed / 0 failed`；`91a18cc` 起这批失败已转绿。
2. 24 条的主分类：环境 3、断言与实现不符 14、测试自身缺陷 1、代码真 bug 5、
   需拍板 1（合计 24；现状：#16 已裁决 A（30 秒单次），见 §5.3）。
3. 已确认代码缺陷 5 个：4 个是失败主因（`/go` 默认秒数、通知铃铛缺失、
   `check_then` 白名单越权、内联 JS 串 `esc()`），1 个由失败输出暴露
   （`emby-music` 重复卡）；全部已在 HEAD 修复并有行级佐证（§5）。
4. 24 这个数字依赖时区；固定 `TZ=UTC` 才是 24，东八区是 23。
5. 当前基线还有另一种“假红”：在**生产部署目录**跑 pytest 是
   `5 failed / 352 passed / 2 skipped`，5 条全部是测试假定 `.env`/`.data` 干净
   导致的误报（§9），不是代码回归；2 条 skip 是容器里没有 `node`。
6. 不要让“24 failed”继续作为当前回归判据；要作为判据，必须同时记录
   `commit + 命令 + 环境 + 失败集合`，并且只在干净 checkout/CI 里跑。

---

## 11. 修订记录

| 版本 | 提交 | 变更 |
|---|---|---|
| v1 | `8682bda` | 首版：24 条逐条归因、五类分类、代码真 bug 单列、当前基线转绿核对、§9 部署目录误报 |
| v2 | 本提交 | 按 review REJECT 的 §8 六条最小修改：①第 16 行补「已裁决 A / 已另开工单」；②§5.3 标题与表改为裁决口径并写明另开工单 #14 / `issue-1796131441688241699`；③§6.5 删除旧的「先定契约再动代码/测试」表述，改为「本工作项不改 handoff.py / 不改测试，代码改动已另开工单」；④行号更正 `emby.py:266→224`、`abs.py:285→366`、`main.py:1717→1675`、`index.html:1817→1818`；⑤`20/19 个 id` 对齐为「20 个（含 `bellBadge`）= 18 个有 0083 §2 依据 + `me` 单列 + `bellBadge` 真回归」；⑥`me` 从「0083 判删引用」中单列。主分类计数与 24 行集合**未改**；`tests/`、`src/`、`web/`、配置、决策记录零改动 |

> 说明：#16 的代码改动（`handoff.py` 的 `REUSE_WINDOW` 60 → 30 秒单次 + 夸克预取白屏）
> 已另开工单 #14 / `issue-1796131441688241699`，**不在本工作项范围**，本工作项未改
> `handoff.py` 或任何测试。

---

## 附录 A：`pytest -q` 原始尾部输出（implement 节点，未加工）

`609b4e6` worktree，`TZ=UTC`，Python 3.12.16：

```text
$ PYTHONPATH="$PWD/src" TZ=UTC /workspace/seven-deck/.venv/bin/python -m pytest -q
....................................................................F..F [ 22%]
.......F.....................F..F...............F..............F........ [ 44%]
.......................................F.F.FF................F.........F [ 66%]
F..................FF...FFFF............................................ [ 88%]
...........FFF..F....................                                    [100%]
...
24 failed, 301 passed, 10 warnings in 24.10s
```

当前基线 `a0236c6`，同一解释器：

```text
$ /workspace/seven-deck/.venv/bin/python -m pytest -q
........................................................................ [ 20%]
........................................................................ [ 40%]
........................................................................ [ 60%]
........................................................................ [ 80%]
.......................................................................  [100%]
359 passed, 10 warnings in 33.43s
```

## 附录 B：`-rf` 失败清单原文（`609b4e6`，`TZ=UTC`）

```text
FAILED tests/test_external_cards.py::test_public_host_only_returns_external_cards
FAILED tests/test_go.py::test_go_renders_countdown - assert '<div class="cnt"...
FAILED tests/test_go.py::test_go_sec_param_clamps - assert 'id="n">5<' in '<!...
FAILED tests/test_mcp.py::test_check_health_tool_uses_display_names - KeyErro...
FAILED tests/test_moviepilot.py::test_bind_moviepilot_and_handoff - Assertion...
FAILED tests/test_normalize.py::test_episode_progress_and_deeplink - Assertio...
FAILED tests/test_notify.py::test_page_has_notification_ui - assert 'onclick=...
FAILED tests/test_pwa.py::test_sw_route_no_cache_and_conservative - Assertion...
FAILED tests/test_pwa.py::test_index_head_has_pwa_tags - assert "serviceWorke...
FAILED tests/test_pwa.py::test_sw_icons_match_manifest - IndexError: list ind...
FAILED tests/test_reminders.py::test_parse_relative_minutes - AssertionError:...
FAILED tests/test_search.py::test_emby_search_hit_movie - AssertionError: ass...
FAILED tests/test_search.py::test_emby_search_raises_on_auth_failure - Failed...
FAILED tests/test_search.py::test_abs_search_raises_when_every_library_fails
FAILED tests/test_sso.py::test_check_then_guard - AssertionError: assert '/' ...
FAILED tests/test_sso.py::test_ticket_roundtrip_and_replay_and_expiry - Faile...
FAILED tests/test_sso.py::test_bind_lifecycle - AssertionError: assert {'abs'...
FAILED tests/test_sso.py::test_bind_calibre_and_handoff - AssertionError: ass...
FAILED tests/test_sso.py::test_handoff_ticket_flow - AssertionError: assert F...
FAILED tests/test_sso.py::test_handoff_emby_helper_writes_credentials_blob -...
FAILED tests/test_web_dom.py::test_every_getelementbyid_target_exists - Asser...
FAILED tests/test_web_dom.py::test_token_panels_do_not_share_elements - Asser...
FAILED tests/test_web_dom.py::test_no_html_only_escaper_in_js_string_slot - A...
FAILED tests/test_web_dom.py::test_brief_sits_at_the_page_end - ValueError: s...
```

`TZ=Asia/Shanghai` 时报错列表少一条（`test_parse_relative_minutes` 转绿）：

```text
23 failed, 302 passed, 10 warnings in 24.70s
```

## 附录 C：每条报错首行（`-rf --tb=line` 原样，行号来自 `609b4e6`）

```text
tests/test_external_cards.py:40: AssertionError: assert {'emby', 'emb...r', 'tingshu'} == {'abs', 'cali...mby', 'music'}
tests/test_go.py:20: assert '<div class="cnt" id="n">5</div>' in '<!DOCTYPE html>...'
tests/test_go.py:111: assert 'id="n">5<' in '<!DOCTYPE html>...'
tests/test_mcp.py:191: KeyError: 'Emby'
tests/test_moviepilot.py:67: AssertionError: assert {'username': 'admin'} is True
tests/test_normalize.py:47: AssertionError: assert False
tests/test_notify.py:233: assert 'onclick="openNotif()"' in '<!DOCTYPE html>...'
tests/test_pwa.py:48: AssertionError: assert 'no-store, no...te, max-age=0' == 'no-cache'
tests/test_pwa.py:81: assert "serviceWorker.register('/sw.js')" in '<!DOCTYPE html>...'
tests/test_pwa.py:95: IndexError: list index out of range
tests/test_reminders.py:26: AssertionError: assert (False or '+08:00' in '2026-10-24T12:10:00+00:00')
tests/test_search.py:59: AssertionError: assert 'https://emby...rverId=d31809' == 'https://emby...-37875_d31809'
tests/test_search.py:229: Failed: DID NOT RAISE <class 'seven_deck.adapters.base.SearchError'>
tests/test_search.py:235: Failed: DID NOT RAISE <class 'seven_deck.adapters.base.SearchError'>
tests/test_sso.py:111: AssertionError: assert '/' == '/audiobookshelf/'
tests/test_sso.py:126: Failed: DID NOT RAISE <class 'ValueError'>
tests/test_sso.py:259: AssertionError: assert {'abs': None,...e': None, ...} == {'abs': False...': False, ...}
tests/test_sso.py:283: AssertionError: assert {'username': 'kiwi'} is True
tests/test_sso.py:335: AssertionError: assert False
tests/test_sso.py:368: assert ('"etok"' in '<!doctype html>...' and 'e.ConnectionMode=1' in '...')
tests/test_web_dom.py:58: AssertionError: JS 在取页面上没有的 id：['accMsg', 'bellBadge', 'bindList', 'bmWho', 'bov', 'btnAdmin', 'btnLogin', 'btnUsers', 'ext', 'groups', 'me', 'meName', 'pagenote', 'pages', 'pwNew', 'pwOld', 'rdcard', 'rdmore', 'rdnote', 'snote']
tests/test_web_dom.py:72: AssertionError: 找不到函数 loadTokens
tests/test_web_dom.py:122: AssertionError: 内联事件属性里用 esc() 喂 JS 串——单引号不被转义，能把串截断（decisions/0055）。改用 jsq()：[(2194, "'${esc("), (2194, "'${esc(")]
tests/test_web_dom.py:173: ValueError: substring not found
```

> 说明：以上 `tests/...:行号` 是 `609b4e6` 的**测试文件**行号（报错位置）；
> §2、§5 里的 `文件:行` 是**实现代码**行号。两者不是一回事，不要混用。

## 附录 D：`test_check_then_guard` 的越权实证（`609b4e6` 实跑）

在 `609b4e6` worktree 里直接调被测函数，不经过测试文件：

```text
$ PYTHONPATH="$PWD/src" /workspace/seven-deck/.venv/bin/python - <<'PY'
from seven_deck import handoff
print('default(abs):', repr(handoff.check_then('abs','')))
for p in ('/api/users','/etc/passwd','//evil.example/x','/%2e%2e/api/users'):
    try:
        print(p, '-> ALLOWED', handoff.check_then('abs', p))
    except Exception as e:
        print(p, '-> rejected', type(e).__name__, e)
PY
default(abs): '/'
/api/users -> ALLOWED /api/users
/etc/passwd -> ALLOWED /etc/passwd
//evil.example/x -> ALLOWED //evil.example/x
/%2e%2e/api/users -> ALLOWED /%2e%2e/api/users
```

同一段脚本在 `a0236c6`：

```text
default(abs): '/'
/api/users -> rejected ValueError 跳转目标不属于这个应用
/etc/passwd -> rejected ValueError 跳转目标不属于这个应用
//evil.example/x -> rejected ValueError 跳转目标不属于这个应用
/%2e%2e/api/users -> rejected ValueError 跳转目标不对
```

## 附录 E：`emby-music` 重复卡对健康探测的实际影响（`609b4e6` 实跑）

```text
$ PYTHONPATH="$PWD/src" /workspace/seven-deck/.venv/bin/python - <<'PY'
from seven_deck.registry import load_services, health_targets
from collections import Counter
svcs = load_services(); t = health_targets()
names = {c.id: c.name for c in svcs}
mapped = [names.get(sid, sid) for sid in t]
print("services:", len(svcs), "targets:", len(t),
      "mapped keys:", len(set(mapped)), "total:", len(mapped))
print("dup:", [k for k,v in Counter(mapped).items() if v>1])
print("music url:", [(c.id, c.url, c.name) for c in svcs if c.name=="音乐"])
PY
services: 40 targets: 30 mapped keys: 29 total: 30
dup: ['音乐']
music url: [('music', '/music', '音乐'), ('emby-music', '/music', '音乐')]
```

即：30 个探测目标按显示名建映射后只剩 **29** 个 key，`music` 与 `emby-music`
互相覆盖——这正是 0083 §5 记录的“30 个探测目标只剩 29 条结果”。

## 附录 F：provenance 与可复核清单

| 项 | 值 |
|---|---|
| 取证提交 | `609b4e6af6810346ca79a4851e765d7c024899db` |
| 当前基线 | `a0236c68d5e23a376102d9b7b6387bc938aa8e84`（`feature/requirement-9-20261201-1848`） |
| 转绿提交 | `91a18cc`（0083 整修随此提交进入仓库，实测 `359 passed`） |
| 历史基线用例数 | 325（24 failed + 301 passed） |
| 当前基线用例数 | 359（全绿）；两套集合不同，不可直接比通过率 |
| 复现 worktree | `git worktree add <tmp> 609b4e6`，跑完 `git worktree remove`，未写入仓库 |
| 本轮仓库改动 | **仅本文件**（`spec/recon/pytest-baseline-24.md`）；`tests/`、`src/`、`web/`、`pyproject.toml`、`uv.lock`、`spec/decisions/` 零改动 |
| 凭据 | 报告只写变量名与 `<占位>`；未读取、未打印任何真实凭据 |
| 未验证 | 真实 Emby 对账、多账号隔离、375px 版式、生产容器 `/app` 直接复跑 |
