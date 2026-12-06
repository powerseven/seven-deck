"""`web/api.d.ts` 只供编辑器：类型齐全、ErrorCode 一致、运行时零引用、无 Node 构建链。"""

from __future__ import annotations

import re
from pathlib import Path

from seven_deck.core.errors import ErrorCode

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def test_api_dts_exists_and_covers_core_types():
    text = (WEB / "api.d.ts").read_text(encoding="utf-8")
    for name in (
        "ErrorCode",
        "ErrorEnvelope",
        "ErrorBody",
        "OkResponse",
        "LoginRequest",
        "BookmarkCreate",
        "BookmarkUpdate",
        "PagePublish",
        "AskRequest",
        "BindingCreate",
        "DeckResponse",
        "MeResponse",
        "NotificationsResponse",
        "SSOAppsResponse",
    ):
        assert name in text, name
    assert "不参与运行/构建" in text


def test_error_code_union_matches_backend_enum():
    text = (WEB / "api.d.ts").read_text(encoding="utf-8")
    block = text.split("export type ErrorCode =", 1)[1].split(";", 1)[0]
    frontend = set(re.findall(r'"([a-z_]+)"', block))
    backend = {item.value for item in ErrorCode}
    assert frontend == backend


def test_service_card_fields_match_backend_schema():
    from seven_deck.schemas.deck import ServiceCardModel

    text = (WEB / "api.d.ts").read_text(encoding="utf-8")
    block = text.split("export interface ServiceCard {", 1)[1].split("}", 1)[0]
    frontend = set(re.findall(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\??:", block, re.MULTILINE))
    backend = set(ServiceCardModel.model_fields)
    assert frontend == backend, (frontend - backend, backend - frontend)


def test_types_are_editor_only_and_no_node_build_chain():
    assert not (ROOT / "package.json").exists()
    assert not (ROOT / "tsconfig.json").exists()
    for path in list(WEB.rglob("*.js")) + list(WEB.rglob("*.html")):
        assert "api.d.ts" not in path.read_text(encoding="utf-8", errors="ignore")
