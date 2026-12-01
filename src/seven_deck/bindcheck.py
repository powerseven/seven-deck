"""绑定有效性检测（2026-11-05）：用已存凭据真登一次各服务。

只测已绑定的项，不做全量探测；返回 True/False/None（None = 测不了/未绑）。
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request

from . import vault

TIMEOUT = 6


def _post_json(url: str, payload: dict, extra_headers: dict | None = None) -> tuple[int, dict]:
    body = json.dumps(payload).encode()
    h = {"Content-Type": "application/json"}
    if extra_headers:
        h.update(extra_headers)
    req = urllib.request.Request(url, data=body, method="POST", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, {}
    except Exception:  # noqa: BLE001
        return 0, {}


def _emby(cred: dict) -> bool | None:
    url = "http://192.168.31.231:8396/Users/AuthenticateByName"
    st, d = _post_json(
        url,
        {"Username": cred.get("username"), "Pw": cred.get("password")},
        {"X-Emby-Authorization": 'MediaBrowser Client="deck", Device="check", DeviceId="chk", Version="1.0"'},
    )
    return st == 200 and bool(d.get("AccessToken"))


def _abs(cred: dict) -> bool | None:
    st, d = _post_json(
        "http://192.168.31.231:13378/login",
        {"username": cred.get("username"), "password": cred.get("password")},
    )
    return st == 200 and bool((d.get("user") or {}).get("token"))


def _probe_root(port: int) -> bool | None:
    """没有明确登录 API 的服务：只探端口是否活着（200/302/401 都算活）。"""
    try:
        with urllib.request.urlopen(f"http://192.168.31.231:{port}/", timeout=TIMEOUT) as r:
            return r.status < 500
    except urllib.error.HTTPError as e:
        return e.code < 500
    except Exception:  # noqa: BLE001
        return None


# 能真验的只有这两家；其余只探活（凭据对不对 API 层验不了）
REAL = {"emby": _emby, "abs": _abs}
PORTS = {
    "calibre": 8083, "moviepilot": 3000, "qbittorrent": 8085, "stirling": 9075,
    "lucky": 16601, "filestation": 7071, "photos": 7076, "drive": 7072,
    "dockge": 8765, "octop": 8088, "weknora": 18800, "hermes": 6060,
}


def verify(uid: str, svc: str) -> bool | None:
    cred = vault.get_credential(uid, svc)
    if not cred:
        return None
    fn = REAL.get(svc)
    if fn:
        try:
            return fn(cred)
        except Exception:  # noqa: BLE001
            return None
    port = PORTS.get(svc)
    if port:
        return _probe_root(port)
    return None
