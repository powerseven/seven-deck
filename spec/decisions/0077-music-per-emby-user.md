# 0077 · 音乐页按 deck 登录人取 Emby 账号的视角

日期：2026-11-12 状态：已实施
前置：[0072](0072-music-page.md)、[0011](0011-multi-user.md)（多用户绑定）、[0074](0074-favorites-recent.md)

## 背景

0072 的音乐页所有请求都用 `.env` 里的缺省 Emby 账号（`EMBY_USER_ID`），
等于全家共用一个「管理员视角」：谁登录 deck 看到的都是同一份库、同一份
最近播放，Emby 里各自的播放记录、收藏、可见库都用不上。

deck 本来就支持「每个成员绑定自己的 Emby 账号」（0011：`bindings.emby`
存的是 Emby 用户 id），首页续播也是按这个 id 取数的（`Adapter.user_id()`）。

## 决定

1. **浏览接口按人取数**：`music_albums / music_artists / music_album /
   music_artist_albums / music_search` 增加可选 `user_id` 参数，
   内部 `uid = user_id or settings.emby_user`；所有 `UserId` 参数都换成它。
   绑定了本人 → 用本人 id；没绑定 → 退回缺省账号（行为与旧版一致）。
2. `main.py` 在音乐路由里用 `binding_of(user).get("emby")` 取当前 deck 用户
   绑定的 Emby id，传给适配器。缺省账号只作为兜底，不再唯一。
3. 新增 `GET /api/music/context`：返回当前生效的 Emby 账号 `{id,name,image}`
   与 `bound` 标志；页面侧栏显示「Emby · <名字>」或「（未绑定本人）」。
4. **最近播放改为 Emby 优先**：`music_recent(uid)` 用
   `/Items?UserId=&Filters=IsPlayed&SortBy=DatePlayed` 取这个人跨设备的
   播放记录；取不到才退回 deck 本地的 `plays.log`（0043），响应里带 `source`。
   两者语义不同：本地账只记「这个浏览器放过什么」，Emby 账记「这个人所有设备听过什么」。
5. **收藏仍存本地**（0074）不动：写 Emby 收藏需要该用户的令牌，且 `/api/me/*`
   只能改 key 主人，多人会串号（0039 踩过同一个坑）。
6. **播放取流不变**：仍走 deck 代理 + 管理员 key（0039/0050），
   避免把每个人的 Emby 令牌下发到浏览器。

## 被否方案

- **让每个成员把 Emby 密码交出来换令牌，页面直连 Emby**：令牌会进浏览器，
  与 0050 的白名单原则冲突；且密码保管面扩大。
- **收藏也写 Emby**：管理员 key 写不到别人头上（0039 实测），
  按人写要维护 N 份令牌，失败场景多。
- **按 Emby 账号做 deck 登录**：等于把两套账号合并，家里已有账号体系（0011/0017），
  不做第二套。

## 验证

- 适配器：`music_user(<id>)` 返回该账号名字；`music_albums(..., <id>)` 命中该账号可见的专辑；
  `music_recent(<id>)` 返回 Emby 播放记录。
- 页面：侧栏页脚显示「Emby · tinyseven」；「最近播放」来源为 Emby 时条数与 Emby 一致。
- `uv run pytest -q` 全绿。

## 补充（同日）：没有 Emby 身份就不给用

按用户要求收紧：**音乐页不再是「谁都能看、只是数据不同」**。

1. 后端加一层 `_MusicGate` 中间件，拦 `/api/music/*`（`/api/music/context` 除外）：
   - 未登录 deck → 401；
   - 登录了但既没有 `bindings.emby`、凭据库里也没有本人的 Emby 令牌 → **403 `emby_not_bound`**。
2. 「有 Emby 身份」的判定顺序：显式绑定 → 凭据库里的 Emby 令牌属于谁
   （`token_user_id`；管理员由 `.env` 密钥播种，等同于本人已登录）→ 都没有就是没登录。
3. 页面侧：`/music` 仍然下发给已登录的 deck 用户（否则没法给登录表单），
   但 `loadContext()` 返回未绑定时不加载任何库数据，直接显示「先用 Emby 登录」卡片，
   表单 POST `/api/bind/emby`（复用 0012 的绑定流程），成功后刷新。
4. 收藏、歌单、最近播放一并受这层保护——没有 Emby 身份时整个音乐页不可用。

## 修复记录（同日）

上线后首页显示「音乐库连不上」。根因是把 `user` 传给适配器时，
`api_music_albums` / `api_music_artist_albums` / `api_music_search`
三处只写了 `_music_emby_uid(user)`，却没先 `user = _current_user(request)`，
运行时 `NameError` → 500。

补上赋值，并新增 `tests/test_music_page.py`：
- 绑定用户时把 9 个音乐路由逐个打一遍（任何 NameError/签名错都会 500）；
- 未绑定时断言 403 `emby_not_bound`，`/api/music/context` 仍 200。
