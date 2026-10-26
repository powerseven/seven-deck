# 0058 · 窄屏版式：问句框换行、播放条两行、弹层竖排

日期：2026-10-26 状态：已实施，待部署（测试 305 → 308）
前置：[0057](0057-magazine-frontend.md)（这一版改出来的版式；窄屏断点 680 也是它定的）

## 背景

0057 上线后用户反馈：**手机上整页不能自适应，要左右拉，比如播放条。**

先量了一遍。本机没有真手机，而 headless Chrome 的窗口**最小就是 500 CSS px**
（请求 400 拿到 `innerWidth=500`），所以桌面浏览器里把窗口拖窄**复现不出来**。
用 iframe 搭了个真视口：`width="360"` 的 iframe 里 `innerWidth` 就是 360，
媒体查询按 360 算，`position:fixed` 也贴着 iframe 的视口——这才量到了真相：

```
{"vw": 360, "docSW": 414,
 ".irow w=300 sw=384", "#ask w=149 minw=auto", "#askSend x=384 w=30"}
```

**罪魁不是播放条，是问句框。** 360 宽的视口里文档被撑到 414：
`.irow` 里「星标 + 输入框 + 问谁的选择框（118px）+ 两个 30px 按钮 + 四道 10px 间隙」
横着放不下；输入框是 flex 子项，`min-width` 默认 `auto`，被内容顶到 149px
不让缩，于是这一行有 384px 的固有宽度，把 `.ibox`（300）、`.intent`、整页一路撑开。
390 宽下同样溢出——这不是「小屏才有的边角」，是两个常见宽度都中。

播放条的问题不是横向溢出（`.rbar` 有 `flex-wrap:wrap`，位置又是 `left:0;right:0`），
而是**换得难看**：中段 `min-width:180px` 和三键、四个功能钮抢位置，
一换行就变成「三键 + 标题」一行、「滑杆 + 四个钮」一行，滑杆只剩半截宽。

## 决定

### 1. 问句框：允许换行，输入框允许收缩；窄屏下按钮落到第二行

```css
.irow{display:flex;align-items:center;gap:10px;flex-wrap:wrap;row-gap:8px}
.irow input{flex:1;min-width:0;...}
@media(max-width:680px){
  .irow input{flex:1 1 60%}
  #askClear{margin-left:auto}
}
```

`flex-wrap` + `min-width:0` 是修根因的两条：前者让放不下的东西去下一行，
后者让输入框在 300px 的盒子里真的能缩到 0。窄屏里输入框以 60% 为基准，
星标与输入框占满第一行，第二行左边是「问谁」、右边是清空与发送
（`#askClear{margin-left:auto}` 把两个按钮并到右侧）。

### 2. 播放条：窄屏下标题与滑杆独占第一行，第二行左播放键、右功能键

```css
@media(max-width:680px){
  .rbar{gap:8px 10px}
  .rbar .rb-mid{order:-1;flex:1 1 100%;min-width:0}
  .rbar .rb-ctl{margin-right:auto}
  .rbar input[type=range]{margin:7px 0 3px}
  .rb-q,.rb-lyr{bottom:calc(148px + env(safe-area-inset-bottom))}
  body.rb-on .wrap{padding-bottom:calc(200px + env(safe-area-inset-bottom))}
}
```

- 中段 `order:-1` + `flex:1 1 100%`：标题、副标题、滑杆、两端时间占满第一行。
  滑杆拿到整行宽（手机上好按），`min-width:0` 替换掉原来的 180px 下限。
- `.rb-ctl{margin-right:auto}`：第二行三键贴左、词/队列/历史/收起贴右，
  中间空出来的地方不再被 `gap` 平均分配。
- 队列与歌词面板的 `bottom` 从 86px 改成 **148px**：实测窄屏播放条高 139px，
  148 = 139 + 9px 间距，面板刚好悬在条子上方，不盖住滑杆。
- 条子变高后，页脚会被盖住。`rbOpen()` / `rbClose()` 给 `<body>` 加/去
  `rb-on`，窄屏里 `.wrap` 的下边距从 58px 加到 200px；收起后复原。
  没用 `:has(#rbar.on)`：那要 Safari 15.4+，而这里一行 class 就够了。

### 3. 弹层：标题说明另起一行；成员卡三列改竖排

- 「成员管理 / 谁在用 / 我的账号」三个弹层的标题行加了 `pal-h`，
  说明文字是 `.sub`。窄屏里 `flex-wrap:wrap` + `.sub{flex:1 1 100%}`，
  说明从「挤在标题右边折三行」变成标题下面一段。
- 成员卡里 Emby 账号 / 有声书账号 / 重置密码原本是写死的三列
  （`grid-template-columns:1fr 1fr 1fr` 在 JS 模板的内联样式里）。
  把这三列的样式搬进 `.u-grid` 类，窄屏里改成 `1fr`：选择框与密码框各占整行，
  「管理员缺省（自己看）」不再被截成「管理员缺省…」。

## 被否方案

- **整页允许横向滚动**（`overflow-x:auto`）：把版式错误变成"能看的错误"。
  手机上横向拖动本身就难用，页脚与右栏还会跑到屏幕外。
- **靠缩小字号/间隙硬塞进一行**：360 下要塞进 384px 的固有宽度，
  得把输入框压到 80px 上下、按钮缩到 24px——低于可点面积，320 宽照样溢出。
- **窄屏隐藏「问谁」选择框**：它是问句的去向，藏起来等于砍功能。
  第二行放得下，没必要。
- **用 JS 量宽度再改结构**：这一页是手写单文件，版式问题应该由 CSS 解决；
  加一段 resize 监听只会多一个和窗口尺寸赛跑的状态。
- **`:has()` 控页脚留白**：见上，Safari 15.4 之前的设备会继续被盖住。
- **播放条在中段里藏掉副标题/时间**：能省 30px 高度，但播放条本来就是
  「一眼知道在放什么、放到哪」，副标题与总时长是这条信息的另一半。

## 后果

- 320 / 360 / 390 三个宽度下，首页、播放条（开着）、队列、问句对话、
  成员管理、应用绑定、发布页面、发布令牌、命令面板、登录页：
  `document.scrollWidth` 都等于 `innerWidth`，没有横向拖动。
  量法是 iframe 真视口（360/320）+ 与上面同一段 `getBoundingClientRect` 扫描；
  截图用 headless Chrome 拍 iframe 页面（`--window-size=392,…`），肉眼复核过
  问句框两行、播放条两行、队列悬空 9px、成员卡竖排。
- 唯一还会横向滚的是问句回答里的封面横条（`.cards{overflow-x:auto}`）——
  那是**条内滚动**，文档宽度仍是视口宽；截图里第三张卡露出一角，是刻意的。
- 1200 宽的桌面版没有变化：两条断点规则都在 `@media(max-width:680px)` 里；
  `.u-grid` 的值与原内联样式一致；截图复核过首页与播放条。
- 新增 `tests/test_web_mobile.py` 3 条（`flex-wrap` / `min-width:0`、
  窄屏块里的播放条与弹层规矩、`rb-on` 的加与去），基线 305 → 308。
  这类测试只能守住"规矩还在"，守不住"看起来对"——后者靠上面那次测量与截图。
- 没做：iOS Safari 真机（本机没有）、横屏（740×360 未单独验）、
  应用绑定里两个输入框并排的竖排化（360 下仍可用，320 下偏窄）。
