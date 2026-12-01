# -*- coding: utf-8 -*-
"""服务注册表的形状（decisions/0083）。

`services.yaml` 一份数据同时驱动「页面卡片」与「健康探测」，两条不变量：

1. **显示名不许重复**。首页按显示名展示，健康探测按 `{id: name}` 建映射再翻成
   `{name: bool}`——两条同名就撞成一个 key，其中一条的探测结果被静默覆盖
   （`music` 与 `emby-music` 就撞过，30 个探测目标变成 29 条结果）。
2. **id 不许重复**，且 member 默认可见的服务 id 都得真实存在，否则成员的首页
   会少卡（白名单里留着已删的 id = 一张都过滤不出来）。
"""

from __future__ import annotations

from collections import Counter

from seven_deck import users
from seven_deck.registry import load_services


def test_service_display_names_are_unique():
    cards = load_services()
    dup = {k: v for k, v in Counter(c.name for c in cards).items() if v > 1}
    assert not dup, f"显示名重复，健康探测会互相覆盖：{dup}"


def test_service_ids_are_unique():
    cards = load_services()
    dup = {k: v for k, v in Counter(c.id for c in cards).items() if v > 1}
    assert not dup, f"服务 id 重复：{dup}"


def test_music_card_is_the_deck_page_and_appears_once():
    """「音乐」只剩一条，落点是 deck 自己的 `/music`（0072/0075/0083）。"""
    music = [c for c in load_services() if c.name == "音乐"]
    assert len(music) == 1, f"首页会出现同名「音乐」卡：{[c.id for c in music]}"
    assert music[0].url == "/music"
    assert "emby-music" not in {c.id for c in load_services()}


def test_member_default_services_all_exist():
    ids = {c.id for c in load_services()}
    missing = [s for s in users.MEMBER_DEFAULT_SERVICES if s not in ids]
    assert not missing, f"member 默认白名单里引用了不存在的服务：{missing}"


def test_old_visibility_ids_are_migrated_on_read():
    """老用户的 visibility.services 里可能存着 `emby-music`：读取时映射到 `music`。

    不映射的话过滤后一张卡都不剩——成员首页会整块空掉。
    """
    user = {"role": "member", "visibility": {"services": ["emby", "emby-music", "tingshu"]}}
    vis = users.visibility_of(user)
    assert vis["services"] == ["emby", "music", "tingshu"]
    # 幂等：再读一遍结果不变
    assert users.visibility_of({"role": "member", "visibility": vis})["services"] == vis["services"]
