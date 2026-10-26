# 0051 · `/go` 启动页的 href 要转义：deck 源上唯一的反射型注入口

日期：2026-10-25 状态：已实施
前置：[0047](0047-go-launcher.md)（外链启动页）、[0048](0048-page-publishing.md)（发布页的 sandbox CSP）

## 背景

0047 的 `/go` 是一页倒数启动页：人先看清「要开去哪儿」，再数 5 秒自动跳。
它有两个性质叠在一起，使得这一处转义是**唯一**的防线：

1. **没有登录门**（外网收藏、扫码、AI 给的外链都要能直接开），所以任何拿到
   链接的人都能让这页渲染自己给的内容；
2. **deck 源上没有 CSP**。全站只有 `/pub/<slug>` 带 CSP，而且是 0048 那套
   `sandbox allow-scripts`（不给 `allow-same-origin`，发布页在独立源里跑）。
   `/go` 直接跑在 deck 自己的源上，没有任何头兜底。

而这一页的 HTML 是 f-string 拼的。其余插值都转义过了——`<title>`、`h1`、
`.sub` 三处 `html_escape(shown/url)`，JS 里的 `const TARGET` 用
`json.dumps(url).replace("<", "\\u003c")`。**只有 href 漏了**：

```python
<div class="row"><a class="g" href="{url}">立即打开</a>
```

`url` 是 query 参数原样进属性。0047 的校验只挡了三样（非 http(s)、纯 IP、
内网/局域网域名），用的是 `urlparse` 的 `scheme` 与 `hostname`——**path 与
query 部分完全不受约束**，一个 `"` 就住在那儿。实测：

```
GET /go?url=https://evil.example/" onmouseover="alert(document.cookie)
→ 200，锚标签属性被打断，多出一个 onmouseover 事件处理器
```

后果按 deck 自己的接口算，不是「弹个框」这么轻：注入的脚本跑在 deck 源上。
会话 cookie 是 `httponly=True`，读不到，但**同源 fetch 会自动带上它**，所以
脚本能以受害者的身份调任何 `/api/...`。其中最要命的是 `POST /api/tokens`
——它在响应体里返回明文 `deck_` 个人令牌，等于把一次性注入换成了
**长期访问**，退出登录也还在。写类接口（标记已看、收藏、暂停做种、加容器）
同样都能替受害者按下去。

改之前 268 个测试全绿也没拦住：`tests/test_go.py` 只测了「倒数页渲染出来了」
和「坏 url 被拒」，没有一条喂带引号的 url 去看属性会不会被打断。

## 决定

1. href 改成 `href="{html_escape(url)}"`。`html_escape` 是文件顶部已有的
   `from html import escape as html_escape`，默认 `quote=True`，会转
   `& < > " '`——正是属性上下文需要的全集。
2. 只动这一个 sink，不动 0047 的校验规则。校验的职责是「只放行外部网页」，
   转义的职责是「不管放行什么，都别打断 HTML」。两件事不该互相顶替。
3. 自动跳那条路（`location.assign(TARGET)`）不用改：`TARGET` 本来就过了
   `json.dumps` + `<` 转义，注入不进去。
4. 顺手修掉一条**假绿测试**：`test_go_renders_countdown` 原来断言
   `"10" in r.text`，而 0047 的默认倒数早改成 5 秒了——它命中的是 CSS 里的
   `padding:10px`。现在断言 `<div class="cnt" id="n">5</div>`，是真在测倒数。

## 被否方案

- **给 `/go` 加 CSP**（nonce + `script-src 'nonce-...'`）：能挡住内联事件处理器，
  但该做的那条（安全头中间件）要覆盖全站每个 `HTMLResponse`，而 `/go` 自己就带
  内联 `<style>` 和倒数 `<script>`，得上 nonce 才不被自己挡死。**转义是 sink 上的
  修复，CSP 是纵深防御**——后者值得做（见 0050 之后的安全头那一条），但拿它替代
  转义就是让「唯一防线」变成「唯一防线加一层没验过的配置」。
- **在校验里拒掉含 `"` `<` `>` 的 url**：又是黑名单。今天这三个字符够，明天
  有人用单引号属性或 `javascript:` 变体就得再补；而且它改的是 0047 已经写进记录
  对外说好的规矩（「只跳 http(s) 外部域名」），把一个输出问题伪装成输入问题。
- **href 不写在服务端，改成 JS 里 `a.href = TARGET`**：DOM 属性赋值确实不受
  HTML 注入影响。但「立即打开」这个按钮就成了脚本的产物——脚本一报错按钮就没了，
  而 `/go` 存在的全部意义就是当一块**简单、必然渲染出来**的中转页。
- **把整个 url 百分号编码再塞进 href**：会二次编码（`%` → `%25`），带 query 的
  正常网址直接跳错。这页的职责就是把 url 一字不改地交出去。
- **给 `/go` 加登录门**：治不了病。登录的家人一样会被伪造的链接打到；而且
  0047 要它当分享链接和扫码落点，加门就把用法砍了。

## 后果

- 带 `&` 的正常网址在 href 里写成 `&amp;`——这是**正确的 HTML**，浏览器解析
  属性时会还原，跳转目标一字不差。新增的
  `test_go_normal_url_with_query_survives_escaping` 用一条多参数网址钉住了这件事，
  免得以后有人「顺手优化」把转义去掉。
- 页面零改动：`web/index.html` 的 `palGo()` 只是拼 `/go?url=...`，不解析这页。
- 测试基线 268 → 271（新增 3 条：href 被打断成事件处理器、`<script>` 能 breakout、
  正常 query 网址转义后仍可用）。红绿都验过：`git stash push src/seven_deck/main.py`
  后前两条立刻红，`stash pop` 后全绿；第三条两个方向都绿，它是回归护栏。
- **遗留（不在本条范围内）**：`_go_page(text)` 也是 f-string 拼 HTML，`text` 不转义。
  今天所有能走到它的消息都是**固定串**（`handoff.consume` 的九种 ValueError 全是
  常量，不反射票据内容）、配置值或异常类型名，**没有一条带外部可控输入，所以现在
  打不进去**。但这是个裸露的 sink：哪天有人把上游响应文本写进 `VaultError`
  （`vault.py:328` 已经在拼 `{exc}`），就又是一处。真要收口，该做的是把 main.py 里
  这几页 f-string HTML 换成模板层或统一的转义助手，而不是再补一个 `html_escape`。

## 后续（2026-10-26）

本条的第一条前提是"deck 源上无 CSP，转义是唯一防线"。这一半已经不成立了：
[0055](0055-security-headers.md) 给全站发了 CSP。**但结论没变**——
因为前端是一整页手写内联 JS（硬规则 1：无构建链），`script-src` 必须留
`'unsafe-inline'`，内联事件属性（`onclick="..."`）照样跑，
所以这条 CSP **挡不住本条修的那类注入**。转义仍然是唯一防线，
0055 只是把"从外部域拉脚本""把 deck 套进 iframe"这两件事挡住了。

同一批里还收掉了 0054 留下的那一处同源问题：页面 `esc()` 不转单引号，
而它被用在 8 处内联事件属性的 JS 串参数位上。用 Node `vm` 模拟浏览器的
两步解析实测过：成员名叫 `x');alert(1)//`（14 字，在 `add_user` 的 20 字
上限内）时 `alert(1)` **真的会执行**；叫 `O'Brien` 时 `onclick` 直接解析失败、
删除按钮点了没反应。已在 0055 里加 `jsq()` 收口。

本条上面那个 `_go_page(text)` 的裸露 sink **仍未修**，理由与当时相同：
今天没有一条能走到它的消息带外部可控输入。
