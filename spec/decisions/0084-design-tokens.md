# 0084 · 设计令牌层（web/tokens.css，只定义不引用）

日期：2026-12-01 状态：已实施（只新增文件，无引用、无运行时效果）
前置：[0057](0057-magazine-frontend.md)（前端版式与色板：变量名一个不改，只换值）、[0054](0054-token-panel-id-collision.md)（单文件前端的 DOM 不变量）

## 背景

四页——`web/index.html`、`web/music.html`、`web/admin.html`、
`infra/web-front/static/folio/index.html`（book 域，见 [0069](0069-foliate-reader-for-calibre.md)）——
各自硬编码颜色、字号、间距、圆角。按「颜色类属性里的十六进制」口径统计
（正则 `(?:color|background|border[a-z-]*|box-shadow|fill|stroke|outline|text-shadow|accent-color)\s*:\s*([^;}]+)`
捕获值里逐次计数 `#[0-9a-fA-F]{3,8}`），四页合计 **55 处**（index 19 / music 18 / admin 12 / folio 6）；
同一批文件全量 `#hex` 计数为 **139 处**（56/34/24/25）。两个口径都远超任务书的「40+ 处」。

> 上游 clarify 记的是「49 处（19/14/12/4）」。该分解在本仓库用多种单一口径都复现不出来
> （按属性边界收紧后为 15/18/7/6=46，只数 `color`/`background` 为 19/18/9/6=52），
> 故此处改写为可复跑的数字，复跑命令见本节末。

复跑命令（在仓库根目录）：

```bash
.venv/bin/python - <<'PY'
import re, pathlib
pages = ['web/index.html','web/music.html','web/admin.html',
         'infra/web-front/static/folio/index.html']
hexpat = re.compile(r'#[0-9a-fA-F]{3,8}\b')
prop = re.compile(r'(?:color|background|border[a-z-]*|box-shadow|fill|stroke'
                  r'|outline|text-shadow|accent-color)\s*:\s*([^;}]+)', re.I)
for p in pages:
    t = pathlib.Path(p).read_text(encoding='utf-8')
    print(p, 'color-prop-hex', sum(len(hexpat.findall(m.group(1))) for m in prop.finditer(t)),
          'all-hex', len(hexpat.findall(t)))
PY
```

输出：`19/56`、`18/34`、`12/24`、`6/25`。

更麻烦的是四页是**四套色板、四套变量名**：

| 页面 | 背景 | 文字 | 强调 | 变量名 |
|---|---|---|---|---|
| `web/index.html` | `#f2f4f6` | `#101419` | `#2f4bb8` | `--bg` / `--tx` / `--acc` |
| `web/music.html` | `#f6f6f8` | `#17181c` | `#6c5ce7` | `--bg` / `--txt` / `--accent` |
| `web/admin.html` | `#faf9f7` | `#1a1a1a` | （无） | `--bg` / `--tx` |
| `book`(folio) | `#f7f4ee` | `#22201d` | `#0f766e` | `--bg` / `--fg` / `--accent` |

改一处主题要改四处，容易漏改、容易不一致。这是当前最大的样式维护成本。

## 决定

新增 **`web/tokens.css`**，一个 `:root` 块、恰好 24 个自定义属性，**只定义、不引用**：

- 颜色 7：`--color-bg` / `--color-text` / `--color-border` / `--color-accent` /
  `--color-success` / `--color-warning` / `--color-danger`
- 字号 5：`--font-size-xs|sm|base|lg|xl` = `11/12/14/17/23px`
- 间距 8：`--space-1..8` = `4/6/8/10/12/16/24/32px`
- 圆角 4：`--radius-sm|md|lg|full` = `6/8/12/999px`

四条硬约束：

1. **只新增，不修改**。`git diff --name-status` 只有 `A` 行；四个页面、`web/sw.js`、
   `infra/web-front/nginx.conf`、`src/` 一个字节都不动。
2. **不引入引用**。不加 `<link rel="stylesheet" href="/tokens.css">`、不加 `@import`、
   不改 CSP、不改 SW 预缓存清单。全仓 `grep 'tokens.css' web src infra tests` 必须为空。
3. **只用四个新前缀**，不定义裸名。尤其 `--radius` 已被 `web/music.html:13` 占用（`14px`），
   所以圆角只写 `--radius-*`；`--bg` / `--tx` / `--txt` / `--fg` / `--acc` / `--ok` / `--warn` / `--bad`
   等既有名一律不碰、不重定义。
4. **只含 `:root`**。没有选择器、`@media`、`@supports`、`html[data-theme=…]`、`url(...)`，
   块内只有 `--name: value;`。UTF-8、无 BOM、LF、末尾单换行。

取值全部从 0057 与现有页面实测分布标定，不是拍脑袋：颜色取 0057 的纸/墨/线/藏青/成功/警告/危险；
字号与间距取四页最高频档位（5 档字号精确命中约 42%，±1px 内约 93%；8 档间距精确命中约 57%）。
文本类令牌按 WCAG 相对亮度公式实算均 ≥ 4.5:1（`--color-text` 16.76:1、`--color-accent` 6.76:1、
`--color-success` 4.85:1、`--color-warning` 5.38:1、`--color-danger` 5.93:1）；
`--color-border` 与 0057 既有 `--line` 同值（`#d8dde5`），**只用于 1px 分隔线**。
现有页面里同值的 `var(--line)` 也用在 `.health` / `.iconbtn` / `.ibox` 等**控件描边**上，
那类边界的对比度是 1.36:1（对白）/ 1.24:1（对纸），低于 WCAG 1.4.11 对非文本 UI 组件边界的 3:1。
所以迁移时**不要**把控件描边接到 `--color-border`：本层只提供一档分隔线色，
控件描边需要另立 `--color-border-strong` 并单独验对比度（本步不做，见「后续」）。

服务方式不变：`src/seven_deck/main.py` 已把整个 `web/` 挂在 `/`，新文件自动以
`GET /tokens.css`（`text/css; charset=utf-8`，带 0055 的 CSP 与 `nosniff`）提供，不需要改任何 Python 代码。
文件里只有颜色与尺寸，不含任何密钥、地址或内网信息——这是它能放在公开静态目录的前提。

## 为什么这一步不改四页

- 0057 明令「变量名一个不改，只换值」。四页的 `--bg` / `--tx` / `--txt` / `--fg` 正被 JS 模板与
  内联 `style="..."` 引用（`grep 'var(--'` 数百处）。直接改名会让那些行当场变透明或黑字。
- 一次性把四页换成新令牌，等于把「引入词汇表」和「迁移全部样式」压成一个不可回滚的改动，
  无法单独验证任何一步。令牌层先独立存在，页面逐个迁移，每页一次可回滚的改动。
- 本步产物在页面上**看不到任何变化**，这是预期，不是缺陷；因此视觉验收、375px 版式验收都不适用于本步。

## 被否方案

- **直接引入 Tailwind / Sass / 任何构建链**：违反 AGENTS.md 硬规则 1（一个进程、无 Node 构建链、
  前端是原生 HTML/CSS/JS），且会引入编译产物与第二套工具链。
- **直接把四页变量名统一成一套**：破坏 0057，且会打断页面里大量 `var(--…)` 引用，
  风险是整页变色/变透明，不是样式微调。
- **一步到位做含暗色的完整主题系统**：任务限定本步「只含 `:root`」；四页暗色策略还各不相同
  （index 用 `html[data-theme="dark"]`、music 用 `:root[data-theme="dark"]`、
  login 用 `@media (prefers-color-scheme: dark)`、folio 由 JS 切 `THEMES`），
  统一暗色必须先定「`data-theme` 与系统偏好谁优先」，须另开一条记录。
- **只写注释、不建变量**：无法被任何页面引用，等于没做。
- **在 `index.html` 的 `<style>` 里就地加变量**：只服务一页，其余三页仍要各自维护，没解决根因；
  而且那会修改现有文件，违反本步「只新增」。

## 后续（本步不做）

- 暗色令牌覆盖层（`html[data-theme="dark"]` / `prefers-color-scheme`）另开记录。
- 控件描边色 `--color-border-strong`：现有 `--line2 #c3cbd7` 对白也只有 1.63:1，
  要达 WCAG 1.4.11 的 3:1 必须换更深的值，会改变现有观感，须单独决策并做视觉对比。
- 四页逐页迁移到令牌：每页一次改动、一次视觉对比，取舍（尤其字号 5 档只覆盖约 42%）必须写进届时的记录，
  不许在迁移时「顺手调字号」。
- `web/diet-report.html`（零变量、43 处硬编码色值）、`web/login.html`、`web/settings.html`
  尚未纳入，需另开条目。
- folio 页同目录 `vendor/` 下是第三方 foliate-js（MIT），将来迁移只能动自建部分的 `<style>`。
