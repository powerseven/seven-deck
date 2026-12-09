"""家庭 MCP 令牌 CLI（decisions/0098）。

    uv run python -m seven_deck.family_tokens issue --user <deck-name> --label "octop:<account>"
    uv run python -m seven_deck.family_tokens list  --user <deck-name> [--json]
    uv run python -m seven_deck.family_tokens revoke --user <deck-name> --id <token-id-prefix>

明文只在 `issue` 的 stdout 出现一次；其余输出都不含 hash/明文。
"""

from __future__ import annotations

import argparse
import json
import sys

from .services import family_tokens as svc


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="family_tokens", description="家庭 MCP 令牌管理")
    sub = p.add_subparsers(dest="cmd", required=True)

    issue = sub.add_parser("issue", help="签发一枚 fmcp_ 令牌")
    issue.add_argument("--user", required=True, help="deck 用户名")
    issue.add_argument("--label", default="", help="标签，例如 octop:<账号>")
    issue.add_argument("--json", action="store_true")

    listing = sub.add_parser("list", help="列出当前用户名下的令牌")
    listing.add_argument("--user", required=True)
    listing.add_argument("--json", action="store_true")

    revoke = sub.add_parser("revoke", help="撤销令牌")
    revoke.add_argument("--user", required=True)
    revoke.add_argument("--id", required=True, dest="token_id")
    revoke.add_argument("--reason", default="manual")
    revoke.add_argument("--json", action="store_true")
    return p


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.cmd == "issue":
            result = svc.issue(args.user, args.label)
        elif args.cmd == "list":
            rows = svc.listing(args.user)
            result = {"ok": True, "items": rows, "count": len(rows)}
        else:
            result = svc.revoke(args.user, args.token_id, args.reason)
    except (svc.FamilyTokenError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - CLI 失败给稳定退出码，不打印堆栈
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    elif args.cmd == "issue":
        print(f"token_id: {result['token_id']}")
        print(f"token:    {result['token']}")
        print(result["note"])
    elif args.cmd == "list":
        for row in result["items"]:
            state = "revoked" if row["revoked"] else "active"
            print(f"{row['token_id']}  {state:8}  {row['label']}  created={row['created']:.0f}")
        if not result["items"]:
            print("（没有令牌）")
    else:
        print(f"revoked: {result['token_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
