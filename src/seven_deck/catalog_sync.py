"""家庭媒体目录入库 CLI（decisions/0098）。

    uv run python -m seven_deck.catalog_sync --dry-run [--json]
    uv run python -m seven_deck.catalog_sync --apply   [--source emby] [--full]
    uv run python -m seven_deck.catalog_sync --status  [--json]

默认 dry-run：只读源/只读现状，不建库、不写 SQLite、不写 WeKnora。
退出码：0 全部成功；2 部分源失败/索引 pending；1 致命错误。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys

from . import db
from .services import media_catalog as catalog_svc
from .services import media_sync


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="catalog_sync", description="家庭媒体目录同步")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="只算计划（默认）")
    mode.add_argument("--apply", action="store_true", help="写 SQLite 与 WeKnora")
    mode.add_argument("--status", action="store_true", help="只看同步状态")
    p.add_argument("--source", default="all", choices=["all", *media_sync.SOURCES])
    p.add_argument("--full", action="store_true", help="忽略游标做全量对账")
    p.add_argument("--json", action="store_true", help="机器可读输出")
    return p


def _human(report: dict) -> str:
    lines = [("APPLY" if report.get("applied") else "DRY-RUN")]
    for src in report.get("sources") or []:
        state = "ok" if src.get("complete") else "degraded"
        lines.append(f"  {src['source']:8} {state:8} items={src.get('items', 0)}")
    cat = report.get("catalog") or {}
    lines.append(
        "  catalog  created={created} updated={updated} unchanged={unchanged} "
        "missing={missing} deleted={deleted}".format(
            created=cat.get("created", 0), updated=cat.get("updated", 0),
            unchanged=cat.get("unchanged", 0), missing=cat.get("missing", 0),
            deleted=cat.get("deleted", 0),
        )
    )
    idx = report.get("index") or {}
    lines.append(
        "  index    creates={} updates={} deletes={} pending={} verified={}".format(
            idx.get("creates", 0), idx.get("updates", 0), idx.get("deletes", 0),
            idx.get("pending", 0), idx.get("verified", False),
        )
    )
    if report.get("source_errors"):
        errs = report["source_errors"]
        lines.append(f"  errors   {len(errs)}（旧数据保留，不标 missing）")
    if report.get("note"):
        lines.append("  " + str(report["note"]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.status:
            report = catalog_svc.status_snapshot()
            # 存储不可用不能报 0：健康检查/巡检会误判。
            code = 0 if report.get("ok") else 2
        else:
            report = asyncio.run(
                media_sync.run(
                    apply=bool(args.apply), source=args.source, full=bool(args.full)
                )
            )
            code = int(report.get("exit_code", 1))
    except (db.DatabaseError, media_sync.SyncError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - CLI 只给稳定错误与退出码
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.status:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_human(report))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
