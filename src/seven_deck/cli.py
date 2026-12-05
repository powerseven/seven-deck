"""seven_deck 的命令行小工具（页面之外的另一条路）。

现在只有一件事：**给自己/某个成员绑定应用账号**。
页面上的「应用绑定」要是被会话、浏览器、缓存折腾得用不了，
还能在这儿绑：

    uv run python -m seven_deck bind calibre --user tinyseven

密码是交互输入的（不回显），不走命令行参数——免得留在 shell 历史里。
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import sys

from . import db, users, vault
from .config import settings

APPS = {"emby": "Emby", "abs": "Audiobookshelf", "calibre": "Calibre-Web"}


def _find_user(name: str) -> dict:
    rows = users._load()["users"]
    for row in rows:
        if row.get("name") == name or row.get("id") == name:
            return row
    if len(rows) == 1:
        return rows[0]
    raise SystemExit(f"没找到叫「{name}」的 deck 账号。现有：" + "、".join(r.get("name", "") for r in rows))


def _bind(app: str, user: dict, username: str, password: str) -> None:
    from .adapters import abs as abs_mod
    from .adapters import calibre as calibre_mod
    from .adapters import emby as emby_mod

    if app == "emby":
        info = asyncio.run(emby_mod.authenticate(settings, username, password))
    elif app == "calibre":
        info = asyncio.run(calibre_mod.authenticate(settings, username, password))
    else:
        info = asyncio.run(abs_mod.authenticate(settings, username, password))
    vault.set_credential(
        user["id"], app, username, password,
        token=info["token"],
        token_user_id=info.get("user_id", ""),
        server_id=info.get("server_id", ""),
    )
    from .audit import record

    record("vault.bind", {"svc": app, "username": username}, {"ok": True}, user=user.get("name", ""))
    print(f"已绑定 {APPS.get(app, app)}：{user.get('name')} ← {username}")


def main(argv: list[str] | None = None) -> int:
    db.initialize()
    parser = argparse.ArgumentParser(prog="seven_deck", description="七小站 的命令行小工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("bind", help="绑定应用账号（密码交互输入，不回显）")
    b.add_argument("app", choices=sorted(APPS), help="要绑的应用")
    b.add_argument("--user", default="", help="deck 账号名（省略则用唯一那个）")
    b.add_argument("--app-user", default="", help="应用里的用户名（省略则与 deck 同名）")
    b.add_argument("--unbind", action="store_true", help="解绑（不动应用那边）")

    args = parser.parse_args(argv)
    if args.cmd != "bind":
        return 1

    user = _find_user(args.user or "")
    if args.unbind:
        removed = vault.clear(user["id"], args.app)
        print("已解绑" if removed else "本来就没绑")
        return 0

    app_user = args.app_user or user.get("name", "")
    password = getpass.getpass(f"{APPS.get(args.app, args.app)} 里 {app_user} 的密码（不回显）：")
    try:
        _bind(args.app, user, app_user, password)
    except Exception as exc:  # noqa: BLE001 - 命令行就是要给人看清楚的
        print(f"没绑上：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
