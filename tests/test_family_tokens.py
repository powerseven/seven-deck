"""家庭 MCP 令牌：签发、哈希、撤销、前缀隔离（decisions/0098）。"""

from __future__ import annotations

import hashlib

import pytest

from seven_deck import db, users
from seven_deck.services import family_tokens


@pytest.fixture()
def alice():
    return users.add_user("alice", "password123")["id"]


def test_issue_stores_only_hash(alice):
    got = family_tokens.issue("alice", "octop:alice")
    token = got["token"]
    assert token.startswith("fmcp_")
    assert len(token) > 20
    with db.read_conn() as con:
        row = con.execute(
            "SELECT token_hash FROM family_mcp_tokens WHERE token_id=?", (got["token_id"],)
        ).fetchone()
    assert row is not None
    assert row["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert token not in row["token_hash"]


def test_resolve_and_revoke(alice):
    got = family_tokens.issue("alice", "octop:alice")
    who = family_tokens.resolve(got["token"])
    assert who and who["user_id"] == alice and who["user_name"] == "alice"
    assert family_tokens.resolve("fmcp_not-a-real-token") is None
    assert family_tokens.resolve("deck_" + "x" * 20) is None

    family_tokens.revoke("alice", got["token_id"][:8], "leak")
    assert family_tokens.resolve(got["token"]) is None


def test_list_does_not_leak_hash_or_plaintext(alice):
    got = family_tokens.issue("alice", "octop:alice")
    rows = family_tokens.listing("alice")
    assert rows[0]["token_id"] == got["token_id"][:12]
    text = str(rows)
    assert got["token"] not in text
    assert "token_hash" not in text


def test_revoke_is_scoped_to_user(alice):
    users.add_user("bob", "password123")
    got = family_tokens.issue("alice", "octop:alice")
    with pytest.raises(family_tokens.FamilyTokenError):
        family_tokens.revoke("bob", got["token_id"])
    assert family_tokens.resolve(got["token"]) is not None


def test_revoke_prefix_is_literal_not_like_wildcard(alice):
    got = family_tokens.issue("alice", "octop:alice")
    # 旧实现用 LIKE，`%`/`_` 会被当通配符而误撤销；现在必须按字面前缀比较。
    with pytest.raises(family_tokens.FamilyTokenError):
        family_tokens.revoke("alice", "ft_%")
    assert family_tokens.resolve(got["token"]) is not None


def test_delete_user_cascades_tokens(alice):
    got = family_tokens.issue("alice", "octop:alice")
    with db.write_tx() as con:
        con.execute("DELETE FROM users WHERE id=?", (alice,))
    assert family_tokens.resolve(got["token"]) is None
    with db.read_conn() as con:
        assert con.execute(
            "SELECT COUNT(*) FROM family_mcp_tokens WHERE user_id=?", (alice,)
        ).fetchone()[0] == 0


def test_cli_issue_list_revoke():
    from seven_deck import family_tokens as cli

    users.add_user("alice", "password123")
    assert cli.main(["issue", "--user", "alice", "--json"]) == 0
    assert cli.main(["list", "--user", "alice", "--json"]) == 0
    assert cli.main(["issue", "--user", "nobody", "--json"]) == 2
