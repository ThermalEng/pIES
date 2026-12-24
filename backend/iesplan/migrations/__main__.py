"""CLI entrypoint for running versioned pIES database migrations (`python -m iesplan.migrations`)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from iesplan.migrations.guards import MigrationGuardError
from iesplan.migrations.registry import MIN_UPGRADE_FROM, has_unreleased_migrations
from iesplan.migrations.runner import migration_status, precheck_migrations, run_migrations


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m iesplan.migrations",
        description="pIES release-segment database migration runner and preflight checker.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Apply pending release-segment migrations (default action).",
    )
    mode.add_argument(
        "--precheck",
        action="store_true",
        help="Read-only preflight check (guards, in-flight tasks drain, and draft notices).",
    )
    mode.add_argument(
        "--status",
        action="store_true",
        help="Print read-only migration status JSON.",
    )
    mode.add_argument(
        "--print-min-upgrade-from",
        action="store_true",
        help="Print the single-source MIN_UPGRADE_FROM release version and exit.",
    )
    mode.add_argument(
        "--verify-release-ready",
        action="store_true",
        help="Exit non-zero if releases/next_release.py still contains unconsolidated steps.",
    )
    parser.add_argument(
        "--reapply-next",
        action="store_true",
        help="Dev-only: re-run idempotent steps in the rolling 'next' segment.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    if args.print_min_upgrade_from:
        print(MIN_UPGRADE_FROM)
        return 0

    if args.verify_release_ready:
        if has_unreleased_migrations():
            print(
                "ERROR: releases/next_release.py still contains unconsolidated migration steps. "
                "Freeze it into releases/vX_Y_Z.py, register in registry.FROZEN_RELEASE_MIGRATIONS, "
                "and reset next_release.STEPS = () before cutting a release tag.",
                file=sys.stderr,
            )
            return 1
        print("OK: no unconsolidated steps in releases/next_release.py")
        return 0

    try:
        if args.status:
            from iesplan.db import engine

            with engine.connect() as conn:
                print(json.dumps(migration_status(conn), ensure_ascii=False, indent=2))
            return 0

        if args.precheck:
            summary = precheck_migrations(reapply_next=args.reapply_next)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0

        report = run_migrations(reapply_next=args.reapply_next)
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0
    except MigrationGuardError as exc:
        print(f"Migration guard failed: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
