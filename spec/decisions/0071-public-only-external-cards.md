# 0071 · 公网入口只下发对外放开的服务卡片

日期：2026-11-01｜状态：已上线

## 问题

Lucky 上原本 45 条子规则，收紧后只对外放开 4 条：
`emby` / `book`（Calibre-Web）/ `audiobook`（AudioBookshelf）/ `deck`。
其余全关，公网访问一律 404。

但 deck 首页还是把 `services.yaml` 里 35 张卡全列出来。人从公网打开
`deck.tinyseven.cc`，看到 MoviePilot、Dockge、Vaultwarden 一大片，点进去
全是 404 —— 页面在替 Lucky 说谎。

## 为什么不干脆在 `services.yaml` 里删掉

删掉就等于告诉内网用户「这些服务不存在」。deck 是**门户**，内网直连
`192.168.31.231:9100` 时应该看得见全部 35 个入口，删卡是自断经脉。

所以需要的是**同一份清单、两种视角**：留数据，按来源决定下发哪些。

## 方案

### 数据：`services.yaml` 加 `external: true`

```yaml
- id: emby
  ...
  external: true
```

只有真在 Lucky 上放开的才标。当前 3 条：`emby` / `calibre` / `abs`
（`deck` 自己是门户，不在注册表里，不需要卡片）。

`ServiceCard` 加 `external: bool = False`（`models.py`），
`load_services()` 读这个字段（`registry.py`）。

### 判定：`_is_public_request()`（`main.py`）

```python
host = request.headers.get("host", "").split(":")[0].strip().lower()
return bool(host) and host in _public_hosts()
```

复用既有的 `_public_hosts()`（配置里写明的公网域名集合，`decisions/0056` 就在用）。

这个判定能成立的前提：**`deck.tinyseven.cc` 在 Lucky 上是直连 9100**，不经过
`seven-deck-web-front` 那层 nginx，所以 deck 看到的 `Host` 是原始的。
内网直连（`IP:9100`）和走 8397-8411 那层 nginx（`Host` = `IP:端口`）都落到 False。

### 过滤：`/api/deck`

```python
if _is_public_request(request):
    payload["services"] = [s for s in payload["services"] if s.get("external")]
```

## ⚠️ 踩到的坑：缓存污染

第一版写成 `payload = await get_snapshot(...)` 直接就地改字段，测试当场抓到：

```
assert len(first) < len(second)
AssertionError: assert 3 < 3     # 内网请求也只拿到 3 张卡
```

原因是 `snapshot.get_snapshot()` **缓存未命中时返回的就是缓存里那个对象本身**：

```python
payload = await build_payload(adapters, binding)
_state[key] = {"ts": time.time(), "payload": payload}
return payload          # ← 同一个对象
```

所以第一次公网请求把「3 张卡」永久写进了缓存，之后所有人（含内网）都只剩 3 张。

修法：`payload = dict(await get_snapshot(...))` 先复制一层。顺带把原本就存在的
`payload["user"] = user` 一并隔开，不再污染缓存。

**教训**：只要函数可能返回缓存对象，调用方改它之前必须自己复制。测试里那句
「先公网后内网，内网仍全量」（`test_public_filter_does_not_poison_cache`）
就是为这条留的守卫。

## 顺带修好：健康探测别再打公网

关掉规则后，日志里全是：

```
HTTP Request: GET https://photo.tinyseven.cc:7777     "404 Not Found"
HTTP Request: GET https://syncthing.tinyseven.cc:7777 "404 Not Found"
HTTP Request: GET https://lucky.tinyseven.cc:7777     "404 Not Found"
```

`health_targets()` 的顺序是 `internal → health → url`，这些条目当初没写
`internal`，就退回了公网域名。现在公网关了，探测必然 404，内网页面上
一堆卡会误显示离线。

给 6 条补上内网地址：`plex`(32400)、`filestation`(7071)、`photos`(7076)、
`drive`(7072)、`syncthing`(8384)、`lucky`(16601)。

## 验证

```
公网 deck.tinyseven.cc:7777        -> 200
公网 emby/book                       -> 302（跳登录页）
公网 audiobook                       -> 200
公网 octop/alist/docker/mp/memos/pdf/qb/readest -> 404
内网 8088/9100/8396/8083/13378/8765 -> 200/302（全部不受影响）
```

单测：`tests/test_external_cards.py` 三条（公网只给 external / 内网全量 / 缓存不被污染），
全仓 323 passed。

## 维护约定

**改 Lucky 规则必须同步改 `services.yaml` 的 `external` 标记**，否则会出现：

- 标了 `external` 但 Lucky 没开 → 公网用户点进去 404
- Lucky 开了但没标 → 公网用户看着有、点不到
