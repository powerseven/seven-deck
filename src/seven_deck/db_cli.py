"""状态库命令行：迁移、备份、恢复、校验（decisions/0084）。

    uv run python -m seven_deck.db_cli migrate --dry-run
    uv run python -m seven_deck.db_cli migrate --annotations-owner u_xxx
    uv run python -m seven_deck.db_cli backup
    uv run python -m seven_deck.db_cli restore --from .data/backups/xxx.db --yes
    uv run python -m seven_deck.db_cli verify --legacy
    uv run python -m seven_deck.db_cli prune-backups --keep 14
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any


def _print(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _cmd_migrate(args: argparse.Namespace) -> int:
    from . import db

    if args.dry_run:
        _print(db.initialize(dry_run=True, annotations_owner=args.annotations_owner))
        return 0
    if args.skip_bad_log_lines:
        os.environ["DECK_MIGRATE_SKIP_BAD_LOG_LINES"] = "1"
    report = db.initialize(
        annotations_owner=args.annotations_owner,
        force_legacy_import=args.force_legacy_import,
    )
    _print(report)
    return 0


def _cmd_backup(args: argparse.Namespace) -> int:
    from . import backup

    _print(backup.daily_backup(keep=args.keep))
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    from . import backup

    report = backup.restore(args.source, yes=args.yes, migrate=not args.no_migrate)
    _print(report)
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    from . import db

    try:
        # 只读打开已有库：不建库、不迁移、不导入（评审 P2-7）。
        out: dict[str, Any] = {"db": db.verify()}
    except db.DatabaseError as exc:
        _print({"db": {"ok": False, "error": f"{type(exc).__name__}: {exc}"}})
        return 2
    if args.legacy:
        from . import legacy_import

        try:
            with db.read_existing() as con:
                # owner 的真相源只能是 legacy 源数据：users.json 的唯一管理员，
                # 或多管理员时显式 --annotations-owner / DECK_ANNOTATIONS_OWNER。
                # 绝不能从 DB 的 meta.annotations_owner 反推，否则行和 meta 一起
                # 被写错时校验会自证通过（评审 P0-1）。
                scan = legacy_import.scan_legacy(args.annotations_owner)
                result = legacy_import.verify_legacy(scan, con)
        except Exception as exc:  # noqa: BLE001 - CLI 返回 2 并给出可读原因
            out["legacy"] = {
                "ok": False,
                "error": f"{type(exc).__name__}: {exc}",
                "diffs": {"legacy": {"error": type(exc).__name__}},
            }
        else:
            out["legacy"] = {
                "expected": legacy_import._summary(scan),  # noqa: SLF001
                "ok": result["ok"],
                "diffs": result["diffs"],
                "checks": result["checks"],
                "samples": result["samples"],
            }
    _print(out)
    db_ok = bool(out.get("db", {}).get("ok", False))
    legacy_ok = bool(out.get("legacy", {}).get("ok", True))
    return 0 if db_ok and legacy_ok else 2


def _cmd_prune(args: argparse.Namespace) -> int:
    from . import backup

    _print({"removed": backup.prune_daily(keep=args.keep)})
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="seven_deck.db_cli", description="seven-deck 状态库工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("migrate", help="建库/迁移/导入旧 JSON")
    m.add_argument("--dry-run", action="store_true", help="只读预演，不建库/不改文件")
    m.add_argument("--annotations-owner", default="", help="旧批注归属的 deck 用户 id")
    m.add_argument(
        "--skip-bad-log-lines",
        action="store_true",
        help="跳过 plays.log/writes.log 的坏行（默认中止）",
    )
    m.add_argument(
        "--force-legacy-import",
        action="store_true",
        help="首次确认无 legacy 后又出现旧文件时，显式导入（会先校验条数/字段）",
    )
    m.set_defaults(func=_cmd_migrate)

    b = sub.add_parser("backup", help="立即做一份每日备份")
    b.add_argument("--keep", type=int, default=14)
    b.set_defaults(func=_cmd_backup)

    r = sub.add_parser("restore", help="从备份恢复（破坏性，必须 --yes）")
    r.add_argument("--from", dest="source", required=True)
    r.add_argument("--yes", action="store_true")
    r.add_argument("--no-migrate", action="store_true")
    r.set_defaults(func=_cmd_restore)

    v = sub.add_parser(
        "verify",
        help="库健康检查；--legacy 仅用于首次迁移刚完成后的旧文件双读对账"
        "（迁移后新增数据也会算 diff，日常/恢复后不要用）",
    )
    v.add_argument(
        "--legacy",
        action="store_true",
        help="与 legacy JSON 双读对账；只应在首次迁移完成后立即执行",
    )
    v.add_argument(
        "--annotations-owner",
        default="",
        help="多管理员时显式指定旧批注归属（默认取 users.json 唯一管理员；"
        "也可用 DECK_ANNOTATIONS_OWNER）",
    )
    v.set_defaults(func=_cmd_verify)

    p = sub.add_parser("prune-backups", help="清理每日备份，只留最新 N 份")
    p.add_argument("--keep", type=int, default=14)
    p.set_defaults(func=_cmd_prune)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:  # noqa: BLE001 - CLI 只报一句
        print(f"错误：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
