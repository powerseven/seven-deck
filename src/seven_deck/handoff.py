"""跨应用跳转的一次性票据（decisions/0012）。

为什么要有票据：helper 页（/deck-go）要跑在**应用自己的域名**上才能写
那个域的 localStorage，而 deck 的登录 cookie 只属于 deck 的域——带不过去。
在链接里放一枚短票据代替：HMAC 签名 + 30 秒过期。

⚠️ 2026-11-01 起**不再是「用一次就废」**：手机浏览器（夸克等）会对同一 URL
做预取/重试/中继页二次请求，一次性票据会被预取那一次悄悄消耗掉，导致真正
导航时报「票据已经用过一次了」而白屏。现在改为**幂等**：同一 jti 在
REUSE_WINDOW（60 秒）内重复请求一律放行，签名/过期/域名/用户绑定照旧校验。

票据内容不含任何应用 token——token 在 deck-go 验票之后才查库解密。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from typing import Any

# 票据里的 then 只允许落回它自己的应用，防「签出去的链接被改去别处」。
# 落点白名单按表走（sso.py）：加应用时只改那张表。
#: 2026-11-29：以前拿 `then_prefix` 当白名单，而多数应用的 `then_prefix="/"`，
#: 于是 `/api/users`、`//evil.example/x` 都能被签成跳转目标（0083 记了这次修正）。
def _defaults() -> dict[str, str]:
    from . import sso

    return {a.key: a.default_then for a in sso.APPS}


def _allowed() -> dict[str, tuple[str, ...]]:
    from . import sso

    return {a.key: tuple(a.allow_then) for a in sso.APPS}


TTL = 30.0
#: 同一张票在这个窗口内可以重复使用（预取 / 重试 / 刷新 / 中继页都算）
REUSE_WINDOW = 60.0
_MAX_THEN = 240

#: jti -> 允许重复使用到什么时候。进程内存即可——重启清空，票本来就活不过 30 秒。
_seen: dict[str, float] = {}


def _key() -> bytes:
    """签名密钥：从会话密钥派生（域分隔），不需要单独一个文件。"""
    from .users import _secret

    return hmac.new(_secret(), b"handoff", hashlib.sha256).digest()


def check_then(svc: str, then: str) -> str:
    """校验跳转目标：只许落到本应用的白名单里，长度封顶。

    白名单是 `sso.AppSpec.allow_then`（显式前缀），不再由 `then_prefix` 推出。
    先过三条硬拒绝——协议相对 URL（`//host/x`）、路径穿越（含 `%2e`）、
    控制字符——再按前缀逐条比对。
    """
    then = (then or "").strip()
    allowed = _allowed().get(svc)
    if allowed is None:
        raise ValueError(f"不认识的应用：{svc}")
    if not then:
        return _defaults()[svc]
    if len(then) > _MAX_THEN or "://" in then or "\n" in then or "\r" in then:
        raise ValueError("跳转目标不对")
    if not then.startswith("/") or then.startswith("//"):
        raise ValueError("跳转目标不属于这个应用")
    # 编码穿越：%2e%2e、%2f%2f 解码后若含 ".." 或 "//" 一律拒（浏览器会再解一次）
    from urllib.parse import unquote

    if ".." in then or ".." in unquote(then) or "//" in unquote(then):
        raise ValueError("跳转目标不对")

    for a in allowed:
        if not a:
            continue
        if a == "/":
            # 应用根只放行根本身，**不是**「所有以 / 开头的路径」——
            # 那正是这次修掉的白名单失效形状。
            if then == "/" or then.startswith("/?"):
                return then
            continue
        if a.endswith("/"):
            # 前缀也认「不带尾斜杠」的形态（/reader 与 /reader/ 都是那个应用的家）
            if then == a.rstrip("/") or then.startswith(a):
                return then
            continue
        if then == a or then.startswith(a + "/") or then.startswith(a + "?"):
            return then
    raise ValueError("跳转目标不属于这个应用")


def issue(svc: str, uid: str, then: str, host: str = "") -> str:
    """签一枚票据。谁在什么应用里要落到哪里、在哪个域名上用，都进负载、被签名罩住。"""
    then = check_then(svc, then)
    payload = {
        "v": 1,
        "svc": svc,
        "uid": uid,
        "then": then,
        "host": _host_only(host),
        "exp": round(time.time() + TTL, 3),
        "jti": secrets.token_hex(8),
    }
    body = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_key(), body.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def _host_only(host: str | None) -> str:
    """只比主机名，不比端口。反代（nginx/Lucky）转发时 Host 头可能带不带端口，
    带不带都该认同一张票——票绑的是「哪个站」，不是「哪个端口」。"""
    return (host or "").strip().lower().split(":")[0]


def _prune() -> None:
    now = time.time()
    for k, until in list(_seen.items()):
        if until < now:
            _seen.pop(k, None)


def consume(ticket: str, svc: str | None = None, host: str | None = None) -> dict[str, Any]:
    """验票（并标记用掉）。签名/有效期/单次/应用、域名对不上都会拒绝。"""
    body, _, sig = (ticket or "").rpartition(".")
    if not body or not sig:
        raise ValueError("票据不存在")
    good = hmac.new(_key(), body.encode("ascii"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, good):
        raise ValueError("票据签名不对（可能过期很久了）")
    pad = "=" * (-len(body) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(body + pad))
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError("票据负载坏了") from exc
    if not all(k in payload for k in ("svc", "uid", "then", "exp", "jti")):
        raise ValueError("票据负载不全")
    if svc is not None and payload["svc"] != svc:
        raise ValueError("票据是给别人用的")
    if host is not None and _host_only(str(payload.get("host", ""))) != _host_only(host):
        raise ValueError("这张票不属于这个域名")
    if float(payload["exp"]) < time.time():
        raise ValueError("票据过期了，回首页再点一次")
    jti = str(payload["jti"])
    _prune()
    # 幂等：预取/重试/刷新拿到的是同一张票，窗口内直接放行（不再抛错）
    if jti not in _seen:
        _seen[jti] = time.time() + REUSE_WINDOW
    return payload
