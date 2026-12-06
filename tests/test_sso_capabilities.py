# -*- coding: utf-8 -*-
"""能力矩阵与听课/播客深链（decisions/0088/0090）。"""

from __future__ import annotations

from seven_deck import inprogress
from seven_deck import sso as sso_apps
from seven_deck.config import settings
from seven_deck.services import catalog as catalog_svc


def test_required_capability_matrix_is_declared():
    got = {spec.key: spec.capability for spec in catalog_svc.REQUIRED}
    assert got == {
        "emby": "handoff_only",
        "abs": "full",
        "reader": "full",
        "qbittorrent": "full",
        "moviepilot": "full",
    }
    # SSO 表与账号中心必须一致，不能页面写「仅跳转」而 handoff 仍宣称免登。
    assert sso_apps.get("emby").capability == "handoff_only"
    for key in ("abs", "calibre", "qbittorrent", "moviepilot"):
        assert sso_apps.get(key).capability == "full"


def test_ting_pod_deep_links_are_configurable(monkeypatch):
    monkeypatch.setattr(settings, "ting_public", "https://ting.example", raising=False)
    monkeypatch.setattr(settings, "pod_public", "https://pod.example", raising=False)
    assert inprogress._portal_link("course", "i1") == "https://ting.example/#/item/i1"
    assert inprogress._portal_link("podcast", "p1") == "https://pod.example/#/show/p1"


def test_ting_pod_deep_links_fall_back_to_abs_public(monkeypatch):
    monkeypatch.setattr(settings, "ting_public", "", raising=False)
    monkeypatch.setattr(settings, "pod_public", "", raising=False)
    monkeypatch.setattr(settings, "abs_public", "https://abs.example", raising=False)
    assert inprogress._portal_link("course", "i1") == "https://abs.example/ting/#/item/i1"
    assert inprogress._portal_link("podcast", "p1") == "https://abs.example/pod/#/show/p1"


def test_ting_pod_deep_links_empty_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "ting_public", "", raising=False)
    monkeypatch.setattr(settings, "pod_public", "", raising=False)
    monkeypatch.setattr(settings, "abs_public", "", raising=False)
    assert inprogress._portal_link("course", "i1") == ""
