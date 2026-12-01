# -*- coding: utf-8 -*-
"""`.env.example` 里不许再出现可用凭据（decisions/0083）。

背景：这份文件一直随仓库分发，而它曾经写着**实测可用**的 Emby API Key、
ABS JWT、qBittorrent 账号密码。清理文件只是止血——历史提交里的那些值仍然能用，
**必须在对应服务侧轮换**（这属于运维动作，代码里证明不了，交付物里写明未验证）。

这里守两件事：

1. 那几个敏感键的值必须是占位符形状（空 / `<...>` / changeme / your- / example）；
2. 键集合不许被顺手删掉——少一个键，部署时就会「看起来配好了、其实没配」。
"""

from __future__ import annotations

import re
from pathlib import Path

ENV = Path(__file__).resolve().parent.parent / ".env.example"

#: 曾经泄露过的键。值本身不许再出现（形状检查），键必须还在。
SENSITIVE_KEYS = (
    "EMBY_API_KEY",
    "EMBY_USER_ID",
    "ABS_API_KEY",
    "ABS_USER_ID",
    "QB_USERNAME",
    "QB_PASSWORD",
)

#: 占位符可接受的形状
PLACEHOLDER = re.compile(r"^$|^<.*>$|changeme|your-|example|xxx+", re.I)

#: 键数基线：改前 = 44。只许增不许减（减了就是有人顺手删配置项）。
MIN_KEYS = 44


def _lines() -> list[str]:
    return ENV.read_text(encoding="utf-8").splitlines()


def _pairs() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in _lines():
        m = re.match(r"^([A-Z0-9_]+)=(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2)
    return out


def test_sensitive_keys_are_placeholders():
    pairs = _pairs()
    for key in SENSITIVE_KEYS:
        assert key in pairs, f"{key} 这个键被删了——部署时会静默少一项配置"
        value = pairs[key]
        assert PLACEHOLDER.match(value), (
            f"{key} 看起来还是真值（长度 {len(value)}）。"
            "请改成 <your-…> 形状；历史提交里的旧值仍需在服务侧轮换"
        )


def test_no_long_secret_looking_values_left():
    """兜底：剩下的键里不该再有 JWT / 32 位十六进制这类凭据形状。

    例外是「本来就不是密钥」的项（端口、TTL、服务名、URL）——这里只按
    「像不像一枚长期令牌」判断，不按键名白名单，避免有人新加一个漏掉。
    """
    pairs = _pairs()
    jwt = re.compile(r"^eyJ[A-Za-z0-9_-]{10,}\.")
    hexish = re.compile(r"^[0-9a-f]{32}$", re.I)
    for key, value in pairs.items():
        if not value or PLACEHOLDER.match(value):
            continue
        assert not jwt.match(value), f"{key} 的值像一枚 JWT"
        assert not hexish.match(value), f"{key} 的值像一枚 32 位十六进制密钥"


def test_key_count_did_not_shrink():
    keys = list(_pairs())
    assert len(keys) >= MIN_KEYS, f"键数从 {MIN_KEYS} 掉到了 {len(keys)}：{keys}"
    # 键不许重复（后一条会静默覆盖前一条）
    assert len(keys) == len(set(keys))
