# 0050 · 播放器解析接口的出门形状：上游地址与令牌不再交给浏览器

日期：2026-10-25 状态：已实施
前置：[0039](0039-inpage-player.md)（页面内播放器）、[0005](0005-internal-vs-public.md)（取数地址与输出地址分开）

## 背景

0039 的承诺写在 `player.py` 头上：「上游令牌永远不出后端」。取流那条路
（`/api/player/<src>/<ref>/<index>` → `player.stream`）确实做到了——走 deck 代理、
`X-Emby-Token` 头、Range 原样搬，H89 验的就是这条。

但**解析那条路漏了**。`/api/player/<src>/<ref>` → `player.resolve` 把适配器
`audio_item()` 的返回值原样 `JSONResponse` 出去，而那个形状是给后端自己取流用的：

- `auth`：`{"Authorization": "Bearer <ABS_API_KEY>"}`（`adapters/abs.py`）——管理员的长期令牌；
- `tracks[].url`：Emby 那条是 `<EMBY_URL>/Items/<id>/Download?api_key=<EMBY_API_KEY>`
  （`adapters/emby.py`）——**密钥拼在 query 里**；ABS 那条是 `<ABS_URL>/api/items/<id>/file/<ino>`。

两个后果，第二个是顺带发现的：

1. 路由上只有 `_current_user`，没有管理员校验，所以**任何一个登录的家庭成员**
   都能从响应体里读到管理员的 ABS / Emby 密钥——等于拿到整个媒体库的管理员权限，
   能改任何人的进度、动任何条目；
2. 那两个 url 用的是 `*_URL`（内网），按 0005 本来就不该出现在给浏览器的输出里；
   外网根本打不开。页面实际没用它们（`AUD.src` 一律自己拼 `/api/player/...`），
   所以一直是「既漏密钥、又是死字段」。

266 个测试全绿没拦住：`tests/test_player.py` 断言了 `auth` 与 `tracks[].url`
的**内容正确**（那是直接测适配器），但没有一条断言 resolve 的响应里**不含**它们。

## 决定

1. `player.resolve()` 出门前过一道 `_public_item()`，**白名单**挑字段：
   - 条目级只留 `total` / `current_sec` / `can_sync`；
   - 轨道级只留 `index` / `dur` / `arr`（页面用到的全部：编号、每轨起点、时长）。
2. 白名单而不是黑名单：适配器以后多返回一个带密钥的字段，不会跟着漏出去。
   这次事故本身就是「原样转发」造成的，黑名单只是在同一个坑边上再画一条线。
3. `stream()` 不受影响：它自己再问一次适配器，拿到的仍是完整形状（含 `auth` 与
   上游 url）。削字段只发生在 HTTP 响应这一层。
4. `resolve()` 不再原地改适配器返回的 dict（原来是 `item["ok"] = True`），
   改成在新 dict 上加 `ok`——适配器给的对象不该被胶水层写脏。

## 被否方案

- **在适配器里就不返回 `auth`/`url`**：`stream()` 要用它们取流，拿掉就得让
  glue 层自己重新拼上游地址和令牌，那正是 0039 要避免的（协议字段跑出适配器）。
- **黑名单删两个字段**（`del out["auth"]`、`del t["url"]`）：今天等价，但下次
  适配器加字段就再漏一次；而且它把「哪些能出门」的判断留在读者脑子里。
- **把 `tracks[].url` 改写成 `/api/player/<src>/<ref>/<index>`**：页面已经自己拼
  这个地址了（`web/index.html` 的 `rbPlay`），再发一份是冗余，还多一处要保持同步。
- **给 `/api/player/<src>/<ref>` 加管理员校验**：治不了病——家人本来就该能播，
  问题是响应体里多了不该有的东西，不是谁在问。

## 后果

- `/api/player/<src>/<ref>` 的响应体变小，`auth` 与 `tracks[].url` 消失。
  **页面零改动**：前端从来没读过这两个字段。
- 家庭成员再也拿不到管理员密钥；内网地址也不再出现在公网响应里。
- 测试基线 266 → 268（删掉 1 条 `test_resolve_passthrough_payload`——它断言的
  「原样转发」正是要改掉的行为；新增 3 条：abs 削字段、emby 削 `api_key`、
  走真路由断言响应体不含密钥）。三条都在未打补丁时验过会红。
- **遗留（另开记录）**：`resolve(ref, episode_id)` 支持播客单集，但
  `stream(source, ref, index)` 的路由 `/api/player/<src>/<ref>/<index>` 没有
  episode 参数，内部调的是 `audio_item(ref)`（整本）。单集与整本的轨道编号不同源，
  播客单集经代理取流可能拿到另一集的字节。这是 0039 就有的形状不一致，
  与本条无关，改它要动路由签名与页面拼地址的地方。
